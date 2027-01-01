"""Options of the observatory page (#802): ``graphics: {scene: observatory, source, sky, title, east, stars, ...}``. Pure
Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
EAST = ("left", "right")


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of an observatory source")
    sky = g.get("sky", "")
    if not isinstance(sky, str):
        raise ValueError(f"{where}.sky: the id of a sky source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    east = g.get("east", "left")
    if east not in EAST:
        raise ValueError(f"{where}.east: left (the sky as you look up) or right (as a map)")
    stars = g.get("stars", True)
    if not isinstance(stars, bool):
        raise ValueError(f"{where}.stars: true or false")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    return {"source": src.strip(), "sky": sky.strip(), "title": " ".join(title.split()), "east": east, "stars": stars, "tz": tz,
            "hour_format": hf, "alerts": bool(g.get("alerts", True))}


def text_boxes(o: Mapping[str, Any]) -> list[tuple[str, str, int, int, int, int, dict[str, Any]]]:
    """The text version: ``(source, widget, x, y, w, h, options)`` on a 12x12 grid; with a sky source its
    altitude curves stand beside the equipment."""
    src, sky = o["source"], o["sky"]
    out = [(src, "status", 0, 0, 5, 7, {}), (src, "guiding", 5, 0, 7, 7, {})]
    if not sky:
        return out + [(src, "equipment", 0, 7, 12, 5, {})]
    curves: dict[str, Any] = {"pixels": "off"}
    if o["hour_format"] != "inherit":
        curves["hour_format"] = o["hour_format"]
    return out + [(src, "equipment", 0, 7, 6, 5, {}), (sky, "altitude", 6, 7, 6, 5, curves)]
