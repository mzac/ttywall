"""fleet plugin: Fleet (fleetdm.com) device management, hosts and policies (docs/plugins/fleet.md).
Read-only: only ``GET /api/v1/fleet/host_summary``, ``GET /api/v1/fleet/hosts?status=offline`` and
``GET /api/v1/fleet/global/policies`` with an API-only user (global Observer role). Only the offline hosts are
listed, so a large fleet costs one page per 500 offline hosts, not per 500 hosts.

Facts: ``total``, ``online``, ``offline``, ``new`` (hosts, from the host summary), ``stale`` (offline for more than ``offline_days``),
``failing_policies`` (policies at least ``min_failing`` hosts fail; with ``policies: false`` this and ``policies`` are absent), ``hosts`` (the stale ones, longest offline first, at most
``MAX_LISTED``: ``{name, platform, team, days}``) and ``policies`` (failing, most hosts first:
``{name, failing, passing, critical}``).
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, fmt_num, notice, parse_iso, read_capped)

SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"offline": "info", "policy": "info", "critical_policy": "warn"}
MAX_BODY = 16 * 1024 * 1024
PAGE = 500
MAX_PAGES = 40
MAX_LISTED = 300
HOSTS_URL = "/api/v1/fleet/hosts"
SUMMARY_URL = "/api/v1/fleet/host_summary"
ONLINE = ("online", "new")
POLICIES_URL = "/api/v1/fleet/global/policies"


class FleetPlugin(Plugin):
    api = 1
    name = "fleet"
    title = "Fleet"
    category = "monitoring"
    summary = "Fleet device management: offline hosts and failing policies."
    keywords = ("fleetdm", "osquery", "devices", "policies", "mdm")
    default_interval = 600.0
    secrets = {"api_token": "API token of an API-only user with the global Observer role"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Fleet URL",
                    "description": "Base URL of the Fleet server, for example https://fleet.example.com",
                    "x-ttywall": {"order": 1}},
            "offline_days": {"type": "number", "minimum": 0, "maximum": 3650, "default": 7,
                             "title": "Offline for more than (days)",
                             "description": "A host that has not checked in for longer than this is a problem",
                             "x-ttywall": {"order": 2}},
            "policies": {"type": "boolean", "default": True, "title": "Failing policies",
                         "description": "Report the global policies that at least one host fails",
                         "x-ttywall": {"order": 3}},
            "min_failing": {"type": "integer", "minimum": 1, "maximum": 100000, "default": 1,
                            "title": "Policy needs at least this many failing hosts",
                            "x-ttywall": {"order": 4, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "offline": {"enum": SEV_CHOICES, "default": "info", "title": "host offline too long"},
                             "policy": {"enum": SEV_CHOICES, "default": "info", "title": "policy failing"},
                             "critical_policy": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "critical policy failing"}},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def _get(self, ctx: Context, path: str, query: str = "") -> Mapping[str, Any]:
        token = ctx.secret("api_token", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}{query}", headers={"Authorization": f"Bearer {token}",
                                                                   "Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Fleet rejected the API token (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Fleet answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Fleet answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Fleet answered non-JSON") from None
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from Fleet")
        return body

    async def _list(self, ctx: Context, path: str, key: str, paged: str = "") -> list[Mapping[str, Any]]:
        """Rows of ``key``; ``paged`` = query of a paged list (at most ``MAX_PAGES`` pages are read)."""
        out: list[Mapping[str, Any]] = []
        for page in range(MAX_PAGES if paged else 1):
            q = f"?{paged}&per_page={PAGE}&page={page}&order_key=id" if paged else ""
            rows = (await self._get(ctx, path, q)).get(key)
            if rows is None:
                rows = []  # nothing to list: Fleet may send null
            if not isinstance(rows, list):
                raise ValueError("unexpected answer from Fleet")
            out += [r for r in rows if isinstance(r, dict)]
            if not paged or len(rows) < PAGE:
                break
        return out

    async def _summary(self, ctx: Context) -> dict[str, int]:
        body = await self._get(ctx, SUMMARY_URL)
        out: dict[str, int] = {}
        for fact, key in (("total", "totals_hosts_count"), ("online", "online_count"),
                          ("offline", "offline_count"), ("new", "new_count")):
            v = body.get(key, 0 if fact == "new" else None)
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError("unexpected answer from Fleet")
            out[fact] = v
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        limit = float(ctx.config.get("offline_days", 7)) * 86400
        now = self._now()
        counts = await self._summary(ctx)
        hosts = await self._list(ctx, HOSTS_URL, "hosts", "status=offline")
        items: list[Item] = []
        stale: list[dict[str, Any]] = []
        seen_names: dict[str, int] = {}
        for h in hosts:
            if str(h.get("status") or "") in ONLINE:
                continue  # came back between the two requests (any other status: judged by seen_time)
            name = str(h.get("display_name") or h.get("hostname") or h.get("id") or "?")[:80]
            seen = parse_iso(h.get("seen_time"))
            age = now - seen.timestamp() if seen and seen.year > 1971 else None  # Fleet's zero time = never seen
            if age is not None and age <= limit:
                continue
            seen_names[name] = seen_names.get(name, 0) + 1
            key = f"host {name}" + (f" #{seen_names[name]}" if seen_names[name] > 1 else "")
            detail = "never seen" if age is None else f"offline {fmt_age(age)}"
            items.append(Item(key, key, Severity.parse(sev["offline"]), detail,
                              labels={"kind": "fleet_host", "platform": str(h.get("platform") or "")[:30]}))
            stale.append({"name": name, "platform": str(h.get("platform") or "")[:20],
                          "team": str(h.get("team_name") or "")[:30],
                          "days": None if age is None else int(age // 86400)})
        stale.sort(key=lambda s: (s["days"] is not None, -(s["days"] or 0), s["name"].lower()))
        failing: list[dict[str, Any]] = []
        policies_on = bool(ctx.config.get("policies", True))
        if policies_on:
            need = int(ctx.config.get("min_failing", 1))
            names: dict[str, int] = {}
            for p in await self._list(ctx, POLICIES_URL, "policies"):
                bad = p.get("failing_host_count")
                if isinstance(bad, bool) or not isinstance(bad, int):
                    continue  # not computed yet (new policy)
                if bad < need:
                    continue
                name = str(p.get("name") or p.get("id") or "?")[:80]
                names[name] = names.get(name, 0) + 1
                key = f"policy {name}" + (f" #{names[name]}" if names[name] > 1 else "")
                crit = bool(p.get("critical"))
                passing = p.get("passing_host_count")
                passing = passing if isinstance(passing, int) and not isinstance(passing, bool) else 0
                items.append(Item(key, key, Severity.parse(sev["critical_policy" if crit else "policy"]),
                                  f"{bad} host{'s' if bad != 1 else ''} failing" + (" (critical)" if crit else ""),
                                  labels={"kind": "fleet_policy"}))
                failing.append({"name": name, "failing": bad, "passing": passing, "critical": crit})
            failing.sort(key=lambda p: (not p["critical"], -p["failing"], p["name"].lower()))
        facts: dict[str, Any] = {**counts, "stale": len(stale), "hosts": stale[:MAX_LISTED]}
        if policies_on:  # off: no policy facts, so the widgets say "off" instead of "all pass"
            facts.update(failing_policies=len(failing), policies=failing[:MAX_LISTED])
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        n = (await self._summary(ctx))["total"]
        await self._get(ctx, HOSTS_URL, "?status=offline&per_page=1&page=0")
        if ctx.config.get("policies", True):
            await self._list(ctx, POLICIES_URL, "policies")
        return f"connected; {n} host{'s' if n != 1 else ''}"


class SummaryWidget:
    """KPI blocks: hosts, online, offline too long, failing policies."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "total" not in f:
            notice(canvas, view, "no data")
            return
        stale, pol = f.get("stale", 0), f.get("failing_policies")
        tiles = [Tile("hosts", fmt_num(f["total"]), C_WHITE, f"{fmt_num(f.get('offline', 0))} offline"),
                 Tile("online", fmt_num(f.get("online", 0)), C_GREEN),
                 Tile("long offline", fmt_num(stale), C_YELLOW if stale else C_GREEN,
                      "needs a look" if stale else "none"),
                 Tile("policies", "-", C_GREY, "not read") if pol is None else
                 Tile("policies", fmt_num(pol), C_YELLOW if pol else C_GREEN, "failing" if pol else "all pass")]
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class HostsWidget:
    """Hosts offline for too long, longest first. Option ``max`` limits the rows."""

    COLUMNS = (Column("HOST", 8, 9, max_width=40), Column("PLATFORM", 8, 3, max_width=12),
               Column("TEAM", 6, 2, max_width=20), Column("OFFLINE", 7, 10, "r"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        hosts = view.facts.get("hosts")
        if not isinstance(hosts, list):
            notice(canvas, view, "no data")
            return
        if not hosts:
            notice(canvas, view, "no host offline too long")
            return
        rows = [(Cell(h["name"], C_WHITE), Cell(h["platform"], C_GREY), Cell(h["team"], C_DIM),
                 Cell("never" if h["days"] is None else f"{h['days']}d", C_YELLOW, True))
                for h in (hosts[: self.max] if self.max else hosts)]
        draw_table(canvas, self.COLUMNS, rows)


class PoliciesWidget:
    """Failing policies, critical first. Option ``max`` limits the rows."""

    COLUMNS = (Column("POLICY", 8, 9, max_width=50), Column("FAIL", 4, 10, "r"), Column("PASS", 4, 3, "r"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        pols = view.facts.get("policies")
        if not isinstance(pols, list):
            notice(canvas, view, "policies are not read (option policies)" if "total" in view.facts else "no data")
            return
        if not pols:
            notice(canvas, view, "all policies pass")
            return
        rows = [(Cell(("! " if p["critical"] else "") + p["name"], C_RED if p["critical"] else C_WHITE),
                 Cell(str(p["failing"]), C_YELLOW, True), Cell(str(p["passing"]), C_GREY))
                for p in (pols[: self.max] if self.max else pols)]
        draw_table(canvas, self.COLUMNS, rows)


FleetPlugin.widgets = {"summary": SummaryWidget, "hosts": HostsWidget, "policies": PoliciesWidget,
                       "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
HostsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
PoliciesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
