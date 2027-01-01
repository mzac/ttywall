"""Options of the household page (#825): ``graphics: {scene: household, source, title, weather, transit, walk, privacy,
hour_format, alerts}``. The time zone, bins, turns and dinners are the source's. Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
PRIVACY = ("source", "initials", "hidden")


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a household source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    privacy = str(g.get("privacy", "source"))
    if privacy not in PRIVACY:
        raise ValueError(f"{where}.privacy: one of {', '.join(PRIVACY)}")
    walk = g.get("walk", 5)
    if isinstance(walk, bool) or not isinstance(walk, (int, float)) or not 0 <= walk <= 90:
        raise ValueError(f"{where}.walk: minutes from 0 to 90")
    out = {"source": src.strip(), "title": " ".join(title.split()), "hour_format": hf, "privacy": privacy,
           "walk": int(walk), "alerts": bool(g.get("alerts", True))}
    for key in ("weather", "transit"):
        v = g.get(key, "")
        if not isinstance(v, str) or len(v) > 64:
            raise ValueError(f"{where}.{key}: the id of a {key} source")
        out[key] = v.strip()
    return out


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    return {"privacy": o["privacy"]} if o.get("privacy") in ("initials", "hidden") else {}
