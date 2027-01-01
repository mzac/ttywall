"""Options of the River levels page (#810): ``graphics: {scene: rivers, source, title, gauge, days, tz, hour_format,
alerts}``. ``source`` is a ``rivers`` source. Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
DAYS = (3, 5, 7)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a rivers source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    gauge = g.get("gauge", "")
    if not isinstance(gauge, str) or len(gauge) > 64:
        raise ValueError(f"{where}.gauge: the name or station of one gauge (empty: the first)")
    days = g.get("days", 5)
    if isinstance(days, bool) or days not in DAYS:
        raise ValueError(f"{where}.days: one of {', '.join(map(str, DAYS))}")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or ""
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/London")
    # tz "": the source's time zone, else the server's
    return {"source": src.strip(), "title": " ".join(title.split()), "gauge": " ".join(gauge.split()),
            "days": int(days), "tz": "" if tz == "inherit" else tz, "server_tz": default_tz, "hour_format": hf,
            "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, options: Mapping[str, Any]) -> dict[str, Any]:
    return {"gauge": options["gauge"]} if widget == "gauge" and options["gauge"] else {}
