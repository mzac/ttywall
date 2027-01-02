"""The state of each machine of a makerspace board (#823), read from the source its row names: a fact, an item, or the
bookings of a room (the resource rows of #811). A state that cannot be told is ``unknown``, never ``free``. Used by
the core ``machines`` box and the makerspace page. Pure Python."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from ttywall.core import makerspaceopts as O
from ttywall.render import resourcemodel as R
from ttywall.render import roomsmodel as RM
from ttywall.render.cells import sanitize

FREE, BUSY, OUT, UNKNOWN = "free", "busy", "out", "unknown"
WORDS = {FREE: "FREE", BUSY: "IN USE", OUT: "OUT OF ORDER", UNKNOWN: "UNKNOWN"}


@dataclass(frozen=True)
class Machine:
    name: str
    state: str
    note: str = ""


def _values(text: str) -> set[str]:
    return {v.strip().casefold() for v in text.split(",") if v.strip()}


def _text(v: Any) -> str:
    if v is None or isinstance(v, (Mapping, list, tuple)):
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        v = f"{v:g}"
    return sanitize(" ".join(str(v).split()))[:60]


def _state(row: O.Row, value: str) -> str:
    """What ``value`` means: the lists the row gives come before the usual words, so that ``free: "on"`` works."""
    kinds = ((OUT, row.out, O.OUT_VALUES), (BUSY, row.busy, O.BUSY_VALUES), (FREE, row.free, O.FREE_VALUES))
    if value:
        for lists in ([(s, own) for s, own, _d in kinds if own], [(s, usual) for s, own, usual in kinds if not own]):
            for s, words in lists:
                if value in _values(words):
                    return s
    return UNKNOWN


def _booking(row: O.Row, view: Any, now: float, hf: str) -> tuple[str, str]:
    board = RM.board(view, now=now)
    want = row.room.casefold()
    found = next((r for r in board.rows if r.name.casefold() == want), None) if board else None
    if found is not None and found.state == R.OUT:
        return OUT, found.note or ("" if found.until is None else f"until {RM.until(found.until, board, hf)}")
    if found is None or found.state == R.UNKNOWN or found.stale_since is not None:
        return UNKNOWN, ""
    if found.state == R.BUSY and found.until is not None:
        return BUSY, f"until {RM.until(found.until, board, hf)}"
    if found.next is not None and found.next.start < board.day_end:
        return FREE, f"booked from {RM.clock(found.next.start, RM.zone(board.tz), hf)}"
    return FREE, ""


def machine(row: O.Row, view: Any, now: float, hf: str = "24h") -> Machine:
    name = sanitize(row.name)
    if view is None:
        return Machine(name, UNKNOWN, "no source")
    if view.status.state.value != "fresh":
        return Machine(name, UNKNOWN, "no data")
    note = ""
    if row.room:
        state, note = _booking(row, view, now, hf)
    else:
        if row.fact:
            value = _text(view.facts.get(row.fact))
        else:
            it = view.item(row.item)
            value = "" if it is None or it.severity.label == "unknown" else _text(it.detail).split(" (")[0]
        state = _state(row, value.casefold())
    extra = ""
    if row.note_fact:
        extra = _text(view.facts.get(row.note_fact))
    elif row.note_item:
        it = view.item(row.note_item)
        extra = _text(it.detail) if it is not None else ""
    return Machine(name, state, extra or note or (sanitize(row.note) if state == OUT else ""))


def evaluate(rows: Iterable[O.Row], view_of: Callable[[str], Any], now: float, hf: str = "24h") -> tuple[Machine, ...]:
    return tuple(machine(r, view_of(r.source), now, hf) for r in rows)


def summary(machines: Iterable[Machine]) -> str:
    ms = list(machines)
    n = {s: sum(1 for m in ms if m.state == s) for s in (FREE, BUSY, OUT, UNKNOWN)}
    parts = [f"{n[FREE]} free", f"{n[BUSY]} in use", f"{n[OUT]} out of order"]
    return "  ·  ".join(parts + ([f"{n[UNKNOWN]} unknown"] if n[UNKNOWN] else []))


def row_sources(options: Any) -> set[str]:
    """The sources a ``machines`` box reads."""
    raw = options.get("rows") if isinstance(options, Mapping) else None
    if not isinstance(raw, (list, tuple)):
        return set()
    return {str(r["source"]) for r in raw if isinstance(r, Mapping) and r.get("source")}
