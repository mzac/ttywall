"""glances plugin: host alerts and load from the Glances REST API (docs/plugins/glances.md).

Read-only: only ``GET /api/4/quicklook``, ``/api/4/alert``, ``/api/4/system`` and ``/api/4/sensors`` (Glances web server mode,
``glances -w``). One source per host; Glances itself decides when a value is careful, warning or critical.
"""

from __future__ import annotations

import base64
from dataclasses import replace
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugin_api import Column
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, meter_row, notice, threshold_severity)

SEVERITY_DEFAULTS = {"critical": "crit", "warning": "warn", "careful": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
_STATES = {"CRITICAL": "critical", "WARNING": "warning", "CAREFUL": "careful"}
_FG = {Severity.OK: C_GREEN, Severity.WARN: C_YELLOW, Severity.CRIT: C_RED}


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("number expected")
    return float(v)


# Glances 3.x answers /api/3/alert with a list of lists in this order (glances/events.py); 4.x with objects.
_V3_FIELDS = ("begin", "end", "state", "type", "max", "avg", "min", "sum", "count")


def _alert(a: Any) -> dict[str, Any]:
    if isinstance(a, dict):
        return a
    if isinstance(a, list) and len(a) >= 4:
        return dict(zip(_V3_FIELDS, a))
    raise ValueError("alert object expected")


def _sensor(host: str, raw: Any) -> Item | None:
    """One temperature or fan row of ``/sensors`` (OK item: Glances' own alerts stay the problems)."""
    if not isinstance(raw, dict):
        return None
    typ = str(raw.get("type") or "")
    kind = "fan" if typ.startswith("fan") else "temp" if typ.startswith("temperature") else ""
    label = str(raw.get("label") or "")[:40]
    try:
        value = _num(raw.get("value"))
        warn, crit = _num(raw.get("warning")), _num(raw.get("critical"))
    except ValueError:
        return None
    if not kind or not label or value is None:
        return None
    unit = "rpm" if kind == "fan" else "\u00b0F" if str(raw.get("unit") or "").upper() == "F" else "\u00b0C"
    sev = "crit" if crit and value >= crit else "warn" if warn and value >= warn else "ok"
    return Item(f"sensor/{label}", f"{host}: {label}", Severity.OK, f"{value:.0f} {unit}",
                labels={"host": host, "kind": "sensor", "type": kind, "level": sev, "value": f"{value:.1f}"})


class GlancesPlugin(Plugin):
    api = 1
    name = "glances"
    title = "Glances"
    category = "servers"
    summary = "CPU, memory, disk and load of a host running Glances."
    keywords = ('cpu', 'memory', 'load', 'host metrics')
    default_interval = 30.0
    secrets = {"password": "Password for the Glances web server (only when it was started with --password)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Glances URL",
                    "description": "Base URL of the Glances web server, e.g. http://node1.example.net:61208 "
                                   "(the plugin adds /api/4)",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "User name",
                         "description": "Only when Glances was started with --password; empty with a password set means its default user 'glances'",
                         "x-ttywall": {"order": 2}},
            "api_version": {"enum": ["4", "3"], "default": "4", "title": "API version",
                            "description": "4 for Glances 4.x (/api/4), 3 for Glances 3.x (/api/3)",
                            "x-ttywall": {"order": 3, "advanced": True}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored alert types",
                       "description": "One per line, Glances alert types (CPU_USER, MEM, LOAD...) that are never a problem",
                       "x-ttywall": {"order": 4, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What Glances' alert level means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    async def _get(self, ctx: Context, path: str) -> Any:
        headers = {"Accept": "application/json"}
        user = str(ctx.config.get("username") or "")
        pw = ctx.secret("password")
        if pw and not user:
            user = "glances"  # Glances' default user name
        if user:
            pw = ctx.secret("password", required=True) or ""
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        base = str(ctx.config["url"]).rstrip("/")
        ver = "3" if str(ctx.config.get("api_version", "4")) == "3" else "4"
        async with ctx.http().get(f"{base}/api/{ver}{path}", headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Glances rejected the credentials (HTTP {r.status}); check the user name and password")
            if r.status != 200:
                raise ConnectionError(f"Glances answered HTTP {r.status} for {path}")
            try:
                return await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"Glances answered non-JSON for {path}") from None

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ignore = {str(t).upper() for t in (ctx.config.get("ignore") or [])}
        quick = await self._get(ctx, "/quicklook")
        alerts = await self._get(ctx, "/alert")
        system = await self._get(ctx, "/system")
        try:
            sensors = await self._get(ctx, "/sensors")
        except (ConnectionError, ValueError):
            sensors = []  # Glances without the sensors plugin (or without lm-sensors): the rest still works
        try:
            return self._build(sev, ignore, quick, alerts, system, sensors)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Glances ({type(e).__name__})") from None

    def _build(self, sev: Mapping[str, str], ignore: set[str], quick: Any, alerts: Any, system: Any,
               sensors: Any = ()) -> Snapshot:
        if not isinstance(quick, dict) or not isinstance(alerts, list) or not isinstance(system, dict):
            raise ValueError("unexpected shape")
        host = str(system.get("hostname") or "host")[:60]
        cpu, mem, swap = _num(quick.get("cpu")), _num(quick.get("mem")), _num(quick.get("swap"))
        load = _num(quick.get("load"))  # percent of the cores in use (load / cores)
        if cpu is None and mem is None:
            raise ValueError("cpu and mem missing")
        facts: dict[str, Any] = {"host": host, "cpu": cpu, "mem": mem, "swap": swap, "load": load,
                                 "cores": len(quick["percpu"]) if isinstance(quick.get("percpu"), list) else None,
                                 "os": str(system.get("hr_name") or system.get("os_name") or "")[:40]}
        active: dict[str, dict[str, Any]] = {}
        for raw in alerts:
            a = _alert(raw)
            end = a.get("end")
            if isinstance(end, (int, float)) and end > 0:
                continue  # ended
            state = str(a.get("state", "")).upper()
            typ = str(a.get("type") or "").upper()
            if state not in _STATES or not typ or typ in ignore:
                continue
            cur = active.get(typ)
            if cur is None or list(_STATES).index(state) < list(_STATES).index(str(cur["state"]).upper()):
                active[typ] = a
        items = [Item("host", host, Severity.OK, "ok", labels={"host": host, "kind": "host"})]
        for typ, a in sorted(active.items()):
            state = str(a["state"]).upper()
            avg, mx = _num(a.get("avg")), _num(a.get("max"))
            bits = [state.lower()] + ([f"avg {avg:.3g}"] if avg is not None else []) + ([f"max {mx:.3g}"] if mx is not None else [])
            begin = _num(a.get("begin"))
            items.append(Item(f"alert/{typ}", f"{host}: {typ}", Severity.parse(sev[_STATES[state]]), ", ".join(bits),
                              since=begin if begin and begin > 0 else None,
                              labels={"host": host, "kind": "alert", "type": typ}))
        facts["alerts"] = len(active)
        temps = fans = 0
        seen: set[str] = set()
        for raw in sensors if isinstance(sensors, list) else ():
            it = _sensor(host, raw)
            if it is None:
                continue
            if it.key in seen:  # chips often repeat a label ("Composite", "temp1"): keep keys unique
                label = it.key.split("/", 1)[1]
                n = 2
                while f"sensor/{label} ({n})" in seen:
                    n += 1
                it = replace(it, key=f"sensor/{label} ({n})", title=f"{host}: {label} ({n})")
            seen.add(it.key)
            items.append(it)
            if it.labels["type"] == "fan":
                fans += 1
            else:
                temps += 1
        facts["temperatures"], facts["fans"] = temps, fans
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        s = await self._get(ctx, "/system")
        if not isinstance(s, dict):
            raise ValueError("unexpected answer from Glances")
        return f"connected; Glances on {str(s.get('hostname', '?'))[:40]}"


# ---- widgets ---------------------------------------------------------------------------------------------------


class SummaryWidget:
    """CPU, memory, swap and load as meters, with the number of active alerts."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "cpu" not in f:
            notice(canvas, view, "no data")
            return
        y = 0
        for name, key in (("cpu", "cpu"), ("mem", "mem"), ("swap", "swap"), ("load", "load")):
            v = f.get(key)
            if v is None or y >= canvas.h:
                continue
            fg = _FG[threshold_severity(v, 70, 90)]
            meter_row(canvas, y, name, v / 100.0, f"{v:.0f}%", fg, 5, 4)
            y += 1
        if y < canvas.h:
            n = f.get("alerts", 0)
            canvas.text_ellipsis(0, canvas.h - 1 if canvas.h - 1 > y else y, f"{n} active alert{'s' if n != 1 else ''}" if n else "no alerts",
                                 canvas.w, C_YELLOW if n else C_GREEN, bold=bool(n))


class AlertsWidget:
    """Active Glances alerts, worst first. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        alerts = sorted((i for i in view.items if i.key.startswith("alert/")), key=lambda i: (-int(i.severity), i.title))
        if self.max:
            alerts = alerts[: self.max]
        if not alerts:
            notice(canvas, view, "no alerts" if view.items else "no data")
            return
        rows = []
        for i in alerts:
            word, fg = ("CRIT", C_RED) if i.severity is Severity.CRIT else (
                ("WARN", C_YELLOW) if i.severity is Severity.WARN else ("INFO", C_DIM))
            rows.append((Cell(word, fg, True), Cell(i.title, C_WHITE),
                         fmt_age(view.now - i.since) if i.since else "-", Cell(i.detail, C_GREY)))
        draw_table(canvas, (Column("SEV", 4, 10), Column("ALERT", 10, 9), Column("AGE", 3, 7, "r"),
                            Column("DETAIL", 10, 3)), rows)


class SensorsWidget:
    """Temperatures and fans of the host, hottest first, fans last (amber/red from Glances' own limits)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = [i for i in view.items if i.key.startswith("sensor/")]
        if not rows_in:
            notice(canvas, view, "no sensors" if view.items else "no data")
            return
        rows_in.sort(key=lambda i: (i.labels["type"] == "fan", -float(i.labels["value"]), i.title))
        if self.max:
            rows_in = rows_in[: self.max]
        fg = {"crit": C_RED, "warn": C_YELLOW, "ok": C_GREEN}
        rows = [(Cell(i.title.split(": ", 1)[-1], C_WHITE), Cell("FAN" if i.labels["type"] == "fan" else "TEMP", C_GREY),
                 Cell(i.detail, fg.get(i.labels["level"], C_GREEN), i.labels["level"] != "ok")) for i in rows_in]
        draw_table(canvas, (Column("SENSOR", 8, 9), Column("TYPE", 4, 3), Column("VALUE", 6, 10, "r")), rows)


GlancesPlugin.widgets = {"summary": SummaryWidget, "alerts": AlertsWidget, "sensors": SensorsWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
AlertsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
SensorsWidget.size_hints = SizeHints((28, 4), (40, 10), (80, 30), "both")
