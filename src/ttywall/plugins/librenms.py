"""librenms plugin: active alerts, devices and ports from the LibreNMS REST API (docs/plugins/librenms.md).

Polling only (LibreNMS itself polls devices every 5 minutes). Read-only: only ``GET /api/v0/...``.
"""

from __future__ import annotations

import fnmatch
import time
from datetime import datetime, timezone, tzinfo
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice)

SEVERITY_DEFAULTS = {"alert_critical": "crit", "alert_warning": "warn", "device_down": "crit",
                     "poller_stale": "warn", "port_down": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]


def _zone(name: str) -> tzinfo:
    if name in ("", "UTC"):
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown timezone {name!r} (option timezone)") from None


def _ts(value: Any, tz: tzinfo = timezone.utc) -> float | None:
    """LibreNMS timestamps are 'YYYY-MM-DD HH:MM:SS' in the LibreNMS server's time zone, or epoch numbers."""
    if value in (None, "", 0, "0"):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz).timestamp()
    except ValueError:
        return None


def _name(d: Mapping[str, Any]) -> str:
    return str(d.get("sysName") or d.get("hostname") or d.get("device_id") or "?")


class LibreNMSPlugin(Plugin):
    api = 1
    name = "librenms"
    title = "LibreNMS"
    category = "network"
    summary = "Devices and alerts from LibreNMS."
    keywords = ('snmp', 'devices', 'nms')
    default_interval = 60.0
    secrets = {"token": "API token (X-Auth-Token) of a dedicated user with the global read role"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "LibreNMS URL",
                    "description": "Base URL, e.g. https://librenms.example.com (the plugin adds /api/v0)",
                    "x-ttywall": {"order": 1}},
            "poller_stale_after": {"type": "integer", "minimum": 60, "default": 900, "title": "Poller stale after",
                                   "description": "Seconds since a device was last polled before it is a problem",
                                   "x-ttywall": {"order": 2, "unit": "s"}},
            "timezone": {"type": "string", "default": "UTC", "title": "LibreNMS time zone",
                         "description": "IANA name of the LibreNMS server's time zone (Europe/Berlin): its API returns "
                                        "times without a zone, and poller staleness depends on reading them right",
                         "x-ttywall": {"order": 3}},
            "port_watch": {"type": "array", "items": {"type": "string"}, "title": "Watched ports",
                           "description": "One per line, 'host/ifName' with * globs (core*/Ethernet1). A watched port "
                                          "that is admin up and oper down is a problem; other ports are only counted",
                           "x-ttywall": {"order": 4}},
            "ports": {"type": "boolean", "default": True, "title": "Read ports",
                      "description": "Ask for /ports (one extra request; off for very large installations)",
                      "x-ttywall": {"order": 5, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 6, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._tz: tzinfo = timezone.utc

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> Mapping[str, Any]:
        token = ctx.secret("token", required=True)
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/api/v0{path}", params=params,
                                  headers={"X-Auth-Token": token or "", "Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"LibreNMS rejected the API token (HTTP {r.status}); check the token and that "
                                "its user has the global read role")
            if r.status != 200:
                raise ConnectionError(f"LibreNMS answered HTTP {r.status} for {path}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"LibreNMS answered non-JSON for {path}") from None
        if not isinstance(body, dict) or body.get("status", "ok") not in ("ok",):
            raise ValueError(f"unexpected answer from LibreNMS for {path}")
        return body

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        self._tz = _zone(str(ctx.config.get("timezone") or "UTC"))
        now = self._now()
        active = await self._get(ctx, "/alerts", {"state": "1"})
        acked = await self._get(ctx, "/alerts", {"state": "2"})
        devices = await self._get(ctx, "/devices")
        ports_body = None
        if ctx.config.get("ports", True):
            ports_body = await self._get(ctx, "/ports", {
                "columns": "device_id,port_id,ifName,ifOperStatus,ifAdminStatus,ignore,disabled"})
        try:
            return self._build(ctx, sev, now, active.get("alerts"), acked.get("alerts"), devices.get("devices"),
                               None if ports_body is None else ports_body.get("ports"))
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from LibreNMS ({type(e).__name__})") from None

    def _build(self, ctx: Context, sev: Mapping[str, str], now: float, active: Any, acked: Any, devices: Any,
               ports: Any) -> Snapshot:
        for part in (active, acked, devices):
            if not isinstance(part, list):
                raise ValueError("list expected")
        items: list[Item] = []
        by_id = {int(d["device_id"]): d for d in devices}
        names = {i: _name(d) for i, d in by_id.items()}
        unacked_devs = {int(a["device_id"]) for a in active}
        acked_devs = {int(a["device_id"]) for a in acked}
        stale_after = float(ctx.config.get("poller_stale_after", 900))
        down = stale = monitored = 0
        for d in devices:
            if int(d.get("disabled") or 0) or int(d.get("ignore") or 0):
                continue
            monitored += 1
            did, nm = int(d["device_id"]), names[int(d["device_id"])]
            if int(d.get("status", 1)) == 0:
                down += 1
                items.append(Item(f"device/{nm}", nm, Severity.parse(sev["device_down"]),
                                  str(d.get("status_reason") or "down")[:60] + " (down)",
                                  since=_ts(d.get("last_polled"), self._tz), labels={"host": nm, "kind": "device"},
                                  upstream_ack=did in acked_devs and did not in unacked_devs))
                continue
            polled = _ts(d.get("last_polled"), self._tz)
            if polled is not None and now - polled > stale_after:
                stale += 1
                items.append(Item(f"poller/{nm}", nm, Severity.parse(sev["poller_stale"]),
                                  f"not polled for {fmt_age(now - polled)}", since=polled + stale_after,
                                  labels={"host": nm, "kind": "poller"}))
            else:
                items.append(Item(f"device/{nm}", nm, Severity.OK, "up", labels={"host": nm, "kind": "device"}))
        for state, rows in ((1, active), (2, acked)):
            for a in rows:
                nm = names.get(int(a["device_id"]), str(a.get("hostname") or a["device_id"]))
                rule = str(a.get("name") or a.get("rule_name") or f"rule {a.get('rule_id')}")
                level = Severity.CRIT if str(a.get("severity", "")).lower() == "critical" else Severity.WARN
                level = Severity.parse(sev["alert_critical"] if level is Severity.CRIT else sev["alert_warning"])
                aid = a["id"] if a.get("id") is not None else a["alert_id"]  # the API calls it "id"
                items.append(Item(f"alert/{aid}", f"{nm}: {rule}", level, str(a.get("note") or rule)[:80],
                                  since=_ts(a.get("timestamp"), self._tz), upstream_ack=state == 2,
                                  labels={"host": nm, "kind": "alert", "rule": rule}))
        facts: dict[str, Any] = {"devices": monitored, "devices_down": down, "pollers_stale": stale,
                                 "alerts": len(active), "alerts_acked": len(acked)}
        if ports is not None:
            if not isinstance(ports, list):
                raise ValueError("list expected")
            watch = [str(w).lower() for w in (ctx.config.get("port_watch") or [])]
            p_down = 0
            for p in ports:
                if int(p.get("ignore") or 0) or int(p.get("disabled") or 0):
                    continue
                if str(p.get("ifAdminStatus")) == "up" and str(p.get("ifOperStatus")) == "down":
                    p_down += 1
                    nm = names.get(int(p["device_id"]), str(p["device_id"]))
                    full = f"{nm}/{p.get('ifName')}"
                    if any(fnmatch.fnmatchcase(full.lower(), w) for w in watch):
                        items.append(Item(f"port/{full}", full, Severity.parse(sev["port_down"]), "admin up, oper down",
                                          labels={"host": nm, "kind": "port"}))
            facts.update({"ports": len(ports), "ports_down": p_down})
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        body = await self._get(ctx, "/system")
        sysinfo = (body.get("system") or [{}])[0]
        return f"connected; LibreNMS {sysinfo.get('local_ver', '?')}"


# ---- widgets -------------------------------------------------------------------------------------------------------


class SummaryWidget:
    """Devices up/down, alerts, ports down."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "devices" not in f:
            notice(canvas, view, "no data")
            return
        lines = [
            ("devices", f"{f['devices'] - f['devices_down']}/{f['devices']} up", C_GREEN if not f["devices_down"] else C_RED),
            ("alerts", f"{f['alerts']} active  {f['alerts_acked']} acknowledged", C_YELLOW if f["alerts"] else C_GREEN),
            ("pollers", "all current" if not f["pollers_stale"] else f"{f['pollers_stale']} stale",
             C_GREEN if not f["pollers_stale"] else C_YELLOW),
        ]
        if "ports" in f:
            lines.append(("ports", f"{f['ports']}  ({f['ports_down']} down)" if f["ports_down"] else f"{f['ports']}  (all up)",
                          C_GREY if not f["ports_down"] else C_YELLOW))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))


class AlertsWidget:
    """Active and acknowledged alerts, worst first. Options: ``max``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        alerts = sorted((i for i in view.items if i.key.startswith("alert/")),
                        key=lambda i: (i.upstream_ack, -int(i.severity), i.title))
        if self.max:
            alerts = alerts[: self.max]
        if not alerts:
            notice(canvas, view, "no alerts" if view.items else "no data")
            return
        rows = []
        for i in alerts:
            word = "ACK" if i.upstream_ack else ("CRIT" if i.severity is Severity.CRIT else "WARN")
            fg = C_DIM if i.upstream_ack else (C_RED if i.severity is Severity.CRIT else C_YELLOW)
            rows.append((Cell(word, fg, not i.upstream_ack), Cell(i.title, C_WHITE),
                         fmt_age(view.now - i.since) if i.since else "-"))
        draw_table(canvas, (Column("SEV", 4, 10), Column("ALERT", 10, 9), Column("AGE", 3, 7, "r")), rows)


LibreNMSPlugin.widgets = {"summary": SummaryWidget, "alerts": AlertsWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
AlertsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
