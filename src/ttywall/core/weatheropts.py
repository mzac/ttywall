"""Options of the weather scene (issue #599): ``graphics: {scene: weather, style, source, forecast, title, ...}``. One place
for the rules, used by the configuration check (``config.build_config``), the viewers (the pump's key) and the text
version (``render/weathertext.py``). Pure Python, no Pillow."""
from __future__ import annotations

import math
from typing import Any, Mapping

from ttywall.core import wxunits

STYLES = ("dashboard", "pro")
HOUR_FORMATS = ("inherit", "24h", "12h")
KEYS = ("scene", "style", "source", "forecast", "fallback", "title", "forecast_label", "tz", "hour_format", "latitude", "longitude",
        "wind_warn", "wind_alarm", "alerts", "hours", "units", *wxunits.OPTION_KEYS)
SPANS = (6, 12, 24, 48)              # hours of history the graphs show (#623); the display's keys step through them
DEFAULT_SPAN = 24
MAX_FALLBACK = 3                     # sources that fill the fields the page's source lacks (#587)


def _num(v: Any, where: str, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"{where}: a number from {lo:g} to {hi:g}")
    return float(v)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    """The scene's options from the page's ``graphics`` mapping, defaults filled in; hashable values only (the result is
    part of the pump's key). ``ValueError`` with the option's path on a bad value."""
    style = str(g.get("style", "dashboard"))
    if style not in STYLES:
        raise ValueError(f"{where}.style: one of {', '.join(STYLES)} (the weather scene)")
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a weather source (weatherflow, weather, homeassistant, ...)")
    fc = g.get("forecast")
    if fc is not None and (not isinstance(fc, str) or not fc.strip()):
        raise ValueError(f"{where}.forecast: the id of a source that has a forecast (optional)")
    fb = g.get("fallback", ())
    if isinstance(fb, str):
        fb = (fb,)
    if (not isinstance(fb, (list, tuple)) or len(fb) > MAX_FALLBACK
            or any(not isinstance(x, str) or not x.strip() or len(x) > 64 for x in fb)):
        raise ValueError(f"{where}.fallback: up to {MAX_FALLBACK} source ids that fill the fields the source lacks (optional)")
    fallback = tuple(dict.fromkeys(x.strip() for x in fb if x.strip() != src.strip()))
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: the place name to show, at most 40 characters (never taken from the source)")
    label = g.get("forecast_label", "")
    if not isinstance(label, str) or len(label) > 24:
        raise ValueError(f"{where}.forecast_label: at most 24 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    lat = _num(g["latitude"], f"{where}.latitude", -90, 90) if g.get("latitude") is not None else None
    lon = _num(g["longitude"], f"{where}.longitude", -180, 180) if g.get("longitude") is not None else None
    if (lat is None) != (lon is None):
        raise ValueError(f"{where}: latitude and longitude go together (they only place the sunrise and sunset)")
    warn = _num(g["wind_warn"], f"{where}.wind_warn", 1, 500) if g.get("wind_warn") is not None else None
    alarm = _num(g["wind_alarm"], f"{where}.wind_alarm", 1, 500) if g.get("wind_alarm") is not None else None
    if warn is not None and alarm is not None and alarm <= warn:
        raise ValueError(f"{where}.wind_alarm: greater than wind_warn")
    hours = g.get("hours", DEFAULT_SPAN)
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours not in SPANS:
        raise ValueError(f"{where}.hours: one of {', '.join(str(h) for h in SPANS)} (the time span of the graphs)")
    units = wxunits.normalise(g, where)
    return {"units": units, "style": style, "source": src.strip(), "forecast": (fc or "").strip(), "fallback": fallback, "title": title.strip(),
            "forecast_label": label.strip(), "tz": tz, "hour_format": hf, "latitude": lat, "longitude": lon,
            "wind_warn": warn, "wind_alarm": alarm, "alerts": bool(g.get("alerts", True)), "hours": int(hours)}
