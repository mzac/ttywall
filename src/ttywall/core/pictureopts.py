"""The picture page (#815): ``graphics: {scene: picture, source, title, fit, crop, background, layout, tz,
hour_format, alerts}``. Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

FITS = ("fit", "fill")
BACKGROUNDS = ("black", "blur")
LAYOUTS = ("auto", "full", "earth")
HOUR_FORMATS = ("inherit", "24h", "12h")


def crop_of(value: Any, where: str) -> tuple[float, float, float, float] | None:
    """``[x, y, width, height]`` in percent of the picture, as on camera pages."""
    if value in (None, "", []):
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4 \
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        raise ValueError(f"{where}.crop: four numbers [x, y, width, height] in percent")
    x, y, w, h = (float(v) for v in value)
    if not (x >= 0 and y >= 0 and w >= 1 and h >= 1 and x + w <= 100.001 and y + h <= 100.001):
        raise ValueError(f"{where}.crop: x and y from 0, width and height from 1, and the area inside the picture")
    return (x, y, w, h)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a picture source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    out: dict[str, Any] = {"source": src.strip(), "title": " ".join(title.split())}
    for key, allowed in (("fit", FITS), ("background", BACKGROUNDS), ("layout", LAYOUTS),
                         ("hour_format", HOUR_FORMATS)):
        value = str(g.get(key) or allowed[0])
        if value not in allowed:
            raise ValueError(f"{where}.{key}: one of {', '.join(allowed)}")
        out[key] = value
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    out.update(crop=crop_of(g.get("crop"), where), tz=tz, alerts=bool(g.get("alerts", True)))
    return out


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    return {}
