"""The photo page (#905): ``graphics: {scene: photos, source, title, layout, background, duration, order, caption, tz}``.
Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.core.photos import ORDERS

LAYOUTS = ("fit", "fill")
BACKGROUNDS = ("blur", "black", "mat")
CAPTIONS = ("none", "date")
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
    out.update(duration=float(duration), tz=tz, alerts=bool(g.get("alerts", True)))
    return out
