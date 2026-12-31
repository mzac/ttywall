"""The photo page (#905): ``graphics: {scene: photos, source, title, layout, background, duration, order, caption,
weather, hour_format, night_from, night_to, tz}``. Pure Python, no Pillow."""
from __future__ import annotations

import re
from typing import Any, Mapping

from ttywall.core.photos import ORDERS
from ttywall.core.photowall import WALLS

LAYOUTS = ("auto", "fit", "fill", "pair", "frame", *WALLS)
PAIRING = ("auto", "pair")              # layouts that may show two photos at once
BACKGROUNDS = ("blur", "black", "mat", "mat-dark")
CAPTIONS = ("none", "date")
HOUR_FORMATS = ("inherit", "24h", "12h")
_CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
MIN_DURATION, DEFAULT_DURATION, MAX_DURATION = 10, 30, 3600


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a source with photos")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    out: dict[str, Any] = {"source": src.strip(), "title": " ".join(title.split())}
    for key, allowed in (("layout", LAYOUTS), ("background", BACKGROUNDS), ("order", ORDERS), ("caption", CAPTIONS)):
        value = str(g.get(key, allowed[0]))
        if value not in allowed:
            raise ValueError(f"{where}.{key}: one of {', '.join(allowed)}")
        out[key] = value
    duration = g.get("duration", DEFAULT_DURATION)
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) \
            or not MIN_DURATION <= duration <= MAX_DURATION:
        raise ValueError(f"{where}.duration: {MIN_DURATION} to {MAX_DURATION} seconds")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    weather = g.get("weather", "")
    if not isinstance(weather, str) or len(weather) > 64:
        raise ValueError(f"{where}.weather: the id of a weather source (optional, layout frame)")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    night = {}
    for key in ("night_from", "night_to"):
        value = g.get(key) or ""
        if value and (not isinstance(value, str) or not _CLOCK.fullmatch(value)):
            raise ValueError(f"{where}.{key}: a time of day as \"HH:MM\" (in quotes)")
        night[key] = value
    if bool(night["night_from"]) != bool(night["night_to"]) or night["night_from"] and len(set(night.values())) == 1:
        raise ValueError(f"{where}: night_from and night_to go together and differ")
    out.update(duration=float(duration), tz=tz, weather=weather.strip(), hour_format=hf, **night,
               alerts=bool(g.get("alerts", True)))
    return out
