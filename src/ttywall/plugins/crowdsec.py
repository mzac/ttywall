"""crowdsec plugin: decisions and recent alerts of a CrowdSec Local API (docs/plugins/crowdsec.md).

Read-only: ``GET /v1/decisions`` with a bouncer API key and, when a machine is configured, ``GET /v1/alerts`` with that
machine's token. The one request that is not a ``GET`` is ``POST /v1/watchers/login`` (the machine signs in to get
its token); it changes nothing in CrowdSec. Decisions and alerts are never added, changed or deleted.
Source addresses are untrusted text and personal data: they are masked before they enter the facts (default), so a
masked address never reaches the state, the API or a display.
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
from collections import Counter
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_CYAN, C_GREY, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, notice, parse_iso, read_capped)

MAX_BODY = 32 * 1024 * 1024
MAX_SCENARIOS = 10
MAX_BOUNCERS = 50
BOUNCER_METRIC = "cs_lapi_bouncer_requests_total"
IP_MODES = ["masked", "full", "hidden"]
_IPV4 = re.compile(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3})\.\d{1,3}\b")
_IPV6 = re.compile(r"[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*")


_METRIC = re.compile(r'^' + BOUNCER_METRIC + r'\{([^}]*)\}\s+(\S+)')
_BOUNCER_LABEL = re.compile(r'(?:^|,)\s*bouncer="((?:[^"\\]|\\.)*)"')


def bouncer_requests(text: str) -> dict[str, float]:
    """Requests per bouncer from the Prometheus text of ``cs_lapi_bouncer_requests_total`` (summed over routes)."""
    out: dict[str, float] = {}
    for line in text.splitlines():
        m = _METRIC.match(line)
        b = _BOUNCER_LABEL.search(m.group(1)) if m else None
        if not m or not b:
            continue
        try:
            v = float(m.group(2))
        except ValueError:
            raise ValueError("malformed value in the metrics") from None
        name = clean(b.group(1).replace('\\"', '"'), 64)
        if name:
            out[name] = out.get(name, 0.0) + v
    return out


def clean(v: Any, limit: int = 64) -> str:
    """Text from the source: printable characters only, bounded."""
    s = "".join(c for c in str(v if v is not None else "") if c.isprintable())
    return s[:limit]


def _mask_addr(a: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    if isinstance(a, ipaddress.IPv4Address):
        return ".".join(str(a).split(".")[:3]) + ".x"
    return ":".join(h.lstrip("0") or "0" for h in a.exploded.split(":")[:3]) + ":x"


def _mask_token(m: re.Match[str]) -> str:
    try:
        return _mask_addr(ipaddress.ip_address(m.group(0)))
    except ValueError:
        return m.group(0)


def show_ip(value: Any, mode: str) -> str:
    """An address (or range, or any decision value) for display: ``masked`` hides the last IPv4 octet / everything of
    an IPv6 address after its first 48 bits, ``hidden`` shows nothing, ``full`` shows it."""
    s = clean(value)
    if mode == "full":
        return s
    if mode == "hidden":
        return ""
    addr, _, prefix = s.partition("/")
    try:
        return _mask_addr(ipaddress.ip_address(addr)) + (f"/{prefix}" if _ else "")
    except ValueError:
        pass
    s = _IPV6.sub(_mask_token, s)
    return _IPV4.sub(lambda m: m.group(1) + ".x", s)


class CrowdsecPlugin(Plugin):
    api = 1
    name = "crowdsec"
    title = "CrowdSec"
    category = "security"
    summary = "Active decisions and recent alerts from a CrowdSec Local API."
    keywords = ("security", "ban", "intrusion", "fail2ban", "bouncer")
    default_interval = 60.0
    secrets = {
        "bouncer_key": "Bouncer API key (cscli bouncers add ttywall): reads the decisions",
        "machine_password": "Password of a machine (cscli machines add ttywall --password ...): reads the alerts; "
                            "only with a machine id",
    }
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Local API URL",
                    "description": "Base URL of the CrowdSec Local API, e.g. http://crowdsec.example.net:8080",
                    "x-ttywall": {"order": 1}},
            "machine_id": {"type": "string", "maxLength": 80, "title": "Machine id",
                           "description": "Machine that may read alerts. Empty: only the decisions are shown",
                           "x-ttywall": {"order": 2}},
            "ip_display": {"enum": IP_MODES, "default": "masked", "title": "Source addresses",
                           "description": "masked: last IPv4 octet hidden; full: shown as is; hidden: not shown",
                           "x-ttywall": {"order": 3}},
            "alert_window": {"type": "integer", "minimum": 60, "maximum": 604800, "default": 3600,
                             "title": "Alert window", "description": "How far back alerts count and are listed",
                             "x-ttywall": {"order": 4, "unit": "s"}},
            "alert_warn": {"type": "integer", "minimum": 0, "maximum": 1000, "default": 0, "title": "Warn above alerts",
                           "description": "Warning when more alerts than this arrived within the window. 0: never",
                           "x-ttywall": {"order": 5}},
            "alert_limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50, "title": "Alerts read",
                            "description": "Most alerts read per poll (more when Warn above alerts is higher); the count shows "
                                           "a + when reached",
                            "x-ttywall": {"order": 6, "advanced": True}},
            "metrics_url": {"type": "string", "format": "uri", "title": "Metrics URL",
                            "description": "CrowdSec's Prometheus endpoint, e.g. http://crowdsec.example.net:6060/metrics. "
                                           "Set it to flag a bouncer that stopped asking for decisions. Empty: not checked",
                            "x-ttywall": {"order": 7}},
            "bouncer_stale_after": {"type": "integer", "minimum": 60, "maximum": 604800, "default": 900,
                                    "title": "Bouncer stale after",
                                    "description": "A bouncer whose request counter did not move for this long is unknown",
                                    "x-ttywall": {"order": 8, "unit": "s", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._token: str | None = None
        self._bouncers: dict[str, tuple[float, float]] = {}  # name -> (requests counter, when it last moved)

    # -- requests --
    @staticmethod
    def _limit(ctx: Context) -> int:
        """Alerts read per poll: ``alert_limit``, or one more than ``alert_warn`` so the warning can trigger."""
        return max(int(ctx.config.get("alert_limit", 50)), int(ctx.config.get("alert_warn", 0)) + 1)

    @staticmethod
    def _base(ctx: Context) -> str:
        return str(ctx.config["url"]).rstrip("/")

    async def _get(self, ctx: Context, path: str, headers: Mapping[str, str], what: str) -> Any:
        async with ctx.http().get(f"{self._base(ctx)}{path}", headers={"Accept": "application/json", **headers}) as r:
            status = r.status
            raw = await read_capped(r, MAX_BODY, f"the CrowdSec {what}") if status == 200 else b""
        if status in (401, 403):
            return status
        if status != 200:
            raise ConnectionError(f"CrowdSec answered HTTP {status} for the {what}")
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError:
            raise ValueError(f"CrowdSec answered non-JSON for the {what}") from None

    async def _decisions(self, ctx: Context) -> list[Mapping[str, Any]]:
        key = ctx.secret("bouncer_key", required=True) or ""
        body = await self._get(ctx, "/v1/decisions", {"X-Api-Key": key}, "decisions")
        if body in (401, 403):
            raise AuthError(f"CrowdSec rejected the bouncer key (HTTP {body})")
        if body is None:  # no active decision is `null`
            return []
        if not isinstance(body, list):
            raise ValueError("unexpected answer from CrowdSec for the decisions")
        return [d for d in body if isinstance(d, dict)]

    async def _login(self, ctx: Context) -> None:
        pw = ctx.secret("machine_password", required=True) or ""
        async with ctx.http().request("POST", f"{self._base(ctx)}/v1/watchers/login",
                                      json={"machine_id": str(ctx.config["machine_id"]), "password": pw},
                                      headers={"Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"CrowdSec rejected the machine credentials (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"CrowdSec answered HTTP {r.status} for the machine login")
            try:
                tok = (await r.json(content_type=None)).get("token")
            except (ValueError, AttributeError):
                raise ValueError("unexpected answer from CrowdSec for the machine login") from None
        if not isinstance(tok, str) or not tok:
            raise ValueError("CrowdSec sent no token for the machine login")
        self._token = tok

    async def _alerts(self, ctx: Context) -> list[Mapping[str, Any]]:
        window = int(ctx.config.get("alert_window", 3600))
        limit = self._limit(ctx)
        path = f"/v1/alerts?since={window}s&limit={limit}"
        for attempt in (0, 1):
            if self._token is None:
                await self._login(ctx)
            body = await self._get(ctx, path, {"Authorization": f"Bearer {self._token}"}, "alerts")
            if body in (401, 403):  # the token expired: sign in once more
                self._token = None
                if attempt:
                    raise AuthError(f"CrowdSec rejected the machine token (HTTP {body})")
                continue
            break
        if body is None:
            return []
        if not isinstance(body, list):
            raise ValueError("unexpected answer from CrowdSec for the alerts")
        return [a for a in body if isinstance(a, dict)]

    async def _bouncer_items(self, ctx: Context, now: float) -> list[Item]:
        """One item per bouncer from the LAPI's own request counter: unknown when it did not move for
        ``bouncer_stale_after`` (a bouncer that stopped pulling keeps enforcing old decisions). The clock starts when
        ttywall first sees the bouncer, so a restart never raises a false alarm. Read-only GET of the metrics."""
        url = str(ctx.config.get("metrics_url") or "")
        if not url:
            return []
        limit = int(ctx.config.get("bouncer_stale_after", 900))
        try:
            async with ctx.http().get(url, headers={"Accept": "text/plain"}) as r:
                if r.status != 200:
                    raise ConnectionError(f"HTTP {r.status}")
                text = (await read_capped(r, MAX_BODY, "the CrowdSec metrics")).decode("utf-8", "replace")
            totals = bouncer_requests(text)
        except (ConnectionError, ValueError, OSError) as e:
            return [Item("bouncers", "bouncers", Severity.UNKNOWN, f"metrics not readable: {clean(e, 80)}",
                         labels={"kind": "crowdsec"})]
        except Exception as e:  # aiohttp errors: timeouts, resets
            return [Item("bouncers", "bouncers", Severity.UNKNOWN, f"metrics not readable ({type(e).__name__})",
                         labels={"kind": "crowdsec"})]
        names = sorted(totals)[:MAX_BOUNCERS]
        for name in names:
            old = self._bouncers.get(name)
            if old is None or totals[name] != old[0]:  # a counter that dropped (restart) moved too
                self._bouncers[name] = (totals[name], now)
        for gone in set(self._bouncers) - set(names):  # bounded: only bouncers still reported are kept
            del self._bouncers[gone]
        out = []
        for name in names:
            idle = now - self._bouncers[name][1]
            stale = idle >= limit
            out.append(Item(f"bouncer/{name}", f"bouncer {name}", Severity.UNKNOWN if stale else Severity.OK,
                            f"no request for {fmt_age(idle)}" if stale else "pulling decisions",
                            labels={"kind": "crowdsec"}))
        return out

    # -- polling --
    async def poll(self, ctx: Context) -> Snapshot:
        now = self._now()
        decisions = await self._decisions(ctx)
        alerts = await self._alerts(ctx) if ctx.config.get("machine_id") else None
        try:
            snap = self._build(ctx, now, decisions, alerts)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from CrowdSec ({type(e).__name__})") from None
        extra = await self._bouncer_items(ctx, now)
        return Snapshot(items=snap.items + tuple(extra), facts=snap.facts) if extra else snap

    def _build(self, ctx: Context, now: float, decisions: list[Mapping[str, Any]],
               alerts: list[Mapping[str, Any]] | None) -> Snapshot:
        mode = str(ctx.config.get("ip_display", "masked"))
        live = [d for d in decisions if not d.get("simulated")]
        by_origin = Counter(clean(d.get("origin") or "?", 24) for d in live)
        by_type = Counter(clean(d.get("type") or "?", 24) for d in live)
        by_scenario = Counter(clean(d.get("scenario") or "?", 64) for d in live)
        facts: dict[str, Any] = {
            "kind": "crowdsec", "decisions": len(live), "by_origin": dict(by_origin.most_common()),
            "by_type": dict(by_type.most_common()),
            "scenarios": [[k, n] for k, n in by_scenario.most_common(MAX_SCENARIOS)],
            "alerts_enabled": alerts is not None}
        items = [Item("decisions", "active decisions", Severity.OK, f"{len(live)} active", labels={"kind": "crowdsec"})]
        if alerts is not None:
            window = int(ctx.config.get("alert_window", 3600))
            limit = self._limit(ctx)
            rows = []
            for a in alerts:
                src = a.get("source") if isinstance(a.get("source"), dict) else {}
                at = parse_iso(a.get("start_at") or a.get("created_at"))
                rows.append({
                    "at": at.timestamp() if at else None, "scenario": clean(a.get("scenario") or "?"),
                    "ip": show_ip(src.get("ip") or src.get("value"), mode),
                    "cn": clean(src.get("cn"), 4), "as": clean(src.get("as_name"), 40),
                    "events": int(a["events_count"]) if isinstance(a.get("events_count"), int) else 0})
            rows.sort(key=lambda r: -(r["at"] or 0))
            n = len(rows)
            facts.update({
                "alerts": n, "alerts_capped": n >= limit, "alert_window": window, "recent_alerts": rows[:20],
                "top_countries": [[k, c] for k, c in Counter(r["cn"] for r in rows if r["cn"]).most_common(5)],
                "top_asn": [[k, c] for k, c in Counter(r["as"] for r in rows if r["as"]).most_common(5)]})
            warn = int(ctx.config.get("alert_warn", 0))
            high = warn > 0 and n > warn
            items.append(Item("alert_rate", "alert rate", Severity.WARN if high else Severity.OK,
                              f"{n}{'+' if n >= limit else ''} alerts in {fmt_age(window)}"
                              + (f" (above {warn})" if high else ""), labels={"kind": "crowdsec"}))
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        n = sum(1 for d in await self._decisions(ctx) if not d.get("simulated"))
        text = f"connected; {n} decision{'s' if n != 1 else ''}"
        if ctx.config.get("machine_id"):
            await self._alerts(ctx)
            text += "; alerts readable"
        return text


# ---- widgets ---------------------------------------------------------------------------------------------------


class SummaryWidget:
    """KPI blocks: active decisions, bans, alerts in the window, top origin; below them the decisions per origin."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "decisions" not in f:
            notice(canvas, view, "no data")
            return
        origins = f.get("by_origin") or {}
        tiles = [Tile("decisions", str(f["decisions"]), C_WHITE, "active"),
                 Tile("bans", str((f.get("by_type") or {}).get("ban", 0)), C_WHITE, "type ban")]
        if f.get("alerts_enabled"):
            n = f["alerts"]
            tiles.append(Tile("alerts", f"{n}{'+' if f.get('alerts_capped') else ''}",
                              C_YELLOW if any(i.key == "alert_rate" and i.severity >= Severity.WARN for i in view.items) else C_WHITE,
                              f"last {fmt_age(f['alert_window'])}"))
        if origins:
            top = next(iter(origins))
            tiles.append(Tile("top origin", top, C_CYAN, f"{origins[top]} decisions"))
        tile_w = 14 if canvas.w < 60 else 18
        draw_tiles(canvas, tiles, tile_w)
        y = 3 * -(-len(tiles) // max(1, canvas.w // tile_w))
        if y + 1 < canvas.h and origins:
            canvas.text_ellipsis(0, y, "  ".join(f"{k} {n}" for k, n in origins.items()), canvas.w, C_GREY)


class AlertsWidget:
    """Recent alerts, newest first. Options: ``max`` (rows)."""

    COLUMNS = (Column("AGE", 3, 10, "r"), Column("SCENARIO", 10, 9, max_width=40), Column("SOURCE", 8, 8, max_width=40),
               Column("CC", 2, 2), Column("EVENTS", 3, 1, "r"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("alerts_enabled"):
            notice(canvas, view, "alerts need a machine id" if "decisions" in f else "no data")
            return
        rows = f.get("recent_alerts") or []
        if self.max:
            rows = rows[: self.max]
        if not rows:
            notice(canvas, view, "no recent alerts")
            return
        draw_table(canvas, self.COLUMNS, [
            (fmt_age(view.now - r["at"]) if r["at"] else "-", Cell(r["scenario"], C_WHITE),
             Cell(r["ip"] or r["as"] or "-", C_CYAN), Cell(r["cn"], C_GREY), str(r["events"])) for r in rows])


class ScenariosWidget:
    """Active decisions per scenario, most first. Options: ``max`` (rows)."""

    COLUMNS = (Column("DECISIONS", 5, 10, "r"), Column("SCENARIO", 10, 9, max_width=60))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("scenarios")
        if rows is None:
            notice(canvas, view, "no data")
            return
        if not rows:
            notice(canvas, view, "no active decisions")
            return
        if self.max:
            rows = rows[: self.max]
        draw_table(canvas, self.COLUMNS, [(str(n), Cell(k, C_WHITE)) for k, n in rows])


SummaryWidget.size_hints = SizeHints((28, 6), (50, 8), (100, 16), "both")
AlertsWidget.size_hints = SizeHints((32, 6), (80, 16), None, "both")
ScenariosWidget.size_hints = SizeHints((28, 4), (60, 12), None, "both")
CrowdsecPlugin.widgets = {"summary": SummaryWidget, "alerts": AlertsWidget, "scenarios": ScenariosWidget,
                          "problems": ProblemsWidget}
