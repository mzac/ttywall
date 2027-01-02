"""Resource rows (#811; also meant for #822, #823 and #794): one row per resource (a room, a machine, a class) with
what is on now, until when, what comes next and a state word (free, busy, soon, out of order, unknown). Generic and pure: a source turns its items into
``Resource`` values, ``row`` says how they stand at a time. ``render/gfx/resourcerows.py`` draws a row with its time
bar."""
from __future__ import annotations

from dataclasses import dataclass

FREE, BUSY, SOON, UNKNOWN, OUT = "free", "busy", "soon", "unknown", "out"


@dataclass(frozen=True)
class Slot:
    start: float                # epoch seconds
    end: float
    title: str
    detail: str = ""
    out: bool = False           # not a booking: the resource is out of order in this time (#994)


@dataclass(frozen=True)
class Resource:
    name: str
    slots: tuple[Slot, ...] = ()            # timed, any order
    stale_since: float | None = None        # its data is old: when it was last read
    known: bool = True                      # False: it was never read
    out: str | None = None                  # marked out of order by hand: the note ("" = none)


@dataclass(frozen=True)
class Row:
    """``state``: ``free`` | ``busy`` | ``soon`` (free, the next one starts within the limit) | ``unknown`` | ``out``
    (out of order: ``note`` says why, ``until`` is None when it was marked by hand, ``next`` is the next booking).
    ``until``: when the current state ends (the end of ``now``, else the start of ``next``; None: nothing more
    before ``day_end``)."""

    name: str
    state: str
    now: Slot | None
    until: float | None
    next: Slot | None
    slots: tuple[Slot, ...]
    stale_since: float | None = None
    note: str = ""


def row(res: Resource, now: float, *, day_end: float, soon_s: float = 0.0) -> Row:
    slots = tuple(sorted(res.slots, key=lambda s: (s.start, s.end)))
    running = [s for s in slots if s.start <= now < s.end]
    broken = [s for s in running if s.out]
    if res.out is not None or broken:       # whatever the calendar says, and also when it was never read
        booking = next((s for s in slots if s.start > now and not s.out), None)
        last = max(broken, key=lambda s: s.end) if broken else None
        note, until = (res.out, None) if res.out is not None else (last.detail, last.end)
        return Row(res.name, OUT, None, until, booking, slots, res.stale_since, note)
    cur = max(running, key=lambda s: (s.start, s.end)) if running else None
    nxt = next((s for s in slots if s.start > now), None)
    if not res.known:
        return Row(res.name, UNKNOWN, None, None, None, (), res.stale_since)
    if cur:
        return Row(res.name, BUSY, cur, cur.end, nxt, slots, res.stale_since)
    state = SOON if soon_s and nxt and not nxt.out and nxt.start - now <= soon_s else FREE
    return Row(res.name, state, None, nxt.start if nxt and nxt.start < day_end else None, nxt, slots, res.stale_since)
