"""Options of the energy page (#743): ``graphics: {scene: energy, source, title, tz, hour_format, px_per_kw}``.
Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of an energy, enphase, fronius, p1, shelly_em, solaredge or "
                         "victron source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    k = g.get("px_per_kw", "auto")
    if k != "auto" and (isinstance(k, bool) or not isinstance(k, (int, float)) or not 1 <= k <= 200):
        raise ValueError(f"{where}.px_per_kw: auto, or 1 to 200 pixels of ribbon width per kW")
    return {"source": src.strip(), "title": " ".join(title.split()), "tz": tz, "hour_format": hf,
            "px_per_kw": k if k == "auto" else float(k), "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    """The options of the text version's boxes (never pixels: the picture of the page is the scene)."""
    return {"pixels": "off"} if widget == "flow" else {}
