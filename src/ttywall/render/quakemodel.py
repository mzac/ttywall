"""What the earthquake map page shows (#540), read from the facts of a ``hazards`` source. Only ``map_quakes`` is used:
the quakes of the whole USGS feed, chosen without the source's ``location`` secret and carrying no distance, so nothing
on the page depends on where anybody is. Hashable. A source that is not fresh gives only the reason. Pure: no Pillow,
no I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from ttywall.core import quakeopts as QO

LEVELS = ("ok", "info", "warn", "crit")
MAX_POINTS = 300


@dataclass(frozen=True)
class Quake:
    lat: float
    lon: float
    mag: float
    at: float
    level: str
    place: str


@dataclass(frozen=True)
class Model:
    reason: str                         # "" = current data; else why nothing can be said
    quakes: tuple[Quake, ...] = ()      # those of the region, newest first
    total: int = 0                      # of the whole feed
    period: str = ""                    # hour | day | week
    min_mag: float | None = None


def _num(x: Any, lo: float, hi: float) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x) if math.isfinite(x) and lo <= x <= hi else None


def points(facts: Any) -> list[Quake]:
    """The well-formed entries of ``map_quakes`` (``[lat, lon, mag, at, level, place]``), newest first."""
    raw = facts.get("map_quakes")
    out = []
    for r in raw[:MAX_POINTS] if isinstance(raw, (list, tuple)) else ():
        if not isinstance(r, (list, tuple)) or len(r) < 6:
            continue
        lat, lon = _num(r[0], -90, 90), _num(r[1], -180, 180)
        mag, at = _num(r[2], -2, 10), _num(r[3], 0, 4e10)
        if lat is None or lon is None or mag is None or at is None:
            continue
        place = " ".join("".join(c if c.isprintable() else " " for c in str(r[5])[:200]).split())[:60]
        out.append(Quake(lat, lon, mag, at, r[4] if r[4] in LEVELS else "ok", place))
    out.sort(key=lambda q: -q.at)
    return out


def _reason(view: Any) -> str:
    if view is None:
        return "source not found"
    state = view.status.state.value
    if view.status.last_ok is None and state in ("fresh", "stale"):
        return "waiting for data"
    if state != "fresh":
        return {"auth_failed": "the feed refused the request", "failed": "the earthquake feed cannot be read"}.get(
            state, "data is stale")
    if view.item("quakes/error") is not None:
        return "the earthquake feed cannot be read"
    if "map_quakes" not in view.facts:
        return "no earthquake data from this source" if (view.items or view.facts) else "waiting for data"
    return ""


def model(view: Any, region: str) -> Model:
    """``view``: the hazards source's ``SourceView`` (None: no such source)."""
    reason = _reason(view)
    if reason:
        return Model(reason=reason)
    found = points(view.facts)
    period = view.facts.get("map_period")
    return Model("", tuple(q for q in found if QO.in_region(q.lat, q.lon, region)), len(found),
                 period if period in ("hour", "day", "week") else "",
                 _num(view.facts.get("map_min_magnitude"), 0, 10))
