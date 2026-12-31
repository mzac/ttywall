"""Options of the tide and surf page (#786): ``graphics: {scene: tides, source, marine, weather, title, subtitle,
hours, tz, hour_format, units, height_unit, temperature_unit, wind_unit, beach_facing, alerts}``. ``source`` is a
``tides`` source; ``marine`` and ``weather`` name optional companions. Pure Python, no Pillow."""
from __future__ import annotations

import math
from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
HOURS = (24, 36, 48)
COMPANIONS = ("marine", "weather")
UNITS = ("inherit", "metric", "imperial")
HEIGHT_UNITS = ("m", "ft")
TEMP_UNITS = ("c", "f")
WIND_UNITS = ("kn", "kmh", "mph", "ms")


def _choice(g: Mapping[str, Any], key: str, allowed: tuple[str, ...], where: str) -> str:
    v = g.get(key)
    if v is None or v == "":
        return ""
    if v not in allowed:
        raise ValueError(f"{where}.{key}: one of {', '.join(allowed)}")
    return str(v)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a tides source")
    out: dict[str, Any] = {"source": src.strip()}
    for key in COMPANIONS:
        v = g.get(key, "")
        if not isinstance(v, str):
            raise ValueError(f"{where}.{key}: the id of a source")
        out[key] = v.strip()
    for key, most in (("title", 40), ("subtitle", 40)):
        v = g.get(key, "")
        if not isinstance(v, str) or len(v) > most:
            raise ValueError(f"{where}.{key}: at most {most} characters")
        out[key] = " ".join(v.split())
    hours = g.get("hours", 48)
    if isinstance(hours, bool) or hours not in HOURS:
        raise ValueError(f"{where}.hours: one of {', '.join(map(str, HOURS))}")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or ""
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    facing = g.get("beach_facing")
    if facing == "" or facing is None:
        facing = None
    elif isinstance(facing, bool) or not isinstance(facing, (int, float)) or not math.isfinite(facing) \
            or not 0 <= facing < 360:
        raise ValueError(f"{where}.beach_facing: compass degrees from 0 to 359 (or empty)")
    # tz "": the tide station's own zone
    return {**out, "hours": int(hours), "hour_format": hf, "tz": "" if tz == "inherit" else tz,
            "server_tz": default_tz, "units": _choice(g, "units", UNITS, where) or "inherit",
            "height_unit": _choice(g, "height_unit", HEIGHT_UNITS, where),
            "temperature_unit": _choice(g, "temperature_unit", TEMP_UNITS, where),
            "wind_unit": _choice(g, "wind_unit", WIND_UNITS, where),
            "beach_facing": None if facing is None else int(facing), "alerts": bool(g.get("alerts", True))}


def text_boxes(o: Mapping[str, Any]) -> list[tuple[str, str, int, int, int, int, dict[str, Any]]]:
    """The text version: ``(source, widget, x, y, w, h, options)`` on a 12x12 grid."""
    tide = o["source"]
    hours = {} if o["hour_format"] == "inherit" else {"hour_format": o["hour_format"]}
    curve = {**hours, "hours": 24 if o["hours"] == 24 else 48}
    top = [(tide, "next", 0, 0, 5, 6, hours), (tide, "curve", 5, 0, 7, 6, curve)]
    if o["marine"]:
        return top + [(tide, "table", 0, 6, 4, 6, hours), (o["marine"], "now", 4, 6, 4, 6, hours),
                      (tide, "sun_moon", 8, 6, 4, 6, hours)]
    return top + [(tide, "table", 0, 6, 7, 6, hours), (tide, "sun_moon", 7, 6, 5, 6, hours)]
