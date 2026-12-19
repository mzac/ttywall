"""netdata plugin: active alarms of a Netdata agent or parent (docs/plugins/netdata.md).

Read-only: only ``GET /api/v1/alarms?active`` (and ``GET /api/v1/info`` for Test). A parent that receives the
metrics of child nodes is asked once per listed host (``/host/<name>/api/v1/alarms``).
"""

from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice)

SEVERITY_DEFAULTS = {"critical": "crit", "warning": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
_HOST_OK = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def _flag(v: Any) -> bool:
    """Netdata's ``active``/``disabled``/``silenced``: JSON booleans, in some versions the strings "true"/"false"."""
    if isinstance(v, str):
        return v.strip().lower() == "true"
    return bool(v)


class NetdataPlugin(Plugin):
    api = 1
    name = "netdata"
    title = "Netdata"
    category = "servers"
    summary = "Alarms and key metrics from Netdata."
    keywords = ('metrics', 'alarms', 'host')
    default_interval = 30.0
    secrets = {"token": "Bearer token, only when a proxy or Netdata requires one (leave empty on a plain LAN agent)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Netdata URL",
                    "description": "Base URL of an agent or parent, e.g. http://node1.example.net:19999 "
                                   "(the plugin adds /api/v1)",
                    "x-ttywall": {"order": 1}},
            "hosts": {"type": "array", "items": {"type": "string"}, "title": "Child hosts",
                      "description": "One per line. Empty: only the agent you gave the URL of. On a parent, list "
                                     "the child nodes (their hostnames) to watch each one",
                      "x-ttywall": {"order": 2}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored alarms",
                       "description": "One per line, alarm names (exact, case-insensitive) that are never a problem",
                       "x-ttywall": {"order": 3, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What Netdata's status means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> Mapping[str, Any]:
        headers = {"Accept": "application/json"}
        token = ctx.secret("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Netdata rejected the request (HTTP {r.status}); check the bearer token")
            if r.status == 404 and path.startswith("/host/"):
                raise ValueError("Netdata does not know a listed child host (option hosts)")
            if r.status != 200:
                raise ConnectionError(f"Netdata answered HTTP {r.status} for {path.split('?')[0]}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError("Netdata answered non-JSON") from None
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from Netdata")
        return body

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ignore = {str(n).lower() for n in (ctx.config.get("ignore") or [])}
        hosts = [str(h) for h in (ctx.config.get("hosts") or []) if str(h).strip()]
        for h in hosts:
            if not _HOST_OK.match(h):
                raise ValueError("option hosts: a hostname has letters, digits, '.', '_' or '-'")
        paths = [f"/host/{quote(h, safe='')}/api/v1/alarms" for h in hosts] or ["/api/v1/alarms"]
        answers = [(await self._get(ctx, p, {"active": ""})) for p in paths]
        try:
            return self._build(answers, hosts, sev, ignore)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Netdata ({type(e).__name__})") from None

    def _build(self, answers: list[Mapping[str, Any]], hosts: list[str], sev: Mapping[str, str],
               ignore: set[str]) -> Snapshot:
        items: list[Item] = []
        per_host: list[dict[str, Any]] = []
        for n, body in enumerate(answers):
            alarms = body.get("alarms")
            if not isinstance(alarms, dict):
                raise ValueError("alarms object expected")
            host = str(body.get("hostname") or (hosts[n] if n < len(hosts) else "netdata"))[:60]
            crit = warn = silenced = 0
            for key, a in alarms.items():
                status = str(a.get("status", "")).upper()
                if status not in ("CRITICAL", "WARNING") or _flag(a.get("disabled")) or (
                        "active" in a and not _flag(a.get("active"))):
                    continue
                name = str(a.get("name") or key)
                if name.lower() in ignore:
                    continue
                is_crit = status == "CRITICAL"
                quiet = _flag(a.get("silenced"))  # muted in Netdata itself: counts as acknowledged
                crit += is_crit
                warn += not is_crit
                silenced += quiet
                value = a.get("value")
                shown = f"{value:.3g} {a.get('units') or ''}".strip() if isinstance(value, (int, float)) and not isinstance(value, bool) else ""
                detail = str(a.get("info") or a.get("chart") or name)[:60]
                if shown:
                    detail = f"{shown}: {detail}"
                since = a.get("last_status_change")
                items.append(Item(f"alarm/{host}/{key}", f"{host}: {name}",
                                  Severity.parse(sev["critical" if is_crit else "warning"]), detail,
                                  since=float(since) if isinstance(since, (int, float)) and since > 0 else None,
                                  upstream_ack=quiet,
                                  labels={"host": host, "kind": "alarm", "chart": str(a.get("chart") or "")}))
            items.append(Item(f"host/{host}", host, Severity.OK, f"{crit + warn} active alarms", labels={"host": host, "kind": "host"}))
            per_host.append({"host": host, "crit": crit, "warn": warn, "silenced": silenced})
        facts = {"hosts": per_host, "host_count": len(per_host), "crit": sum(h["crit"] for h in per_host),
                 "warn": sum(h["warn"] for h in per_host), "silenced": sum(h["silenced"] for h in per_host)}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        body = await self._get(ctx, "/api/v1/info")
        hosts = body.get("mirrored_hosts")
        host = str(hosts[0]) if isinstance(hosts, list) and hosts else "?"
        return f"connected; Netdata {str(body.get('version', '?'))[:20]} on {host[:40]}"


# ---- widgets ---------------------------------------------------------------------------------------------------


class SummaryWidget:
    """One row per host: critical, warning and silenced alarms."""

    COLUMNS = (Column("HOST", 6, 9, max_width=28), Column("CRIT", 4, 8, "r"), Column("WARN", 4, 7, "r"),
               Column("MUTED", 5, 3, "r"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        hosts = view.facts.get("hosts")
        if not hosts:
            notice(canvas, view, "no data")
            return
        rows = [(Cell(h["host"], C_WHITE), Cell(str(h["crit"]), C_RED if h["crit"] else C_GREY, bool(h["crit"])),
                 Cell(str(h["warn"]), C_YELLOW if h["warn"] else C_GREY, bool(h["warn"])),
                 Cell(str(h["silenced"]), C_DIM)) for h in hosts]
        used = draw_table(canvas, self.COLUMNS, rows)
        if len(hosts) > 1 and used < canvas.h:
            f = view.facts
            ok = not f["crit"] and not f["warn"]
            canvas.text_ellipsis(0, canvas.h - 1, "all clear" if ok else f"{f['crit']} critical, {f['warn']} warning",
                                 canvas.w, C_GREEN if ok else (C_RED if f["crit"] else C_YELLOW), bold=not ok)
        elif len(hosts) == 1 and used < canvas.h:
            ok = not hosts[0]["crit"] and not hosts[0]["warn"]
            canvas.text_ellipsis(0, used, "all clear" if ok else "alarms active", canvas.w,
                                 C_GREEN if ok else C_YELLOW)


class AlarmsWidget:
    """Active alarms, worst first, muted ones last. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        alarms = sorted((i for i in view.items if i.key.startswith("alarm/")),
                        key=lambda i: (i.upstream_ack, -int(i.severity), i.title))
        if self.max:
            alarms = alarms[: self.max]
        if not alarms:
            notice(canvas, view, "no alarms" if view.items else "no data")
            return
        rows = []
        for i in alarms:
            word = "MUTE" if i.upstream_ack else ("CRIT" if i.severity is Severity.CRIT else "WARN")
            fg = C_DIM if i.upstream_ack else (C_RED if i.severity is Severity.CRIT else C_YELLOW)
            rows.append((Cell(word, fg, not i.upstream_ack), Cell(i.title, C_WHITE),
                         fmt_age(view.now - i.since) if i.since else "-", Cell(i.detail, C_GREY)))
        draw_table(canvas, (Column("SEV", 4, 10), Column("ALARM", 10, 9), Column("AGE", 3, 7, "r"),
                            Column("DETAIL", 10, 3)), rows)


NetdataPlugin.widgets = {"summary": SummaryWidget, "alarms": AlarmsWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
AlarmsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
