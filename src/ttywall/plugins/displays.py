"""displays plugin: the health the display devices report about themselves (docs/plugins/displays.md).

Nothing is fetched from a display (decision D23): the display client pushes CPU, memory, disk, temperature, load,
uptime and power state in its status frames, the server keeps the last one, and this source turns it into items
and a table. There is nothing to configure but the thresholds. Read-only: it only reads what the server holds.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice)

# Set by the application: returns the displays as dicts ``{id, name, enabled, last_seen, status}``.
PROVIDER: Callable[[], list[dict[str, Any]]] | None = None


def set_provider(fn: Callable[[], list[dict[str, Any]]] | None) -> None:
    global PROVIDER
    PROVIDER = fn


def _pair(prefix: str, title: str, warn: float, crit: float, hint: str) -> dict[str, Any]:
    return {f"{prefix}_warn": {"type": "number", "minimum": 0, "default": warn, "title": f"{title} warning",
                               "description": hint},
            f"{prefix}_crit": {"type": "number", "minimum": 0, "default": crit, "title": f"{title} critical"}}


class DisplaysPlugin(Plugin):
    api = 1
    name = "displays"
    title = "Display health"
    category = "builtin"
    summary = "Health of ttywall's own displays."
    keywords = ('screens', 'client', 'connected')
    default_interval = 15.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            **_pair("temp", "Temperature", 80, 85, "Degrees Celsius"),
            **_pair("disk", "Disk", 90, 97, "Percent of the root file system used"),
            **_pair("mem", "Memory", 90, 97, "Percent of memory in use (without caches)"),
            "load_factor": {"type": "number", "minimum": 0, "default": 2, "title": "Load per core",
                            "description": "Warning when the one-minute load is above this many times the CPU cores "
                                           "(0 = off)"},
            "clock_warn": {"type": "number", "minimum": 0, "default": 60, "title": "Clock off warning",
                           "description": "Warning when a display's clock differs from the server's by this many seconds "
                                          "(0 = off). The server's own clock is the reference"},
            "clock_crit": {"type": "number", "minimum": 0, "default": 3600, "title": "Clock off critical",
                           "description": "Critical when the difference is this many seconds (0 = off)"},
            "throttled": {"enum": ["ok", "info", "warn", "crit"], "default": "warn", "title": "Under-voltage",
                          "description": "Severity while a Raspberry Pi reports under-voltage or throttling now"},
            "offline_after": {"type": "integer", "minimum": 30, "default": 300, "title": "Offline after",
                              "description": "Seconds without a status frame before a display's health is no longer shown",
                              "x-ttywall": {"unit": "s", "advanced": True}},
            "offline_unknown": {"type": "integer", "minimum": 0, "default": 0, "title": "Unknown when offline for",
                                "description": "Seconds without a status frame before a display becomes an unknown "
                                               "problem (0 = never: a display switched off at night is no problem)",
                                "x-ttywall": {"unit": "s", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def poll(self, ctx: Context) -> Snapshot:
        rows = list(PROVIDER()) if PROVIDER else []
        return build_snapshot(rows, ctx.config, self._now())


def _num(st: Mapping[str, Any], key: str) -> float | None:
    v = st.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _level(v: float | None, warn: float, crit: float) -> Severity:
    if v is None:
        return Severity.OK
    return Severity.CRIT if v >= crit else Severity.WARN if v >= warn else Severity.OK


def build_snapshot(rows: list[dict[str, Any]], cfg: Mapping[str, Any], now: float) -> Snapshot:
    g = lambda k, d: float(cfg.get(k, d) if cfg.get(k) is not None else d)  # noqa: E731
    offline_after = g("offline_after", 300)
    offline_unknown = g("offline_unknown", 0)
    throttled_sev = Severity.parse(str(cfg.get("throttled", "warn")))
    items: list[Item] = []
    table: list[dict[str, Any]] = []
    for r in sorted(rows, key=lambda r: str(r.get("name", ""))):
        if not r.get("enabled", True):
            continue
        st = r.get("status") or {}
        seen = r.get("last_seen")
        age = None if seen is None else max(0.0, now - float(seen))
        online = age is not None and age <= offline_after
        entry: dict[str, Any] = {"id": str(r["id"]), "name": str(r.get("name") or r["id"]), "online": online, "age": age}
        for k in ("cpu_pct", "load1", "cores", "mem_pct", "disk_pct", "temp_c", "host_uptime"):
            v = _num(st, k)
            if v is not None:
                entry[k] = v
        th = st.get("throttled")
        if isinstance(th, int) and not isinstance(th, bool):
            entry["throttled"] = th
        skew = _num(st, "clock_skew")
        if skew is not None:
            entry["clock_skew"] = skew
        table.append(entry)
        if not online:
            # silent for offline_after: its last readings are stale, so no health item; with offline_unknown set, a
            # display that stays away that long becomes an unknown problem (off by default)
            if offline_unknown > 0 and age is not None and age >= offline_unknown:
                items.append(Item(entry["id"], entry["name"], Severity.UNKNOWN, f"offline (no status for over {fmt_age(offline_unknown)})",
                                  labels={"kind": "display"}))
            continue
        bad: list[tuple[Severity, str]] = []
        for key, label, unit, w, c in (("temp_c", "temp", "C", g("temp_warn", 80), g("temp_crit", 85)),
                                       ("disk_pct", "disk", "%", g("disk_warn", 90), g("disk_crit", 97)),
                                       ("mem_pct", "memory", "%", g("mem_warn", 90), g("mem_crit", 97))):
            sev = _level(entry.get(key), w, c)
            if sev > Severity.OK:
                bad.append((sev, f"{label} {entry[key]:.0f}{unit}"))
        load, cores, factor = entry.get("load1"), entry.get("cores"), g("load_factor", 2)
        if load is not None and cores and factor > 0 and load > cores * factor:
            bad.append((Severity.WARN, f"load {load:.1f}"))
        skew = entry.get("clock_skew")
        if skew is not None:
            a = abs(skew)
            cw, cc = g("clock_warn", 60), g("clock_crit", 3600)
            sev = Severity.CRIT if cc > 0 and a >= cc else Severity.WARN if cw > 0 and a >= cw else Severity.OK
            if sev > Severity.OK:
                bad.append((sev, f"clock {'ahead' if skew > 0 else 'behind'} by {fmt_age(a)}"))
        if isinstance(th, int) and th & 0x5 and throttled_sev > Severity.OK:  # under-voltage or throttled now
            bad.append((throttled_sev, "under-voltage" if th & 0x1 else "throttled"))
        worst = max((s for s, _ in bad), default=Severity.OK)
        shown = [k for k in ("cpu_pct", "mem_pct", "disk_pct", "temp_c") if k in entry]
        detail = ", ".join(t for _, t in bad) if bad else ("healthy" if shown else "no health data yet")
        items.append(Item(entry["id"], entry["name"], worst, detail, labels={"kind": "display"}))
    return Snapshot(items=items, facts={"kind": "displays", "count": len(table), "displays": table})


COLUMNS = (
    Column("DISPLAY", 6, 10, max_width=20),
    Column("LAST", 4, 4, "r"),
    Column("CPU", 4, 6, "r"),
    Column("MEM", 4, 7, "r"),
    Column("DISK", 4, 8, "r"),
    Column("TEMP", 5, 9, "r"),
    Column("LOAD", 4, 3, "r"),
    Column("UP", 3, 2, "r"),
)


def _fmt(entry: Mapping[str, Any], key: str, unit: str, sev: Severity, digits: int = 0) -> Cell:
    v = entry.get(key)
    if v is None:
        return Cell("-", C_DIM)
    fg = {Severity.CRIT: C_RED, Severity.WARN: C_YELLOW}.get(sev, C_GREY)
    return Cell(f"{v:.{digits}f}{unit}", fg, sev > Severity.OK)


class TableWidget:
    """One row per display: last seen, CPU, memory, disk, temperature, load, host uptime. Thresholds colour a cell."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.t = (float(o.get("temp_warn", 80)), float(o.get("temp_crit", 85)))
        self.d = (float(o.get("disk_warn", 90)), float(o.get("disk_crit", 97)))
        self.m = (float(o.get("mem_warn", 90)), float(o.get("mem_crit", 97)))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        shown = view.facts.get("displays") or ()
        if not shown:
            notice(canvas, view, "no displays" if view.items or view.facts else "no data")
            return
        rows = []
        for e in shown:
            online = e.get("online")
            name = Cell(("" if online else "! ") + str(e["name"]), C_WHITE if online else C_DIM)
            age = e.get("age")
            up = e.get("host_uptime")
            rows.append((name, Cell(fmt_age(age), C_GREEN if online else C_RED),
                         _fmt(e, "cpu_pct", "%", Severity.OK),
                         _fmt(e, "mem_pct", "%", _level(e.get("mem_pct"), *self.m)),
                         _fmt(e, "disk_pct", "%", _level(e.get("disk_pct"), *self.d)),
                         _fmt(e, "temp_c", "C", _level(e.get("temp_c"), *self.t)),
                         _fmt(e, "load1", "", Severity.OK, 1),
                         Cell(fmt_age(up) if up is not None else "-", C_GREY)))
        draw_table(canvas, COLUMNS, rows)


DisplaysPlugin.widgets = {"table": TableWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
TableWidget.size_hints = SizeHints((40, 6), (100, 12), None, "both")
