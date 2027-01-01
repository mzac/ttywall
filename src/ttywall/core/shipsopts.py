"""Options of the ships page (#789): ``graphics: {scene: ships, source, title, range, offset, map, rings, labels,
max_labels, vector_minutes, trails, panel, legend, show_observer, tz, hour_format, alerts}``. ``source`` is an ``ais``
source. Pure Python, no Pillow. No latitude or longitude is an option: the chart centre is the observer (the source's
``location`` secret) moved by ``offset``, a bearing and a distance."""
from __future__ import annotations

import math
from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
RANGES = (0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 40.0)        # nm or km, by the source's units
DEFAULT_RANGE = 1.0
MAPS = ("detailed", "coarse", "none")
LABELS = ("all", "moving", "watch", "off")
PANELS = ("right", "off")
MAX_OFFSET = 100.0


def parse_offset(v: Any, where: str = "graphics.offset") -> tuple[float, float]:
    """``"135 2.5"`` (bearing in degrees, distance in the source's units) as a pair; (0, 0) when empty."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return 0.0, 0.0
    parts = v.split() if isinstance(v, str) else []
    try:
        brg, dist = (float(p) for p in parts)
    except ValueError:
        raise ValueError(f'{where}: "<bearing> <distance>" such as "135 2.5"') from None
    if not (math.isfinite(brg) and math.isfinite(dist) and 0 <= brg <= 360 and 0 <= dist <= MAX_OFFSET):
        raise ValueError(f"{where}: a bearing of 0 to 360 and a distance of 0 to {MAX_OFFSET:g}")
    return brg % 360, dist


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of an ais source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    rng = g.get("range", DEFAULT_RANGE)
    if rng != "auto" and not (_number(rng) and float(rng) in RANGES):
        raise ValueError(f"{where}.range: auto or one of {', '.join(f'{r:g}' for r in RANGES)}")
    choices = {}
    for key, allowed in (("map", MAPS), ("labels", LABELS), ("panel", PANELS)):
        v = g.get(key, allowed[0])
        v = allowed[0] if v is True else "off" if v is False and "off" in allowed else v   # YAML's bare off
        if v not in allowed:
            raise ValueError(f"{where}.{key}: one of {', '.join(allowed)}")
        choices[key] = v
    most = g.get("max_labels", 25)
    if isinstance(most, bool) or not isinstance(most, int) or not 0 <= most <= 100:
        raise ValueError(f"{where}.max_labels: 0 to 100")
    vector = g.get("vector_minutes", "auto")
    if vector != "auto" and not (_number(vector) and 0 <= vector <= 60):
        raise ValueError(f"{where}.vector_minutes: auto or 0 to 60")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    url = str(g.get("overpass_url") or "")
    return {"source": src.strip(), "title": " ".join(title.split()), "range": rng if rng == "auto" else float(rng),
            "offset": parse_offset(g.get("offset"), f"{where}.offset"), **choices, "max_labels": most,
            "vector_minutes": vector if vector == "auto" else float(vector), "trails": bool(g.get("trails", True)),
            "rings": bool(g.get("rings", True)), "legend": bool(g.get("legend", True)),
            "show_observer": bool(g.get("show_observer", False)), "overpass_url": url,
            "map_file": str(g.get("map_file") or ""), "map_refresh_days": int(g.get("map_refresh_days", 30)),
            "tz": default_tz if tz == "inherit" else tz, "hour_format": hf, "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    return {"timezone": o["tz"]} if widget == "movements" and o.get("tz") else {}
