"""Options of the rooms page (#811): ``graphics: {scene: rooms, source, title, tz, hour_format, turn, alerts}``.
Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a rooms source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or ""                          # empty: the source's own zone, where the rooms are
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    turn = g.get("turn", 10)
    if type(turn) is not int or not 5 <= turn <= 120:
        raise ValueError(f"{where}.turn: a whole number of seconds from 5 to 120")
    return {"source": src.strip(), "title": " ".join(title.split()), "tz": tz, "hour_format": hf, "turn": turn,
            "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    return {}
