"""The core weather widgets and the history graph (issue #162): text versions of a wind compass, a pressure or rain
trend, sun times, a forecast strip and a general multi-row history graph, for any source that publishes the facts or
the time series (``weatherflow``, ``weather``, ``mqtt_topic``, ``energy``, ``unifi`` ...). Pixel versions are separate
(issues #564, #568) and will reuse the reading and formatting helpers here.

Widgets (box ``widget`` names): ``wind``, ``trend``, ``suntimes``, ``forecast``, ``history``. Common options:
``source`` (the source id), ``stale`` (seconds after which the values blank to ``---``; a stale number must never look
live), and the fact keys each widget reads (defaults are the ones of the ``weatherflow`` and ``weather`` sources).

The rules of the weather design (professional displays) that the text versions keep:

* every number has its unit and its statistic (``avg 14.2 km/h``, ``gust 19.1 km/h``, ``QNH`` style labels);
* the age of the data is on the page (``obs 14:52, 6 s``), and past ``stale`` the values show ``---`` in dim, not red;
* colour only for a threshold state (a configured ``warn``/``crit`` limit, or a fixed standard band: wind from Beaufort
  8); unknown or missing is grey; everything else is neutral text;
* fixed scales and fixed positions: a graph never stretches to its data when ``min``/``max`` are given, otherwise it
  snaps to a round range; the newest value is at the right edge;
* min and max come with their times (``max 18.4 @13:12  min 6.1 @05:47``), derived values are marked (``Δ3h``).

Time series come from ``view.series`` (plugin API 1.8: ``(epoch, value)`` points, any spacing) or, when a source offers
none, from an evenly spaced list fact ending now (the ``*_history`` facts of ``weatherflow``). Text from sources and
options is sanitised by the canvas; nothing here sends anything anywhere.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from ttywall.core.astro import sun_crossings
from ttywall.core.wxkinds import WX_KINDS
from ttywall.core.state import SourceState, SourceView, Store
from ttywall.core import wxunits
from ttywall.plugins import _weather as wx
from ttywall.render import boxunits
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize
from ttywall.render.raster import PixelCanvas
from ttywall.render.tempramp import draw_range_bars, temp_colour

NO_VALUE = "---"
COMPASS16 = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
BEAUFORT = ("Calm", "Light air", "Light breeze", "Gentle breeze", "Moderate breeze", "Fresh breeze", "Strong breeze",
            "Near gale", "Gale", "Strong gale", "Storm", "Violent storm", "Hurricane")
_BFT_MS = (0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7)  # upper edges of force 0..11, m/s
TO_MS = {"m/s": 1.0, "ms": 1.0, "km/h": 1 / 3.6, "kmh": 1 / 3.6, "mph": 0.44704, "kn": 0.514444, "kt": 0.514444}
CALM_MS = 0.51  # under 1 kt the direction is not shown (CALM)
STALE_OBS = 600.0
STALE_FORECAST = 3 * 3600.0
HOURS_MAX = 168
MAX_ROWS = 6
HPA_PER_INHG = 33.8639

# the pixel weather widgets (#564, render/wxwidgets.py): a text version each, a picture on graphics displays
CORE_WIDGETS = ("wind", "trend", "suntimes", "forecast", "history", *WX_KINDS)

_STR = {"type": "string", "maxLength": 200}
_THRESHOLDS = {
    "type": "object", "additionalProperties": False,
    "properties": {"warn": {"type": "number"}, "crit": {"type": "number"}, "direction": {"enum": ["above", "below"]}},
}
_STALE = {"type": "number", "minimum": 10, "maximum": 604800, "title": "Stale after (s)",
          "description": "past this age of the source's data the values show --- (dim)"}
_HOURS = {"type": "number", "minimum": 1, "maximum": HOURS_MAX,
          "description": "default 24, or the source's history_hours when every row reads a list fact"}
_COMMON = {"source": {"type": "string", "maxLength": 64, "title": "Source"}, "stale": _STALE}
_GRAPH_ROW = {
    "label": {"type": "string", "maxLength": 40}, "source": {"type": "string", "maxLength": 64},
    "series": {"type": "string", "maxLength": 64, "description": "name of a series the source published"},
    "fact": {"type": "string", "maxLength": 200, "description": "an evenly spaced list fact ending now (when no series)"},
    "value": {"type": "string", "maxLength": 200, "description": "fact with the current value (default: the last point)"},
    "unit": {"type": "string", "maxLength": 16}, "unit_fact": {"type": "string", "maxLength": 200},
    "min": {"type": "number"}, "max": {"type": "number"}, "digits": {"type": "integer", "minimum": 0, "maximum": 4},
    "style": {"enum": ["area", "line"]}, "thresholds": _THRESHOLDS,
    "step": {"type": "number", "minimum": 1, "description": "list fact: seconds between points"},
}
HISTORY_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["rows"],
    "properties": {**_COMMON, "hours": _HOURS,
                   **boxunits.unit_options(*wxunits.QUANTITIES),
                   "rows": {"type": "array", "minItems": 1, "maxItems": MAX_ROWS,
                            "items": {"type": "object", "additionalProperties": False, "properties": _GRAPH_ROW}}},
}
WIND_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {**_COMMON, **boxunits.unit_options("wind"),
                   "dir": {**_STR, "default": "wind_dir"}, "speed": {**_STR, "default": "wind"},
                   "gust": {**_STR, "default": "wind_gust"}, "lull": {**_STR, "default": "wind_lull"},
                   "spread": {**_STR, "default": "wind_dir_hist",
                              "description": "fact: eight counts of the last 10 minutes per 45 degree sector (N, NE ...)"},
                   "unit": {"type": "string", "maxLength": 16, "description": "default: the fact wind_unit"},
                   "average": {"type": "string", "maxLength": 12, "default": "avg", "description": "the statistic of the speed"},
                   "thresholds": _THRESHOLDS},
}
TREND_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {**_COMMON, "kind": {"enum": ["pressure", "rain"], "default": "pressure"},
                   **boxunits.unit_options("press", "rain"),
                   "label": {"type": "string", "maxLength": 40},
                   "value": {**_STR, "description": "fact with the current value (default pressure / rain_today)"},
                   "fact": {**_STR, "description": "list fact for the graph (default pressure_history / rain_history)"},
                   "series": {"type": "string", "maxLength": 64}, "unit": {"type": "string", "maxLength": 16},
                   "unit_fact": _STR, "delta": {**_STR, "description": "fact with the change per 3 h (default pressure_trend)"},
                   "hours": _HOURS,
                   "min": {"type": "number"}, "max": {"type": "number"}, "digits": {"type": "integer", "minimum": 0, "maximum": 4}},
}
SUN_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {**_COMMON, "sunrise": {**_STR, "default": "sunrise", "description": "fact: epoch seconds, ISO time or HH:MM"},
                   "sunset": {**_STR, "default": "sunset"},
                   "latitude": {"type": "number", "minimum": -90, "maximum": 90,
                                "description": "with longitude: computed here when the source has no sun times"},
                   "longitude": {"type": "number", "minimum": -180, "maximum": 180}},
}
FORECAST_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {**_COMMON, "stale": {**_STALE, "default": int(STALE_FORECAST)}, **boxunits.unit_options("temp", "wind", "rain"),
                   "mode": {"enum": ["daily", "hourly", "chart"], "default": "daily",
                            "description": "chart: graphs of the hourly forecast (temperature, feels like, rain, wind)"},
                   "count": {"type": "integer", "minimum": 1, "maximum": 48,
                             "description": "columns (at most 14), or hours of the chart (default: as many as fit)"},
                   "step": {"type": "integer", "minimum": 1, "maximum": 24, "default": 3, "description": "hourly: hours between columns"}},
}
_PIXELS = {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
           "description": "auto: a picture on graphics displays that support it; off: always text"}

HISTORY_SCHEMA["properties"]["pixels"] = _PIXELS   # the history graph is a picture on graphics displays (render/historypixels.py)


def _wx_schema(**extra: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "properties": {**_COMMON, "pixels": _PIXELS, **extra}}


_SCALE_MIN = {"type": "number", "title": "Scale start", "description": "fixed scale start (default: the usual range, shifted when a value leaves it)"}
_SCALE_MAX = {"type": "number", "title": "Scale end"}
# what a pixel weather box can show in another unit (render/boxunits.py); a box not listed has no such quantity
WX_QUANTITIES: dict[str, tuple[str, ...]] = {
    "wind_compass": ("wind",), "wind_sock": ("wind",), "anemometer": ("wind",), "wind_trace": ("wind",),
    "thermometer": ("temp",), "humidity": ("temp",), "comfort": ("temp",), "barometer": ("press",),
    "rain_gauge": ("rain",), "precip": ("rain",), "lightning": ("dist",), "sky_strip": ("dist",),
    "today": ("temp", "rain"), "forecast_strip": ("temp",),
}
WX_SCHEMAS: dict[str, dict[str, Any]] = {
    "wind_compass": _wx_schema(max={"type": "number", "exclusiveMinimum": 0, "title": "Speed ring end",
                                    "description": "in the source's wind unit (default 40 kt)"}),
    "thermometer": _wx_schema(min=_SCALE_MIN, max=_SCALE_MAX),
    "wind_sock": _wx_schema(),
    "barometer": _wx_schema(min=_SCALE_MIN, max=_SCALE_MAX),
    "humidity": _wx_schema(),
    "rain_gauge": _wx_schema(max={"type": "number", "exclusiveMinimum": 0, "title": "Tube scale",
                                  "description": "today's rain at the top of the tube (default: 5, 10, 25 ... by the amount)"}),
    "uv_meter": _wx_schema(),
    "anemometer": _wx_schema(),
    "wind_rose": _wx_schema(span={"enum": ["10m", "1h", "6h", "24h"], "default": "10m", "title": "Time span",
                                  "description": "10m: the sample counts of the last 10 minutes. 1h, 6h, 24h: from the direction history"}),
    "wind_trace": _wx_schema(),
    "lightning": _wx_schema(),
    "sun_arc": _wx_schema(**{"latitude": SUN_SCHEMA["properties"]["latitude"], "longitude": SUN_SCHEMA["properties"]["longitude"]}),
    "light_gauge": _wx_schema(),
    "sky_strip": _wx_schema(),
    "precip": _wx_schema(),
    "comfort": _wx_schema(),
    "air_quality": _wx_schema(),
    "today": _wx_schema(**{"latitude": SUN_SCHEMA["properties"]["latitude"], "longitude": SUN_SCHEMA["properties"]["longitude"]}),
    "forecast_strip": _wx_schema(**{k: v for k, v in FORECAST_SCHEMA["properties"].items() if k == "step"},
                                 mode={"enum": ["daily", "hourly"], "default": "daily"},
                                 count={"type": "integer", "minimum": 1, "maximum": 14, "description": "columns (default: as many as fit)"}),
}
for _kind, _quantities in WX_QUANTITIES.items():
    WX_SCHEMAS[_kind]["properties"].update(boxunits.unit_options(*_quantities))
SCHEMAS = {"wind": WIND_SCHEMA, "trend": TREND_SCHEMA, "suntimes": SUN_SCHEMA, "forecast": FORECAST_SCHEMA, "history": HISTORY_SCHEMA,
           **WX_SCHEMAS}
TITLES = {"wind": "WIND", "trend": "TREND", "suntimes": "SUN", "forecast": "FORECAST", "history": "HISTORY",
          "wind_compass": "WIND", "thermometer": "TEMPERATURE", "wind_sock": "WINDSOCK", "barometer": "PRESSURE",
          "humidity": "HUMIDITY", "rain_gauge": "RAIN", "uv_meter": "UV", "anemometer": "ANEMOMETER",
          "wind_rose": "WIND ROSE", "wind_trace": "WIND DIRECTION", "lightning": "LIGHTNING", "sun_arc": "SUN",
          "forecast_strip": "FORECAST", "light_gauge": "LIGHT", "sky_strip": "SKY", "precip": "PRECIPITATION", "today": "TODAY",
          "comfort": "COMFORT", "air_quality": "AIR QUALITY"}


def shown_sources(widget: str, options: Mapping[str, Any] | None) -> set[str]:
    """Source ids a weather box reads (the box ``source`` and the ``source`` of each history row)."""
    o = options or {}
    out = {str(o["source"])} if o.get("source") else set()
    rows = o.get("rows")
    if widget == "history" and isinstance(rows, list):
        out |= {str(r["source"]) for r in rows if isinstance(r, Mapping) and r.get("source")}
    return out


# ---- reading and formatting ------------------------------------------------------------------------------------


def num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def get_view(store: Store, sid: str) -> SourceView | None:
    return store.view(sid) if sid and sid in store.source_ids() else None


def is_live(view: SourceView | None, stale: float) -> bool:
    """A source whose data may be shown as current: fresh, and updated within ``stale`` seconds."""
    return view is not None and view.status.state is SourceState.FRESH and view.age is not None and view.age <= stale


def fmt_age(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 120:
        return f"{s} s"
    if s < 7200:
        return f"{s // 60} min"
    if s < 172800:
        return f"{s // 3600} h"
    return f"{s // 86400} d"


def fmt_num(v: float, digits: int | None = None) -> str:
    """``digits`` decimals, else as many as the value needs up to two; never ``-0``."""
    s = f"{v:.{digits}f}" if digits is not None else f"{v:.2f}".rstrip("0").rstrip(".")
    return s[1:] if s.startswith("-") and not s.strip("-0.") else s


def age_line(view: SourceView | None, live: bool) -> tuple[str, int]:
    """The data-age text and its colour: ``obs 14:52, 6 s``; past the limit ``STALE obs 14:52, 25 min`` (dim)."""
    if view is None:
        return "no source", W.C_GREY
    if view.status.last_ok is None:
        return "no data yet", W.C_GREY
    at = W.format_hhmm(view.status.last_ok, view.tz)
    return f"{'' if live else 'STALE '}obs {at}, {fmt_age(view.age or 0)}", W.C_DIM


def limit_colour(v: float, th: Any, default: int = W.C_WHITE) -> int:
    """Amber from ``warn``, red from ``crit`` (``direction: below`` reverses it); neutral when no limit is crossed."""
    if not isinstance(th, Mapping):
        return default
    below = th.get("direction") == "below"
    crit, warn = num(th.get("crit")), num(th.get("warn"))
    if crit is not None and (v <= crit if below else v >= crit):
        return W.C_RED
    if warn is not None and (v <= warn if below else v >= warn):
        return W.C_AMBER
    return default


def local_dt(epoch: float, tz: str) -> datetime:
    try:
        return datetime.fromtimestamp(epoch, ZoneInfo(tz))
    except Exception:  # noqa: BLE001 - an unknown zone name: UTC
        return datetime.fromtimestamp(epoch, timezone.utc)


def compass_name(deg: float) -> str:
    return COMPASS16[int((deg % 360) / 22.5 + 0.5) % 16]


def beaufort(ms: float) -> int:
    return next((i for i, edge in enumerate(_BFT_MS) if ms < edge), 12)


Part = tuple[str, int, bool]


def _line(canvas: Canvas, y: int, parts: Sequence[Part], x: int = 0) -> None:
    """Write ``(text, colour, bold)`` parts one after the other on row ``y``."""
    for text, fg, bold in parts:
        if x >= canvas.w:
            break
        x += canvas.text(x, y, text, fg, bold=bold, max_w=canvas.w - x)


# ---- wind ------------------------------------------------------------------------------------------------------


def draw_wind(canvas: Canvas, store: Store, o: Mapping[str, Any], now: float) -> None:
    draw_wind_view(canvas, get_view(store, str(o.get("source") or "")), o)


def draw_wind_view(canvas: Canvas, view: SourceView | None, o: Mapping[str, Any]) -> None:
    """The text wind compass of one source's ``view`` (also the text version of the pixel ``wind_compass``)."""
    live = is_live(view, float(o.get("stale") or STALE_OBS))
    f = view.facts if view is not None else {}
    unit = sanitize(str(o.get("unit") or f.get("wind_unit") or ""))[:16]

    def fact(key: str, default: str) -> float | None:
        if not live:
            return None
        return num(f.get(str(o[key]))) if o.get(key) else num(wx.get(f, default))   # the contract name, else older ones

    speed, gust, lull, bearing = fact("speed", "wind"), fact("gust", "wind_gust"), fact("lull", "wind_lull"), fact("dir", "wind_dir")
    units = boxunits.chosen(o, ("wind",))
    conv = wxunits.source_conversion("wind", unit, units) if units is not None else None
    if conv is not None:
        speed, gust, lull, unit = conv.v(speed), conv.v(gust), conv.v(lull), conv.label
        o = {**o, "thresholds": converted_limits(o.get("thresholds"), conv)}
    k = TO_MS.get(unit.lower())
    ms = speed * k if speed is not None and k else None
    calm = ms is not None and ms < CALM_MS
    stat = sanitize(str(o.get("average") or "avg"))[:12]
    period = num(f.get("wind_period")) if live and not o.get("average") else None   # the contract's averaging period
    if period:
        stat = f"avg {period / 60:g} min" if period >= 60 else f"avg {period:g} s"
    colour = W.C_WHITE
    if speed is not None:
        if o.get("thresholds"):
            colour = limit_colour(speed, o["thresholds"])
        elif ms is not None:   # the fixed standard bands: gale (Beaufort 8) and above
            colour = W.C_RED if beaufort(ms) >= 10 else W.C_AMBER if beaufort(ms) >= 8 else W.C_WHITE
    spread = f.get(str(o.get("spread") or "wind_dir_hist")) if live else None
    sectors = ({i for i, n in enumerate(spread) if num(n)}
               if isinstance(spread, list) and len(spread) == 8 and not calm else set())
    from_dir = None if calm or bearing is None else bearing % 360
    word = "CALM" if calm else (f"{compass_name(from_dir)} {from_dir:03.0f}°" if from_dir is not None else NO_VALUE)
    age, age_fg = age_line(view, live)
    dim = W.C_WHITE if live else W.C_DIM

    def sv(v: float | None) -> str:
        return NO_VALUE if v is None else f"{fmt_num(v, 1)} {unit}".rstrip()

    w, h = canvas.w, canvas.h
    rows: list[list[Part]] = [[(f"{stat} ", W.C_DIM, False), (sv(speed), colour if live else W.C_DIM, True)],
                              [("gust ", W.C_DIM, False), (sv(gust), dim, False),
                               ("  lull ", W.C_DIM, False), (sv(lull), dim, False)],
                              [("from ", W.C_DIM, False), (word, dim, True)]]
    if ms is not None and not calm:
        b = beaufort(ms)
        rows.append([("Bft ", W.C_DIM, False), (f"{b} {BEAUFORT[b]}", colour if b >= 8 else dim, False)])
    if sectors:
        rows.append([("10 min ", W.C_DIM, False), ("/".join(COMPASS16[i * 2] for i in sorted(sectors)), W.C_CYAN, False)])
    ry = (h - 1) // 2
    rx = min(ry * 2, (w - 1) // 2)
    if w - (2 * rx + 3) < 22 and (w - 25) // 2 >= 6:      # leave the numbers and the age line room at the right
        rx = (w - 25) // 2
        ry = min(ry, max(3, (rx + 1) // 2))
    if not (ry >= 3 and rx >= 6):                       # no room for the ring: the numbers as lines
        if h == 1:
            _line(canvas, 0, [(word + "  ", dim, True), (f"{stat} {sv(speed)}", colour if live else W.C_DIM, True),
                              (f"  gust {sv(gust)}", dim, False)])
            return
        for i, r in enumerate(rows[: h - 1]):
            _line(canvas, i, r)
        canvas.text(0, min(h - 1, len(rows)), age, age_fg, max_w=w)
        return
    cx, cy = rx, ry
    bull = canvas.glyphs.bullet
    for i in range(16):
        a = math.radians(i * 22.5)
        x, y = cx + round(rx * math.sin(a)), cy - round(ry * math.cos(a))
        cardinal = i % 4 == 0
        label = COMPASS16[i] if cardinal or (i % 2 == 0 and rx >= 10) else bull
        fg = W.C_CYAN if i % 2 == 0 and i // 2 in sectors else (W.C_WHITE if cardinal else W.C_DIM)
        bold = cardinal
        if from_dir is not None and i == round(from_dir / 22.5) % 16:
            label, fg, bold = "@", W.C_WHITE, True
        canvas.text(x - (len(label) - 1) // 2, y, label, fg, bold=bold)
    centre = [(fmt_num(speed, 1) if speed is not None else NO_VALUE, colour if live else W.C_DIM, True),
              (unit if live and not calm else "", W.C_DIM, False),
              ("CALM" if calm else compass_name(from_dir) if from_dir is not None else "", dim, False)]
    for i, (text, fg, bold) in enumerate(centre):
        if text:
            canvas.text(cx - len(text) // 2, cy - 1 + i, text[: 2 * rx - 6], fg, bold=bold)
    tx = 2 * rx + 3
    if w - tx >= 22:
        rows[1:2] = [[("gust ", W.C_DIM, False), (sv(gust), dim, False)], [("lull ", W.C_DIM, False), (sv(lull), dim, False)]]
        for i, r in enumerate(rows[: h - 1]):
            _line(canvas, i, r, tx)
        canvas.text(tx, h - 1, age, age_fg, max_w=w - tx)


# ---- history graph ---------------------------------------------------------------------------------------------


def nice_range(lo: float, hi: float) -> tuple[float, float]:
    """A round range holding [lo, hi] (steps of 1, 2, 5 or 10 times a power of ten): the scale when none is given."""
    span = hi - lo
    if span <= 0:
        return lo - 1, hi + 1
    mag = 10 ** math.floor(math.log10(span / 4))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag * 4 >= span)
    return math.floor(lo / step) * step, math.ceil(hi / step) * step


def row_points(view: SourceView, row: Mapping[str, Any], hours: float, now_t: float) -> list[tuple[float, float]]:
    """The points of one graph row inside the last ``hours`` hours before ``now_t``: the named series, else the list
    fact (its last point is the time of the source's last update)."""
    pts: list[tuple[float, float]] = []
    name = row.get("series")
    if name and str(name) in view.series:
        pts = list(view.series[str(name)].points)
    elif row.get("fact") and isinstance(view.facts.get(str(row["fact"])), list):
        raw = [num(v) for v in view.facts[str(row["fact"])]]
        window = num(view.facts.get("history_hours")) or hours
        step = num(row.get("step")) or window * 3600.0 / max(2, min(60, window * 6))
        end = view.status.last_ok if view.status.last_ok is not None else now_t
        pts = [(end - (len(raw) - 1 - i) * step, v) for i, v in enumerate(raw) if v is not None]
    return [(t, v) for t, v in pts if now_t - hours * 3600 <= t <= now_t + 60]


def converted_limits(th: Any, conv: wxunits.Conversion) -> Any:
    """``thresholds`` (entered in the source's unit) in the unit shown."""
    if not isinstance(th, Mapping):
        return th
    return {k: conv.v(v) if k in ("warn", "crit") else v for k, v in th.items()}


def row_data(view: SourceView | None, row: Mapping[str, Any], hours: float, now_t: float,
             units: wxunits.Units | None) -> tuple[list[tuple[float, float]], float | None, str, Mapping[str, Any]]:
    """(points, current value, unit, row) of one graph row, in the box's display units when it names some: the row's
    ``min``/``max``/``thresholds`` come back converted with the values. The unit is the row's, else (only to convert)
    the one of the weather contract field the row reads. What is measured comes from that field or the ``unit_fact``
    (``quantity``: given by the trend box), else from the unit text."""
    if view is None:
        return [], None, "", row
    pts = row_points(view, row, hours, now_t)
    unit = sanitize(str(row.get("unit") or (view.facts.get(str(row["unit_fact"])) if row.get("unit_fact") else "") or ""))[:16]
    cur = num(view.facts.get(str(row["value"]))) if row.get("value") else (pts[-1][1] if pts else None)
    if units is None:
        return pts, cur, unit, row
    source, unit_fact = unit, str(row.get("unit_fact") or "")
    if not unit_fact:
        for key in ("value", "fact", "series"):
            field = wx.FIELDS.get(str(row.get(key) or "").removesuffix("_long").removesuffix("_history"))
            if field and field[0]:
                unit_fact = field[0]
                source = source or str(view.facts.get(unit_fact) or "")
                break
    quantity = row.get("quantity") or boxunits.OF_UNIT_FACT.get(unit_fact) or wxunits.quantity_of(source)
    conv = wxunits.source_conversion(quantity, source, units) if quantity else None
    if conv is None:
        return pts, cur, unit, row
    out = {k: conv.v(v) if k in ("min", "max") else v for k, v in row.items()}
    if row.get("thresholds"):
        out["thresholds"] = converted_limits(row["thresholds"], conv)
    label = conv.label + ("/h" if source.endswith("/h") and source not in ("km/h", "mi/h") else "")
    return [(t, conv.point(v)) for t, v in pts], conv.v(cur), label, out


def extremes(pts: Sequence[tuple[float, float]]) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """((time, value) of the max, of the min); the newest wins a tie."""
    if not pts:
        return None
    return max(pts, key=lambda p: (p[1], p[0])), min(pts, key=lambda p: (p[1], -p[0]))


def row_scale(ext: tuple[tuple[float, float], tuple[float, float]] | None, row: Mapping[str, Any],
              snap: float | None = None) -> tuple[float, float]:
    """The vertical scale of a graph row: the row's ``min``/``max`` where given, else a round range around the data
    (multiples of ``snap`` when set); 0..1 without data."""
    lo_r, hi_r = num(row.get("min")), num(row.get("max"))
    if ext is None:
        return (lo_r if lo_r is not None else 0.0), (hi_r if hi_r is not None else 1.0)
    a, b = lo_r if lo_r is not None else ext[1][1], hi_r if hi_r is not None else ext[0][1]
    if lo_r is None or hi_r is None:
        n_lo, n_hi = ((math.floor(a / snap) * snap, math.ceil(b / snap) * snap) if snap else nice_range(a, b))
        a, b = (lo_r if lo_r is not None else n_lo), (hi_r if hi_r is not None else n_hi)
    return a, b


def draw_graph(canvas: Canvas, x: int, y: int, w: int, h: int, pts: Sequence[tuple[float, float]], lo: float, hi: float,
               hours: float, now_t: float, fg: int, style: str = "area", over: Mapping[str, Any] | None = None) -> None:
    """Block-element graph in ``w`` x ``h`` cells: time runs left to right over ``hours`` hours ending at ``now_t``,
    the vertical scale is fixed to ``lo``..``hi``. A gap (no point within 3 steps) stays empty."""
    if w < 2 or h < 1 or not pts or hi <= lo:
        return
    pc = PixelCanvas(w, h, canvas.glyphs)
    t0, span = now_t - hours * 3600, hours * 3600
    gaps = sorted(b[0] - a[0] for a, b in zip(pts, pts[1:]))
    limit = 3 * (gaps[len(gaps) // 2] if gaps else span)
    last_y: int | None = None
    j = 0
    for px in range(pc.pw):
        t = t0 + span * px / max(1, pc.pw - 1)
        while j + 1 < len(pts) and pts[j + 1][0] <= t:
            j += 1
        tp, v = pts[j]
        if t < tp - 1e-6 and j == 0 and tp - t > limit or t - tp > limit:   # before the first point or in a gap
            last_y = None
            continue
        py = pc.ph - 1 - min(pc.ph - 1, max(0, round((v - lo) / (hi - lo) * (pc.ph - 1))))
        col = limit_colour(v, over, fg) if over else fg
        if style == "line":
            if last_y is not None and abs(last_y - py) > 1:
                pc.line(px - 1, last_y, px, py, col)
            pc.set(px, py, col)
        else:
            for yy in range(py, pc.ph):
                pc.set(px, yy, col)
        last_y = py
    pc.flush(canvas.sub(x, y, w, h))


def _time_axis(canvas: Canvas, y: int, w: int, hours: float, now_t: float, tz: str) -> None:
    """Hour labels (local time, every 3 h up to a day, 6 h or 12 h beyond) under the graph, ``now`` at the right."""
    if w < 12:
        return
    every = 3 if hours <= 24 else 6 if hours <= 72 else 12
    t0, span = now_t - hours * 3600, hours * 3600
    canvas.text(w - 3, y, "now", W.C_DIM)
    end = -1
    for t in range(int((math.floor(t0 / 3600) + 1) * 3600), int(now_t) + 1, 3600):
        d = local_dt(t, tz)
        if d.hour % every:
            continue
        x = max(0, min(w - 5, round((t - t0) / span * (w - 1)) - 2))
        if x <= end or x + 5 > w - 4:
            continue
        canvas.text(x, y, d.strftime("%H:%M"), W.C_DIM, max_w=5)
        end = x + 5


def default_hours(views: Sequence[SourceView | None], rows: Sequence[Mapping[str, Any]], o: Mapping[str, Any]) -> float:
    """``hours`` of the options; without it, the ``history_hours`` fact of the source when every row reads a list
    fact (the window the ``weatherflow`` history covers), else 24."""
    h = num(o.get("hours"))
    if h is None and rows and all(r.get("fact") and not r.get("series") for r in rows):
        h = next((num(v.facts.get("history_hours")) for v in views if v is not None and num(v.facts.get("history_hours"))), None)
    return max(1.0, min(float(HOURS_MAX), h or 24.0))


def draw_history_rows(canvas: Canvas, store: Store, rows: Sequence[Mapping[str, Any]], o: Mapping[str, Any], now: float,
                      extra: Sequence[Sequence[Part]] = (), snap: float | None = None) -> None:
    """Rows stacked on one time axis. Each row block: a header (label, min/max with times, current value and unit) and
    the graph below it; one-line blocks hold label, graph and value. ``extra`` lines go above the first header."""
    w, h = canvas.w, canvas.h
    top = str(o.get("source") or "")
    stale = float(o.get("stale") or STALE_OBS)
    if not rows:
        canvas.text(0, 0, "history: set rows", W.C_AMBER, max_w=w)
        return
    rows = list(rows)[: max(1, min(MAX_ROWS, h))]
    y0 = 0
    for line in extra:
        if h - y0 > 2 * len(rows):
            _line(canvas, y0, line)
            y0 += 1
    axis = 1 if h - y0 >= 2 * len(rows) + 1 and w >= 20 else 0
    block = max(1, (h - y0 - axis) // len(rows))
    views = [get_view(store, str(r.get("source") or top)) for r in rows]
    hours = default_hours(views, rows, o)
    now_t = now                                            # the right edge of the time axis is now; old data moves left
    tz = next((v.tz for v in views if v is not None), "UTC")
    units = boxunits.chosen(o)
    for i, (r, view) in enumerate(zip(rows, views)):
        live = is_live(view, stale)
        y = y0 + i * block
        pts, cur, unit, r = row_data(view, r, hours, now_t, units)
        digits = r.get("digits") if isinstance(r.get("digits"), int) else None
        shown = cur if live else None
        label = sanitize(str(r.get("label") or r.get("series") or r.get("fact") or ""))[:40]
        now_txt = NO_VALUE if shown is None else f"{fmt_num(shown, digits)} {unit}".rstrip()
        now_fg = limit_colour(shown, r.get("thresholds")) if shown is not None else (W.C_DIM if view is not None else W.C_GREY)
        ext = extremes(pts)
        a, b = row_scale(ext, r, snap)
        gfg = W.V_SPARK if live else W.C_DIM
        if block == 1:
            lw = min(12, max(4, w // 5)) + 1 if w >= 30 else 0
            canvas.text(0, y, label, W.C_DIM, max_w=max(0, lw - 1))
            draw_graph(canvas, lw, y, w - lw - len(now_txt) - 1, 1, pts, a, b, hours, now_t, gfg, "line")
            canvas.text(w - len(now_txt), y, now_txt, now_fg, bold=live and shown is not None, max_w=len(now_txt))
            continue
        canvas.text(0, y, label, W.C_DIM, max_w=max(0, w - len(now_txt) - 1))
        if ext is not None:
            mm = (f"max {fmt_num(ext[0][1], digits)} @{W.format_hhmm(ext[0][0], tz)}  "
                  f"min {fmt_num(ext[1][1], digits)} @{W.format_hhmm(ext[1][0], tz)}")
            if len(label) + 2 + len(mm) + len(now_txt) + 1 <= w:
                canvas.text(len(label) + 2, y, mm, W.C_DIM)
        canvas.text(w - len(now_txt), y, now_txt, now_fg, bold=live and shown is not None, max_w=len(now_txt))
        if ext is None:
            canvas.text(0, y + 1, "no data yet" if view is not None else "no source", W.C_GREY, max_w=w)
            continue
        draw_graph(canvas, 0, y + 1, w, block - 1, pts, a, b, hours, now_t, gfg, str(r.get("style") or "area"),
                   r.get("thresholds") if live else None)
    if axis:
        yy = y0 + block * len(rows)
        text, fg = age_line(views[0], is_live(views[0], stale))
        if w >= 56:
            canvas.text(w - len(text), yy, text, fg)
            _time_axis(canvas.sub(0, yy, w - len(text) - 1, 1), 0, w - len(text) - 1, hours, now_t, tz)
        else:
            _time_axis(canvas, yy, w, hours, now_t, tz)


def draw_history(canvas: Canvas, store: Store, o: Mapping[str, Any], now: float) -> None:
    draw_history_rows(canvas, store, [r for r in o.get("rows") or [] if isinstance(r, Mapping)], o, now)


# ---- trend -----------------------------------------------------------------------------------------------------


def tendency(delta: float, unit: str) -> str:
    """The word for a 3 hour pressure change: under 1 hPa steady, over 3.5 hPa rapidly (WMO-style bands)."""
    d = delta * {"inhg": HPA_PER_INHG, "mmhg": wxunits.TO_HPA["mmhg"]}.get(unit.lower(), 1.0)
    if abs(d) < 1.0:
        return "steady"
    return ("rising" if d > 0 else "falling") + (" rapidly" if abs(d) > 3.5 else "")


def draw_trend(canvas: Canvas, store: Store, o: Mapping[str, Any], now: float) -> None:
    pressure = o.get("kind") != "rain"
    view = get_view(store, str(o.get("source") or ""))
    live = is_live(view, float(o.get("stale") or STALE_OBS))
    f = view.facts if view is not None else {}
    unit_fact = str(o.get("unit_fact") or ("pressure_unit" if pressure else "rain_unit"))
    unit = sanitize(str(o.get("unit") or f.get(unit_fact) or ""))[:16]
    units = boxunits.chosen(o, ("press", "rain"))
    quantity = "press" if pressure else "rain"
    conv = wxunits.source_conversion(quantity, unit, units) if units is not None else None
    if conv is not None:
        unit = conv.label
    fine = unit.lower() in ("inhg", "in")                  # inches need two decimals
    row: dict[str, Any] = {"label": str(o.get("label") or ("Pressure" if pressure else "Rain today")),
                           "value": str(o.get("value") or ("pressure" if pressure else "rain_today")),
                           "fact": str(o.get("fact") or ("pressure_history" if pressure else "rain_history")),
                           "unit_fact": unit_fact, "quantity": quantity,
                           "style": "line" if pressure else "area"}
    row.update({k: o[k] for k in ("series", "unit", "min", "max", "digits") if o.get(k) is not None})
    row.setdefault("digits", 2 if fine else 1)
    if not pressure and row.get("min") is None:
        row["min"] = 0.0
    extra: list[list[Part]] = []
    if pressure and view is not None:
        d = num(f.get(str(o.get("delta") or "pressure_trend"))) if live else None
        if conv is not None:
            d = conv.diff(d)
        extra.append([("Δ3h ", W.C_DIM, False)] + ([(f"{'+' if d > 0 else ''}{fmt_num(d, 2 if fine else 1)} {unit}/3h", W.C_WHITE, False),
                                                    (f"  {tendency(d, unit)}", W.C_WHITE, True)]
                                                   if d is not None else [(NO_VALUE, W.C_DIM, False)]))
    draw_history_rows(canvas, store, [row], {"source": o.get("source"), "hours": o.get("hours"), "stale": o.get("stale"),
                                             **{k: o[k] for k in boxunits.UNIT_KEYS if o.get(k)}}, now,
                      extra, snap=5.0 if pressure and unit.lower() == "hpa" else None)


# ---- sun times -------------------------------------------------------------------------------------------------


def sun_times(lat: float, lon: float, day: date, tz: str) -> tuple[float | None, float | None]:
    """(sunrise, sunset) as epoch seconds on the civil ``day`` in ``tz`` at a place; ``None`` for a polar day or
    night (``core.astro``)."""
    return sun_crossings(lat, lon, day, tz)


def parse_time(v: Any, day: date, tz: str) -> float | None:
    """A fact as an instant: epoch seconds, an ISO time (zone-less = the display zone) or ``HH:MM`` of ``day``."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    try:
        zone: Any = ZoneInfo(tz)
    except Exception:  # noqa: BLE001
        zone = timezone.utc
    try:
        if len(s) <= 5 and ":" in s:
            hh, mm = s.split(":")
            return datetime(day.year, day.month, day.day, int(hh), int(mm), tzinfo=zone).timestamp()
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=zone)).timestamp()
    except ValueError:
        return None


def draw_suntimes(canvas: Canvas, store: Store, o: Mapping[str, Any], now: float) -> None:
    draw_suntimes_view(canvas, get_view(store, str(o.get("source") or "")), o, now)


def draw_suntimes_view(canvas: Canvas, view: SourceView | None, o: Mapping[str, Any], now: float) -> None:
    w, h = canvas.w, canvas.h
    tz = view.tz if view is not None else "UTC"
    live = is_live(view, float(o.get("stale") or STALE_OBS * 6)) if view is not None else True
    today = local_dt(now, tz).date()
    rise = sset = None
    computed = False
    if view is not None and live:
        rise = parse_time(view.facts.get(str(o.get("sunrise") or "sunrise")), today, tz)
        sset = parse_time(view.facts.get(str(o.get("sunset") or "sunset")), today, tz)
    if (rise is None or sset is None) and num(o.get("latitude")) is not None and num(o.get("longitude")) is not None:
        rise, sset = sun_times(float(o["latitude"]), float(o["longitude"]), today, tz)
        computed = True
        if rise is None:
            canvas.text(0, 0, "no sunrise or sunset today", W.C_GREY, max_w=w)
            return
    if rise is None or sset is None:
        canvas.text(0, 0, "no sun times" if live else NO_VALUE, W.C_GREY if live else W.C_DIM, max_w=w)
        if not live and h >= 2:
            canvas.text(0, 1, age_line(view, live)[0], W.C_DIM, max_w=w)
        return
    r_txt, s_txt = W.format_hhmm(rise, tz), W.format_hhmm(sset, tz)
    day_s = max(0.0, sset - rise)
    up = rise <= now < sset
    state = "day" if up else "before sunrise" if now < rise else "after sunset"
    lines: list[list[Part]] = [
        [("rise ", W.C_DIM, False), (r_txt, W.C_WHITE, True), ("   set ", W.C_DIM, False), (s_txt, W.C_WHITE, True)],
        [("daylight ", W.C_DIM, False), (f"{int(day_s // 3600)} h {int(day_s % 3600 // 60):02d} min", W.C_WHITE, False),
         (f"  {state}", W.C_DIM, False)]]
    for i, ln in enumerate(lines[:h]):
        _line(canvas, i, ln)
    if h >= 3 and w >= 24:                                     # the day as a bar, the sun a marker at its time
        bw = w - 12
        canvas.text(0, 2, r_txt, W.C_DIM)
        canvas.text(6, 2, "-" * bw, W.C_DIM, max_w=bw)
        if up:
            canvas.text(6 + min(bw - 1, int((now - rise) / max(1.0, day_s) * (bw - 1))), 2, "@", W.C_WHITE, bold=True)
        canvas.text(w - len(s_txt), 2, s_txt, W.C_DIM)
    if h >= 4:
        canvas.text(0, h - 1, "computed from the position" if computed else age_line(view, live)[0], W.C_DIM, max_w=w)


# ---- forecast strip --------------------------------------------------------------------------------------------

COL_W = 9


def _zoned(text: str, tz: str) -> str:
    """A forecast time as local ISO text: a time with a zone (``...T14:00:00+00:00``, Home Assistant) is moved to the
    displays' zone; a local time without one (Open-Meteo) or a plain date is kept as it is."""
    if len(text) <= 10:
        return text
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if dt.tzinfo is None:
        return text
    try:
        return dt.astimezone(ZoneInfo(tz)).isoformat()
    except Exception:  # noqa: BLE001 - an unknown zone name: UTC
        return dt.astimezone(timezone.utc).isoformat()


def draw_forecast(canvas: Canvas, store: Store, o: Mapping[str, Any], now: float) -> None:
    view = boxunits.view(get_view(store, str(o.get("source") or "")), boxunits.chosen(o, ("temp", "wind", "rain")))
    draw_forecast_view(canvas, view, o, now)


def draw_forecast_view(canvas: Canvas, view: SourceView | None, o: Mapping[str, Any], now: float) -> None:
    from ttywall.plugins.weather import WEEKDAYS, describe

    if o.get("mode") == "chart":
        draw_forecast_chart(canvas, view, o)
        return
    w, h = canvas.w, canvas.h
    live = is_live(view, float(o.get("stale") or STALE_FORECAST))
    hourly = o.get("mode") == "hourly"
    raw = view.facts.get("hourly" if hourly else "daily") if view is not None else None
    items = [x for x in raw if isinstance(x, Mapping)] if isinstance(raw, list) else []
    if hourly:
        items = items[:: max(1, int(num(o.get("step")) or 3))]
    if view is None or not items:
        canvas.text(0, 0, "no forecast" if view is not None else "no source", W.C_GREY, max_w=w)
        return
    n = min(len(items), int(num(o.get("count")) or 14), max(1, w // COL_W))
    cw = max(COL_W, w // n)
    tu, ru = sanitize(str(view.facts.get("temp_unit") or "")), sanitize(str(view.facts.get("rain_unit") or ""))
    body = W.C_WHITE if live else W.C_DIM
    foot = 1 if h >= 6 else 0
    digits = 2 if ru.lower() in ("in", "inch") else 1
    ranges: list[tuple[float, float] | None] = []
    for i, it in enumerate(items[:n]):
        when = _zoned(str(it.get("time" if hourly else "date") or ""), view.tz)
        if hourly:
            label = sanitize(when)[11:16] or "--:--"
        else:
            try:
                d = date.fromisoformat(when[:10])
                label = f"{WEEKDAYS[d.weekday()]} {d.day:02d}"
            except ValueError:
                label = NO_VALUE
        hi, lo, tp = num(it.get("high")), num(it.get("low")), num(it.get("temp"))
        pop, rain = num(it.get("pop")), num(it.get("rain"))
        code = it.get("code")
        cond = (wx.CONDITION_LABELS[code] if isinstance(code, str) and code in wx.CONDITION_LABELS   # contract code
                else describe(code if isinstance(code, int) and not isinstance(code, bool) else None)[0])
        ranges.append((lo, hi) if hi is not None and lo is not None else None)
        temps: list[Part] = []
        if hi is not None and lo is not None:
            temps = [(fmt_num(hi, 0), temp_colour(hi, tu), False), ("/", body, False),
                     (fmt_num(lo, 0), temp_colour(lo, tu), False), (tu, body, False)]
        elif tp is not None:
            temps = [(fmt_num(tp, 0), temp_colour(tp, tu), False), (tu, body, False)]
        cells: list[Part] = [(label, body, True), (cond if live else NO_VALUE, body, False),
                             ("" if live else NO_VALUE, body, False),
                             (f"{fmt_num(pop, 0)}% rain" if live and pop is not None else "", W.C_DIM, False),
                             (f"{fmt_num(rain, digits)} {ru}".rstrip() if live and rain is not None else "", W.C_DIM, False)]
        for j, (text, fg, bold) in enumerate(cells):
            if j < h - foot and text:
                canvas.text_ellipsis(i * cw, j, text, cw - 1, fg, bold=bold)
        if live and temps and h - foot > 2:
            whole = "".join(t for t, _, _ in temps)
            if len(whole) <= cw - 1:
                _line(canvas, 2, temps, i * cw)
            else:
                canvas.text_ellipsis(i * cw, 2, whole, cw - 1, body)
    scale = None
    if live and not hourly and h - foot > 5:
        scale = draw_range_bars(canvas.sub(0, 5, w, h - foot - 5), cw, ranges, tu)
    if foot:
        age = age_line(view, live)[0]
        what = f"{'hourly' if hourly else 'daily high/low'}{', ' + tu if tu else ''}"
        if scale is not None:
            span = f"  bars {fmt_num(scale[0], 0)}..{fmt_num(scale[1], 0)}"
            if len(what) + len(span) + 2 + len(age) <= w:
                what += span
        canvas.text(0, h - 1, f"{what}  {age}", W.C_DIM, max_w=w)


# ---- forecast chart --------------------------------------------------------------------------------------------

# (row field, label, unit fact, colour; None = the temperature ramp)
CHART_ROWS = (("temp", "Temperature", "temp_unit", None), ("feels", "Feels like", "temp_unit", None),
              ("pop", "Rain chance", "", W.C_CYAN), ("rain", "Rain", "rain_unit", W.C_CYAN),
              ("wind", "Wind", "wind_unit", W.V_SPARK))
CHART_SHORT = {"temp": "Temp", "feels": "Feels", "pop": "Rain %", "rain": "Rain", "wind": "Wind"}   # beside one-row graphs


def _bars(canvas: Canvas, values: Sequence[float | None], lo: float, hi: float, colour: Any) -> None:
    """One bar per forecast hour across the whole canvas, from ``lo`` (bottom) to ``hi``; an unknown hour is empty."""
    pc = PixelCanvas(canvas.w, canvas.h, canvas.glyphs)
    n = len(values)
    for px in range(pc.pw):
        v = values[min(n - 1, px * n // pc.pw)]
        if v is None or v <= lo and lo == 0:
            continue
        top = pc.ph - 1 - min(pc.ph - 1, max(0, round((v - lo) / (hi - lo) * (pc.ph - 1))))
        for y in range(top, pc.ph):
            pc.set(px, y, colour(v))
    pc.flush(canvas)


def draw_forecast_chart(canvas: Canvas, view: SourceView | None, o: Mapping[str, Any]) -> None:
    """Graphs of the hourly forecast, one row per quantity the source gives (a quantity it lacks has no row)."""
    w, h = canvas.w, canvas.h
    raw = view.facts.get("hourly") if view is not None else None
    items = [x for x in raw if isinstance(x, Mapping)] if isinstance(raw, list) else []
    items = items[: int(num(o.get("count")) or 48)]
    if view is None or not items:
        canvas.text(0, 0, "no forecast" if view is not None else "no source", W.C_GREY, max_w=w)
        return
    age, age_fg = age_line(view, is_live(view, float(o.get("stale") or STALE_FORECAST)))
    if not is_live(view, float(o.get("stale") or STALE_FORECAST)):
        canvas.text(0, 0, NO_VALUE, W.C_DIM)
        canvas.text(0, min(1, h - 1), age, age_fg, max_w=w)
        return
    rows = []
    for key, label, unit_fact, colour in CHART_ROWS:
        vals = [num(x.get(key)) for x in items]
        if any(v is not None for v in vals):
            unit = "%" if key == "pop" else sanitize(str(view.facts.get(unit_fact) or ""))[:8]
            rows.append((key, label, unit, colour, vals))
    if not rows:
        canvas.text(0, 0, "no forecast", W.C_GREY, max_w=w)
        return
    axis = 1 if h >= 3 else 0
    rows = rows[: max(1, h - axis)]
    block, spare = divmod(h - axis, len(rows))
    block = max(1, block)
    if block == 1:
        spare = 0
    y = 0
    for i, (key, label, unit, colour, vals) in enumerate(rows):
        known = [v for v in vals if v is not None]
        digits = 2 if unit.lower() in ("in", "inch") else 1 if key == "rain" else 0
        if key == "rain":
            summary = f"total {fmt_num(sum(known), digits)} {unit}".rstrip()
            lo, hi = 0.0, max(max(known), 0.08 if digits == 2 else 2.0)
        elif key == "pop":
            summary, lo, hi = f"max {fmt_num(max(known), 0)}{unit}", 0.0, 100.0
        elif key == "wind":
            summary = f"max {fmt_num(max(known), 0)} {unit}".rstrip()
            lo, hi = 0.0, nice_range(0.0, max(max(known), 1.0))[1]
        else:
            summary = f"{fmt_num(min(known), 0)}..{fmt_num(max(known), 0)} {unit}".rstrip()
            lo, hi = nice_range(min(known), max(known))

        def paint(v: float, fg: int | None = colour, unit: str = unit) -> int:
            return temp_colour(v, unit) if fg is None else fg

        tall = block + (1 if i < spare else 0)   # the rows left over go to the first graphs
        if tall == 1:
            lw = 13 if w >= 52 else 7
            sw = min(len(summary), max(0, w - lw - 6))
            canvas.text(0, y, label if lw == 13 else CHART_SHORT[key], W.C_DIM, max_w=lw - 1)
            if w - lw - sw - 1 >= 2:
                _bars(canvas.sub(lw, y, w - lw - sw - 1, 1), vals, lo, hi, paint)
            if sw:
                canvas.text_ellipsis(w - sw, y, summary, sw, W.C_WHITE)
            y += tall
            continue
        canvas.text(0, y, label, W.C_DIM, max_w=w)
        if len(label) + len(summary) + 2 <= w:
            canvas.text(w - len(summary), y, summary, W.C_WHITE)
        _bars(canvas.sub(0, y + 1, w, tall - 1), vals, lo, hi, paint)
        y += tall
    if axis:
        yy = y
        end, room = -1, w - len(age) - 2 if w >= 56 else w
        for i, it in enumerate(items):
            text = sanitize(_zoned(str(it.get("time") or ""), view.tz))[11:16]
            x = i * w // len(items)
            if text and x > end and x + 5 <= room:
                canvas.text(x, yy, text, W.C_DIM)
                end = x + 6
        if w >= 56:
            canvas.text(w - len(age), yy, age, age_fg)


# ---- dispatch --------------------------------------------------------------------------------------------------

DRAW = {"wind": draw_wind, "trend": draw_trend, "suntimes": draw_suntimes, "forecast": draw_forecast, "history": draw_history}


def draw_weather(widget: str, canvas: Canvas, store: Store, options: Mapping[str, Any], now: float) -> None:
    DRAW[widget](canvas, store, options, now)
