"""Options of the Tonight page (#800): ``graphics: {scene: tonight, source, conditions, satellites, space, title,
pinned, tz, hour_format, alerts}``. ``source`` is a ``sky`` source; the other three name optional companions. Pure
Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
COMPANIONS = ("conditions", "satellites", "space")     # options that name another source
MAX_PINNED = 5


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a sky source")
    out: dict[str, Any] = {"source": src.strip()}
    for key in COMPANIONS:
        v = g.get(key, "")
        if not isinstance(v, str):
            raise ValueError(f"{where}.{key}: the id of a source")
        out[key] = v.strip()
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    pinned = g.get("pinned") or []
    if not isinstance(pinned, (list, tuple)) or len(pinned) > MAX_PINNED \
            or not all(isinstance(p, str) and 0 < len(p.strip()) <= 24 for p in pinned):
        raise ValueError(f"{where}.pinned: at most {MAX_PINNED} target ids from the source's list")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or ""
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    # tz "": the sky source's zone, else the server's
    return {**out, "title": " ".join(title.split()), "pinned": tuple(dict.fromkeys(" ".join(p.split()) for p in pinned)),
            "tz": "" if tz == "inherit" else tz, "server_tz": default_tz, "hour_format": hf,
            "alerts": bool(g.get("alerts", True))}


def text_boxes(o: Mapping[str, Any]) -> list[tuple[str, str, int, int, int, int, dict[str, Any]]]:
    """The text version: ``(source, widget, x, y, w, h, options)`` on a 12x12 grid (never pixels: the
    picture of the page is the scene)."""
    sky, hours = o["source"], {} if o["hour_format"] == "inherit" else {"hour_format": o["hour_format"]}
    curves = {**hours, "pixels": "off"}
    if o["conditions"]:
        return [(sky, "night", 0, 0, 4, 6, hours), (sky, "altitude", 4, 0, 8, 6, curves),
                (sky, "targets", 0, 6, 5, 6, hours), (o["conditions"], "hours", 5, 6, 7, 6, hours)]
    return [(sky, "night", 0, 0, 5, 6, hours), (sky, "altitude", 5, 0, 7, 12, curves),
            (sky, "targets", 0, 6, 5, 6, hours)]
