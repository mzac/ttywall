"""Options of the Field and garden page (#817): ``graphics: {scene: garden, source, title, hour_format, alerts}``.
``source`` is a ``garden`` source; its time zone is the page's. Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a garden source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    return {"source": src.strip(), "title": " ".join(title.split()), "server_tz": default_tz, "hour_format": hf,
            "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, options: Mapping[str, Any]) -> dict[str, Any]:
    return {}
