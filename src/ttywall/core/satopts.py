"""Options of the satellites page (#744): ``graphics: {scene: satellites, source, title, hours, ...}``. Pure Python, no
Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
LANE_HOURS = (6, 12, 24, 48)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a satellites source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hours = g.get("hours", 12)
    if isinstance(hours, bool) or hours not in LANE_HOURS:
        raise ValueError(f"{where}.hours: one of {', '.join(str(h) for h in LANE_HOURS)}")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    show = g.get("show_position", False)
    if not isinstance(show, bool):
        raise ValueError(f"{where}.show_position: true or false")
    return {"source": src.strip(), "title": " ".join(title.split()), "hours": int(hours), "tz": tz, "hour_format": hf,
            "alerts": bool(g.get("alerts", True)), "show_position": show}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    """The options of the text version's boxes (never pixels: the picture of the page is the scene)."""
    return {"pixels": "off"} if widget in ("sky", "passes") else {}
