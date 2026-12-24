"""The earthquake map page (#540): ``graphics: {scene: quakes, source, title, region, tz, hour_format}`` and the
regions it can show. A region is a fixed box chosen by whoever edits the page: it is never derived from the source's
``location`` secret, so the picture says nothing about where anybody is. Pure Python, no Pillow."""
from __future__ import annotations

import math
from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
ASPECT = 1856 / 752             # the map card of the page (render/gfx/quakes.py)
WORLD = (80.0, -66.0)           # top and bottom latitude of the two world views
# name -> (label, centre latitude, centre longitude, latitude span; None = the whole world)
REGIONS: dict[str, tuple[str, float, float, float | None]] = {
    "world": ("World", 0.0, 0.0, None),
    "pacific": ("Pacific", 0.0, 180.0, None),
    "north-america": ("North America", 45.0, -105.0, 50.0),
    "south-america": ("South America", -22.0, -65.0, 62.0),
    "europe": ("Europe", 50.0, 15.0, 36.0),
    "africa": ("Africa", 5.0, 20.0, 66.0),
    "west-asia": ("Western Asia", 32.0, 55.0, 38.0),
    "east-asia": ("East Asia", 35.0, 130.0, 36.0),
    "southeast-asia": ("Southeast Asia", 3.0, 115.0, 40.0),
    "oceania": ("Oceania", -28.0, 160.0, 46.0),
    "alaska": ("Alaska and Aleutians", 58.0, -165.0, 30.0),
}


def bounds(region: str) -> tuple[float, float, float, float]:
    """``(lat_top, lat_bot, lon0, lon_span)`` of a region (an unknown name is the world)."""
    _, lat, lon, span = REGIONS.get(region, REGIONS["world"])
    if span is None:
        return WORLD[0], WORLD[1], lon, 360.0
    return lat + span / 2, lat - span / 2, lon, min(360.0, span * ASPECT / math.cos(math.radians(lat)))


def in_region(lat: float, lon: float, region: str) -> bool:
    """Whether the point belongs to the region's list (the world views list everything)."""
    if REGIONS.get(region, REGIONS["world"])[3] is None:
        return True
    top, bot, lon0, span = bounds(region)
    return bot <= lat <= top and abs((lon - lon0 + 180) % 360 - 180) <= span / 2


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a hazards source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    region = str(g.get("region", "world"))
    if region not in REGIONS:
        raise ValueError(f"{where}.region: one of {', '.join(REGIONS)}")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    return {"source": src.strip(), "title": " ".join(title.split()), "region": region, "tz": tz, "hour_format": hf,
            "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    """The options of the text version's box: the same region."""
    return {"region": o["region"]} if widget == "region" else {}
