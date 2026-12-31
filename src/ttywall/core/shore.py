"""Wind and swell against the direction a beach looks (``beach_facing``, #785): the words widgets and pages share.

``beach_facing`` is the compass direction looking out to sea from the beach. Wind and swell directions are where they
come **from**, in degrees, as weather services give them. Without ``beach_facing`` there is no word: every function
returns None.
"""

from __future__ import annotations

ONSHORE_WITHIN = 30.0      # degrees either side of straight from the sea (and straight from the land)


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def relative(direction: float, beach_facing: float) -> float:
    """``direction`` seen from the beach: -180..180 degrees, 0 is straight from the sea, positive is to the right of
    someone looking out."""
    return (float(direction) - float(beach_facing) + 180.0) % 360.0 - 180.0


def shore(wind_from: object, beach_facing: object) -> str | None:
    """``onshore`` (from the sea, within 30 degrees), ``cross-onshore`` (30-60), ``cross-shore`` (60-120),
    ``cross-offshore`` (120-150) or ``offshore`` (from the land, within 30 degrees)."""
    if not (_number(wind_from) and _number(beach_facing)):
        return None
    off = abs(relative(wind_from, beach_facing))   # type: ignore[arg-type]
    if off <= ONSHORE_WITHIN:
        return "onshore"
    if off >= 180.0 - ONSHORE_WITHIN:
        return "offshore"
    if off < 60.0:
        return "cross-onshore"
    if off > 120.0:
        return "cross-offshore"
    return "cross-shore"


def swell_angle(swell_from: object, beach_facing: object) -> str | None:
    """How swell meets the beach: ``straight in`` (within 20 degrees), ``from the left`` or ``from the right`` (as seen
    looking out to sea, up to 90 degrees), else ``from behind`` (it comes from the land side)."""
    if not (_number(swell_from) and _number(beach_facing)):
        return None
    off = relative(swell_from, beach_facing)   # type: ignore[arg-type]
    if abs(off) <= 20.0:
        return "straight in"
    if abs(off) > 90.0:
        return "from behind"
    return "from the right" if off > 0 else "from the left"
