"""Options of the "Seismograph" page (#826): ``graphics: {scene: seismo, source, title, tz, hour_format, hours, gain,
hazards, alerts}``. ``source`` is a ``seismo`` source, ``hazards`` (optional) a ``hazards`` source whose earthquakes
are marked on the drum. Pure Python, no Pillow."""
from __future__ import annotations

import math
from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
HOURS = (6, 12, 24)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a seismo source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    hours = g.get("hours", 12)
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        hours = 0
    if hours not in HOURS:
        raise ValueError(f"{where}.hours: 6, 12 or 24")
    gain = g.get("gain", "auto")
    if gain in ("auto", "", None):
        gain = 0.0
    else:
        try:
            gain = float(gain)
        except (TypeError, ValueError):
            gain = -1.0
        if not math.isfinite(gain) or gain < 0:
            raise ValueError(f"{where}.gain: auto, or a number of counts per line height")
        gain = max(gain, 0.01) if gain else 0.0
    hazards = g.get("hazards", "")
    if not isinstance(hazards, str):
        raise ValueError(f"{where}.hazards: the id of a hazards source")
    return {"source": src.strip(), "title": " ".join(title.split()), "tz": tz, "hour_format": hf, "hours": hours,
            "gain": gain, "hazards": hazards.strip(), "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    return {}
