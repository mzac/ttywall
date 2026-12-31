"""Resource rows (#811; also meant for #822, #823 and #794): one row per resource (a room, a machine, a class) with
what is on now, until when, what comes next and a state word. Generic and pure: a source turns its items into
``Resource`` values, ``row`` says how they stand at a time. ``render/gfx/resourcerows.py`` draws a row with its time
bar."""
from __future__ import annotations

from dataclasses import dataclass

FREE, BUSY, SOON, UNKNOWN = "free", "busy", "soon", "unknown"


@dataclass(frozen=True)
class Slot:
    start: float                # epoch seconds
    end: float
    title: str
    detail: str = ""


@dataclass(frozen=True)
class Resource:
    name: str
    slots: tuple[Slot, ...] = ()            # timed, any order
    stale_since: float | None = None        # its data is old: when it was last read
    known: bool = True                      # False: it was never read


@dataclass(frozen=True)
class Row:
    """``state``: ``free`` | ``busy`` | ``soon`` (free, the next one starts within the limit) | ``unknown``.
    ``until``: when the current state ends (the end of ``now``, else the start of ``next``; None: nothing more
    before ``day_end``)."""

    name: str
    state: str
    now: Slot | None
    until: float | None
    next: Slot | None
    slots: tuple[Slot, ...]
    stale_since: float | None = None


def row(res: Resource, now: float, *, day_end: float, soon_s: float = 0.0) -> Row:
    slots = tuple(sorted(res.slots, key=lambda s: (s.start, s.end)))
    running = [s for s in slots if s.start <= now < s.end]
    cur = max(running, key=lambda s: (s.start, s.end)) if running else None
    nxt = next((s for s in slots if s.start > now), None)
    if not res.known:
        return Row(res.name, UNKNOWN, None, None, None, (), res.stale_since)
    if cur:
        return Row(res.name, BUSY, cur, cur.end, nxt, slots, res.stale_since)
    state = SOON if soon_s and nxt and nxt.start - now <= soon_s else FREE
    return Row(res.name, state, None, nxt.start if nxt and nxt.start < day_end else None, nxt, slots, res.stale_since)
