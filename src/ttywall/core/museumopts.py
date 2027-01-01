"""The museum page (#816): ``graphics: {scene: museum, source, fit, tz, hour_format, alerts}``. Pure Python, no
Pillow."""
from __future__ import annotations

from typing import Any, Mapping

FITS = ("fit", "fill")
HOUR_FORMATS = ("inherit", "24h", "12h")


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a museum source")
    out: dict[str, Any] = {"source": src.strip()}
    for key, allowed in (("fit", FITS), ("hour_format", HOUR_FORMATS)):
        value = str(g.get(key) or allowed[0])
        if value not in allowed:
            raise ValueError(f"{where}.{key}: one of {', '.join(allowed)}")
        out[key] = value
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    out.update(tz=tz, alerts=bool(g.get("alerts", True)))
    return out


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    return {}
