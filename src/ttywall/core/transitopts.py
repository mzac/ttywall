"""Options of the transit departure board page (#742): ``graphics: {scene: transit, source, title, stops, ...}``.
Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
MAX_STOPS = 20


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a transit source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    stops = g.get("stops", ())
    if (not isinstance(stops, (list, tuple)) or len(stops) > MAX_STOPS
            or any(not isinstance(s, str) or not s.strip() for s in stops)):
        raise ValueError(f"{where}.stops: up to {MAX_STOPS} stop ids of the source (none: all of them)")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    return {"source": src.strip(), "title": " ".join(title.split()), "stops": tuple(dict.fromkeys(s.strip() for s in stops)),
            "tz": tz, "hour_format": hf, "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    """The options of the text version's boxes (never pixels: the picture of the page is the scene)."""
    if widget != "board":
        return {}
    out: dict[str, Any] = {"pixels": "off"}
    if o["stops"]:
        out["stops"] = list(o["stops"])
    return out
