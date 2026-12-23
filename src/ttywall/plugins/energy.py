"""energy plugin: solar, battery and grid power flow from Home Assistant energy sensors (docs/plugins/energy.md).

Read-only and without a connection of its own: it reads the facts a ``homeassistant`` source of yours already
publishes (``entity/<entity id>/value``, ``.../unit``, ``.../avail``) through ``ctx.fact`` (plugin API 1.10) and turns
them into one set of power facts, a flow diagram and daily bars. Nothing is sent to Home Assistant.
"""

from __future__ import annotations

import time
from typing import Any, Mapping

from ttywall.plugin_api import Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._energy_box import PixelFlow
from ttywall.plugins._energy_day import DayRecorder
from ttywall.plugins._common import spark, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, C_CYAN, C_BLUE, bar, fmt_num, notice

SEVERITY_DEFAULTS = {"grid_outage": "crit", "battery_low": "warn", "battery_critical": "crit"}
SEVERITY_TITLES = {"grid_outage": "Grid outage", "battery_low": "Battery below the low level",
                   "battery_critical": "Battery below the critical level"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
ENTITY_RE = r"^[a-z0-9_]+\.[A-Za-z0-9_]+$"
OFF_WORDS = {"off", "false", "lost", "outage", "offline", "disconnected", "0", "down"}

POWER_UNITS = {"w": 1.0, "kw": 1000.0, "mw": 1e6}
ENERGY_UNITS = {"wh": 0.001, "kwh": 1.0, "mwh": 1000.0}

# option -> (group, title, description)
POWER_OPTS = {
    "pv": "Solar production (power)",
    "load": "House consumption (power; computed from the other flows when empty)",
    "grid": "Grid power, one signed sensor (positive = import)",
    "grid_import": "Grid import power (when import and export are separate sensors)",
    "grid_export": "Grid export power (when import and export are separate sensors)",
    "battery_power": "Battery power, one signed sensor (positive = charging)",
}
ENERGY_OPTS = {
    "pv_today": "Solar produced today (energy)",
    "load_today": "House consumption today (energy)",
    "import_today": "Grid import today (energy)",
    "export_today": "Grid export today (energy)",
}
OTHER_OPTS = {
    "battery_soc": "Battery charge level (%)",
    "grid_voltage": "Grid voltage (V): below outage_below_v is an outage",
    "grid_online": "Grid on/off sensor (off, lost, outage = an outage)",
}
ENTITY_OPTS = {**POWER_OPTS, **ENERGY_OPTS, **OTHER_OPTS}
# sources start side by side: the Home Assistant source may need a moment for its first states, so "no values yet"
# becomes a grey problem only when nothing has arrived this long after the start
START_GRACE_S = 60.0
SPARK_KEEP = 240  # points of a power series kept in the facts (a widget shows as many as it is wide)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return float(v)


class EnergyPlugin(Plugin):
    api = 1
    name = "energy"
    title = "Energy (solar, battery, grid)"
    category = "energy"
    page_scenes = ("energy",)
    summary = "Solar, battery and grid power flow from the energy sensors of a Home Assistant source."
    keywords = ("solar", "pv", "battery", "grid", "inverter", "power", "electricity")
    default_interval = 10.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["source"],
        "properties": {
            "source": {"type": "string", "pattern": r"^[A-Za-z0-9_-]+$", "title": "Home Assistant source",
                       "description": "Id of a homeassistant source of yours; the entities below must be selected there "
                                      "(its entities or aux_entities option) so that it publishes them",
                       "x-ttywall": {"order": 1, "source_types": ["homeassistant"]}},
            **{k: {"type": "string", "pattern": ENTITY_RE, "title": t,
                   "description": "Home Assistant entity id, e.g. sensor.example_" + k,
                   "x-ttywall": {"order": 2 + n, "group": "Entities"}}
               for n, (k, t) in enumerate(ENTITY_OPTS.items())},
            "grid_invert": {"type": "boolean", "default": False, "title": "Grid sensor: positive = export",
                            "description": "Turn the sign of the single grid sensor",
                            "x-ttywall": {"order": 20, "group": "Signs"}},
            "battery_invert": {"type": "boolean", "default": False, "title": "Battery sensor: positive = discharging",
                               "description": "Turn the sign of the battery power sensor",
                               "x-ttywall": {"order": 21, "group": "Signs"}},
            "battery_low_pct": {"type": "integer", "minimum": 0, "maximum": 100, "default": 20,
                                "title": "Battery low at", "description": "Percent; 0 = never a problem",
                                "x-ttywall": {"order": 22, "group": "Problems", "unit": "%"}},
            "battery_critical_pct": {"type": "integer", "minimum": 0, "maximum": 100, "default": 10,
                                     "title": "Battery critical at", "description": "Percent; 0 = never a problem",
                                     "x-ttywall": {"order": 23, "group": "Problems", "unit": "%"}},
            "outage_below_v": {"type": "number", "minimum": 0, "maximum": 1000, "default": 80,
                               "title": "Outage below", "description": "Grid voltage at or under which the grid counts as down",
                               "x-ttywall": {"order": 24, "group": "Problems", "unit": "V"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": SEVERITY_TITLES[k]}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 25, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any], **_: Any):  # type: ignore[override]
        if not any(options.get(k) for k in ENTITY_OPTS):
            return ("pv", "name at least one entity (pv, load, grid, battery_soc, ...)")
        lo, crit = options.get("battery_low_pct", 20), options.get("battery_critical_pct", 10)
        if lo and crit and crit > lo:
            return ("battery_critical_pct", "must not be above battery_low_pct")
        return None

    def __init__(self) -> None:
        self._started: float | None = None
        self._day = DayRecorder()

    # ---- reading ---------------------------------------------------------------------------------------------

    def _read(self, ctx: Context, entity: str, units: Mapping[str, float], default_unit: str) -> float | None:
        """The numeric value of an entity of the Home Assistant source, converted to W or kWh; None = not known."""
        src = ctx.config["source"]
        base = f"entity/{entity}/"
        if ctx.fact(src, base + "avail", 1) == 0:
            return None
        v = _num(ctx.fact(src, base + "value"))
        if v is None:
            return None
        unit = str(ctx.fact(src, base + "unit", default_unit) or default_unit).strip().lower()
        if unit not in units:  # a unit we do not know is not guessed
            return None
        return v * units[unit]

    def _series(self, ctx: Context, opt: str, sign: int) -> list[float]:
        """The sparkline series of a mapped entity, in W (kW converted by the entity's unit); [] = none or unknown unit."""
        ent = ctx.config.get(opt)
        if not ent:
            return []
        src, base = ctx.config["source"], f"entity/{ent}/"
        raw = ctx.fact(src, base + "spark")
        unit = str(ctx.fact(src, base + "unit", "w") or "w").strip().lower()
        if not isinstance(raw, (list, tuple)) or unit not in POWER_UNITS:
            return []
        k = POWER_UNITS[unit] * sign
        vals = [_num(v) for v in raw]
        return [round(v * k, 1) for v in vals if v is not None][-SPARK_KEEP:]

    def read_all(self, ctx: Context) -> dict[str, Any]:
        cfg = ctx.config
        out: dict[str, Any] = {}
        for k in POWER_OPTS:
            if cfg.get(k):
                out[k] = self._read(ctx, cfg[k], POWER_UNITS, "w")
        for k in ENERGY_OPTS:
            if cfg.get(k):
                out[k] = self._read(ctx, cfg[k], ENERGY_UNITS, "kwh")
        if cfg.get("battery_soc"):
            out["battery_soc"] = self._read(ctx, cfg["battery_soc"], {"%": 1.0}, "%")
        if cfg.get("grid_voltage"):
            out["grid_voltage"] = self._read(ctx, cfg["grid_voltage"], {"v": 1.0, "kv": 1000.0}, "v")
        if cfg.get("grid_online"):
            src, base = cfg["source"], f"entity/{cfg['grid_online']}/"
            st = ctx.fact(src, base + "state")
            if ctx.fact(src, base + "avail", 1) == 0 or not isinstance(st, str):
                out["grid_online"] = None
            else:
                out["grid_online"] = st.strip().lower() not in OFF_WORDS
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        return self._day.attach(ctx, await self._current(ctx), self.name)

    async def _current(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        h = ctx.source_state(cfg["source"])
        if h is not None and not h.fresh and h.age is not None:
            # the store keeps the last facts of a failed source: they must not pass as current (plugin API 1.13)
            self._started = self._started or time.monotonic()
            return Snapshot(items=[Item("data", "Energy", Severity.UNKNOWN,
                                        f"source {cfg['source']!r} is {h.state.replace('_', ' ')} "
                                        f"(last update {fmt_age(h.age)} ago): values not current")],
                            facts={"has_data": 0})
        r = self.read_all(ctx)
        facts: dict[str, Any] = {}
        items: list[Item] = []
        known = {k: v for k, v in r.items() if v is not None and k != "grid_online"}
        if self._started is None:
            self._started = time.monotonic()
        if not known and r.get("grid_online") is None:
            if time.monotonic() - self._started < START_GRACE_S:
                return Snapshot(items=[], facts={"has_data": 0})
            items.append(Item("data", "Energy", Severity.UNKNOWN,
                              f"no values yet from source {cfg['source']!r} (is it running, and does it select "
                              "these entities?)"))
            return Snapshot(items=items, facts={"has_data": 0})

        pv, load = r.get("pv"), r.get("load")
        grid = r.get("grid")
        if grid is not None and cfg.get("grid_invert"):
            grid = -grid
        if not cfg.get("grid") and (cfg.get("grid_import") or cfg.get("grid_export")):
            # every configured half must be known: a missing export is not taken as 0
            halves = [r.get(k) for k in ("grid_import", "grid_export") if cfg.get(k)]
            if all(v is not None for v in halves):
                grid = (r.get("grid_import") or 0.0) - (r.get("grid_export") or 0.0)
        batt = r.get("battery_power")
        if batt is not None and cfg.get("battery_invert"):
            batt = -batt
        batt_known = batt is not None or not cfg.get("battery_power")
        if load is None and pv is not None and grid is not None and batt_known:  # the house takes what is left
            load = max(0.0, pv + grid - (batt or 0.0))
        soc = r.get("battery_soc")
        facts["has_data"] = 1
        for k, v in (("pv", pv), ("load", load), ("grid", grid), ("battery", batt)):
            if v is not None:
                facts[f"{k}_w"] = round(v, 1)
                facts[f"{k}_kw"] = round(v / 1000.0, 3)
        if soc is not None:
            facts["battery_pct"] = round(soc, 1)
        for k in ("pv_today", "load_today", "import_today", "export_today"):
            if r.get(k) is not None:
                facts[f"{k}_kwh"] = round(r[k], 2)
        pvd, ld, imp = r.get("pv_today"), r.get("load_today"), r.get("import_today")
        if ld and ld > 0 and imp is not None:
            facts["self_sufficiency_pct"] = round(min(100.0, max(0.0, (ld - imp) / ld * 100.0)), 1)
        if pvd and pvd > 0 and r.get("export_today") is not None:
            facts["self_consumption_pct"] = round(min(100.0, max(0.0, (pvd - r["export_today"]) / pvd * 100.0)), 1)

        # sparklines: the series the Home Assistant source keeps for the sensors (None when it keeps none)
        for key, opt, sign in (("pv", "pv", 1), ("load", "load", 1), ("grid", "grid", -1 if cfg.get("grid_invert") else 1),
                               ("battery", "battery_power", -1 if cfg.get("battery_invert") else 1)):
            ser = self._series(ctx, opt, sign)
            if ser:
                facts[f"{key}_spark"] = ser

        # problems
        outage = None
        if r.get("grid_online") is False:
            outage = "grid reported offline"
        elif r.get("grid_voltage") is not None and r["grid_voltage"] <= float(cfg.get("outage_below_v", 80)):
            outage = f"grid voltage {fmt_num(r['grid_voltage'])} V"
        if outage is not None:
            facts["grid_ok"] = 0
            items.append(Item("grid", "Grid", Severity.parse(sev["grid_outage"]), "outage: " + outage,
                              labels={"kind": "grid"}))
        elif r.get("grid_online") is True or r.get("grid_voltage") is not None:
            facts["grid_ok"] = 1
            items.append(Item("grid", "Grid", Severity.OK, "grid power present", labels={"kind": "grid"}))
        if soc is not None:
            lo, crit = int(cfg.get("battery_low_pct", 20)), int(cfg.get("battery_critical_pct", 10))
            s, why = Severity.OK, f"{fmt_num(soc)}%"
            if crit and soc <= crit:
                s, why = Severity.parse(sev["battery_critical"]), f"critical, {fmt_num(soc)}% left"
            elif lo and soc <= lo:
                s, why = Severity.parse(sev["battery_low"]), f"low, {fmt_num(soc)}% left"
            items.append(Item("battery", "Battery", s, why, labels={"kind": "battery"}))
        facts["strip"] = " ".join(b for b in (
            f"PV {fmt_w(pv)}" if pv is not None else "", f"{fmt_num(soc)}%" if soc is not None else "") if b) or "energy"
        return Snapshot(items=items, facts=facts)

    async def test(self, ctx: Context) -> str:  # type: ignore[override]
        snap = await self.poll(ctx)
        if not snap.facts.get("has_data"):
            raise ValueError(snap.items[0].detail if snap.items else
                             f"no values yet from source {ctx.config['source']!r} (is it running, and does it select "
                             "these entities?)")
        return "reading " + ", ".join(sorted(k for k in snap.facts if k.endswith("_w") or k == "battery_pct"))


# ---- widgets ---------------------------------------------------------------------------------------------------

def fmt_age(sec: float) -> str:
    sec = int(sec)
    return f"{sec}s" if sec < 120 else f"{sec // 60} min" if sec < 7200 else f"{sec // 3600} h"


def fmt_w(w: float | None) -> str:
    """Power in at most 6 characters: ``850W``, ``3.2kW``, ``12kW``."""
    if w is None:
        return "--"
    a = abs(w)
    if a < 1000:
        return f"{int(round(a))}W"
    kw = a / 1000.0
    return f"{kw:.1f}kW" if kw < 10 else f"{kw:.0f}kW"


def _w(view: SourceView, key: str) -> float | None:
    return _num(view.facts.get(key))


def _centre(canvas: Canvas, x: int, y: int, w: int, text: str, fg: int, bold: bool = False) -> None:
    text = text[:w]
    canvas.text(x + (w - len(text)) // 2, y, text, fg, bold=bold)


def _arrow(canvas: Canvas, x: int, y: int, w: int, flow: float | None, right_positive: bool, fg: int, arrows: bool) -> None:
    """A horizontal flow arrow of width ``w``; flow > 0 points the way ``right_positive`` says; dim dashes when idle."""
    if w <= 0:
        return
    if flow is None or abs(flow) < 10:
        canvas.text(x, y, "-" * min(w, 3) if w < 4 else "." * w, C_DIM)
        return
    right = (flow > 0) == right_positive
    head = ("\u2192" if right else "\u2190") if arrows else (">" if right else "<")
    body = "-" * max(0, w - 1) if not arrows else "\u2500" * max(0, w - 1)
    line = body + head if right else head + body
    canvas.text(x, y, line, fg, bold=True)


class FlowWidget(PixelFlow):
    """Solar on top, grid | house | battery below, arrows with the power between them. Options: ``pixels``. On a
    graphics display whose client shows pixel boxes it is a picture (``plugins/_energy_box.py``)."""

    size_hints = SizeHints((40, 8), (70, 14), None, "both")
    options_schema: dict[str, Any] = {"type": "object", "properties": {
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.options = dict(options or {})
        self.init_pixels(self.options)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("has_data"):
            notice(canvas, view, "no energy data")
            return
        arrows = bool(canvas.glyphs.arrows)
        w, h = canvas.w, canvas.h
        pv, load, grid, batt, soc = (_w(view, "pv_w"), _w(view, "load_w"), _w(view, "grid_w"), _w(view, "battery_w"),
                                     _w(view, "battery_pct"))
        node = max(7, min(16, w // 4))
        gap = max(1, min(24, (w - 3 * node) // 2))
        total = 3 * node + 2 * gap
        x0 = (w - total) // 2
        has_pv = pv is not None
        # vertical budget: PV block (2 rows) + connector rows + middle block (3 rows)
        mid_h = 3 if h >= 6 else 2
        top_h = 2 if has_pv else 0
        spare = max(0, h - mid_h - top_h)
        conn = min(spare, 2 if h < 14 else 4) if has_pv else 0
        used = top_h + conn + mid_h
        y0 = max(0, (h - used) // 2)
        cx = x0 + node + gap
        # solar
        if has_pv:
            _centre(canvas, cx, y0, node, "SOLAR", C_YELLOW, True)
            _centre(canvas, cx, y0 + 1, node, fmt_w(pv), C_YELLOW if pv and pv >= 10 else C_DIM, True)
            for i in range(conn):
                ch = ("\u2193" if arrows else "v") if i == conn - 1 else ("\u2502" if arrows else "|")
                active = pv is not None and pv >= 10
                canvas.text(cx + node // 2, y0 + top_h + i, ch if active else ".", C_YELLOW if active else C_DIM, bold=active)
        ym = y0 + top_h + conn
        # grid
        gfg = C_CYAN
        if f.get("grid_ok") == 0:
            gfg = C_RED
        _centre(canvas, x0, ym, node, "GRID", gfg, True)
        _centre(canvas, x0, ym + 1, node, "OUTAGE" if f.get("grid_ok") == 0 else fmt_w(None if grid is None else abs(grid)),
                gfg if f.get("grid_ok") == 0 or (grid is not None and abs(grid) >= 10) else C_DIM, True)
        if mid_h >= 3 and grid is not None and abs(grid) >= 10:
            _centre(canvas, x0, ym + 2, node, "import" if grid > 0 else "export", C_GREY)
        # house
        _centre(canvas, cx, ym, node, "HOME", C_WHITE, True)
        _centre(canvas, cx, ym + 1, node, fmt_w(load), C_WHITE, True)
        # battery
        bx = cx + node + gap
        # the battery item carries the source's own levels and severity mapping (and the user's rules)
        bit = view.item("battery")
        bfg = {Severity.CRIT: C_RED, Severity.WARN: C_YELLOW}.get(bit.severity, C_GREEN) if bit else C_GREEN
        _centre(canvas, bx, ym, node, "BATTERY", bfg, True)
        has_batt = soc is not None or batt is not None
        _centre(canvas, bx, ym + 1, node, f"{fmt_num(soc)}%" if soc is not None else fmt_w(batt), bfg if has_batt else C_DIM, True)
        if mid_h >= 3 and soc is not None and batt is not None and abs(batt) >= 10:
            _centre(canvas, bx, ym + 2, node, ("chg " if batt > 0 else "dis ") + fmt_w(abs(batt)), C_GREY)
        # arrows between the nodes: grid -> house (import), house -> battery (charging)
        ay = ym + 1
        if gap >= 2:
            _arrow(canvas, x0 + node, ay, gap, grid, True, C_CYAN, arrows)
            _arrow(canvas, cx + node, ay, gap, batt, True, C_GREEN, arrows)
            for gx, val in ((x0 + node, grid), (cx + node, batt)):
                if val is not None and abs(val) >= 10 and gap >= 5:
                    _centre(canvas, gx, ym, gap, fmt_w(abs(val)), C_GREY)


class TodayWidget:
    """Bars of today's energy: solar, house, grid import and export, with the self-sufficiency. Options: none."""

    size_hints = SizeHints((32, 4), (60, 8), None, "both")

    ROWS = (("Solar", "pv_today_kwh", C_YELLOW), ("House", "load_today_kwh", C_WHITE),
            ("Import", "import_today_kwh", C_CYAN), ("Export", "export_today_kwh", C_BLUE))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.options = dict(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        rows = [(n, _num(f.get(k)), fg) for n, k, fg in self.ROWS if _num(f.get(k)) is not None]
        if not rows:
            notice(canvas, view, "no daily energy sensors")
            return
        top = max(v for _, v, _ in rows) or 1.0
        name_w = 7
        val_w = max(len(f"{fmt_num(v)} kWh") for _, v, _ in rows)
        y = 0
        for name, v, fg in rows:
            if y >= canvas.h:
                break
            text = f"{fmt_num(v)} kWh".rjust(val_w)
            canvas.text(0, y, name[:name_w], C_WHITE)
            bw = canvas.w - name_w - val_w - 2
            if bw >= 3:
                bar(canvas, name_w + 1, y, bw, v / top, fg)
            canvas.text(max(name_w + 1, canvas.w - val_w), y, text, fg)
            y += 1
        ss = _num(f.get("self_sufficiency_pct"))
        if ss is not None and y < canvas.h:
            canvas.text(0, y, f"Self-sufficient {fmt_num(ss)}%", C_GREEN if ss >= 50 else C_GREY)


class PowerWidget:
    """Sparklines of solar, house, grid and battery power over the last samples, with the current signed value.
    Rows appear for the series the source has (Home Assistant history, or the samples a direct source keeps)."""

    size_hints = SizeHints((30, 3), (60, 8), None, "both")
    ROWS = (("Solar", "pv", C_YELLOW), ("House", "load", C_WHITE), ("Grid", "grid", C_CYAN), ("Battery", "battery", C_GREEN))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.options = dict(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        rows = [(n, k, fg) for n, k, fg in self.ROWS if isinstance(f.get(f"{k}_spark"), list)
                and len(f[f"{k}_spark"]) >= 2]
        if not f.get("has_data") or not rows:
            notice(canvas, view, "no power history yet")
            return
        name_w, val_w = 7, 7
        for y, (name, k, fg) in enumerate(rows[: canvas.h]):
            canvas.text(0, y, name, C_WHITE)
            cur = _num(f.get(f"{k}_w"))
            # signed, like the facts: grid below 0 = export, battery below 0 = discharging
            val = ("-" if cur is not None and round(cur) < 0 else "") + fmt_w(cur)
            canvas.text(max(name_w, canvas.w - val_w), y, val.rjust(val_w), fg, bold=True)
            sw = canvas.w - name_w - val_w - 2
            if sw >= 3:
                spark(canvas, name_w + 1, y, sw, f[f"{k}_spark"], fg, unit="W")


EnergyPlugin.widgets = {"flow": FlowWidget, "today": TodayWidget, "power": PowerWidget}
