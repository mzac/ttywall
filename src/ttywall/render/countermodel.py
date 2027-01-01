"""What the counter page and its text widget show (#818), read from a ``board`` source's facts. Pure Python."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.core import counter as C
from ttywall.core.state import SourceState


@dataclass(frozen=True)
class Counter:
    preparing: tuple[str, ...]          # the one waiting longest first
    ready: tuple[str, ...]              # the newest first
    specials: tuple[tuple[str, str, str], ...]
    status: str                         # "open" | "closed" | "" (nobody said)
    hours: str
    notes: tuple[str, str]
    just: bool                          # the newest ready number has just arrived
    flash: bool                         # ... within the last seconds
    label: str
    prefix: str = ""                    # letters shown before every number

    def show(self, n: str) -> str:
        return self.prefix + n if n and not n.startswith("+") else n


def board_row(facts: Mapping[str, Any], board: str = "") -> Mapping[str, Any] | None:
    return next((b for b in facts.get("boards") or [] if b.get("counter") and (not board or b.get("id") == board)),
                None)


def counter_of(row: Mapping[str, Any], now: float) -> Counter:
    v = {f["id"]: f.get("value") for f in row.get("fields") or []}
    meta = row.get("counter") or {}
    ready = tuple(reversed(C.numbers(v.get("ready"))))
    since = meta.get("since")
    age = now - since if isinstance(since, (int, float)) else None
    fresh = bool(ready) and age is not None and meta.get("called") == ready[0] and -5.0 <= age
    return Counter(tuple(C.numbers(v.get("preparing"))), ready,
                   tuple((str(r[0]), str(r[1]), str(r[2])) for r in v.get("specials") or []),
                   str(v.get("status") or ""), str(v.get("hours") or ""),
                   (str(v.get("hours_note") or ""), str(v.get("hours_note2") or "")),
                   fresh and age < C.JUST_READY_S, fresh and age < C.FLASH_S, str(row.get("label") or ""),
                   str(meta.get("prefix") or ""))


def problem(view: Any, board: str = "") -> str:
    """Why there is no current board to show ("" when there is one)."""
    if view is None:
        return "source not found"
    state = view.status.state
    if state is not SourceState.FRESH:
        return {SourceState.STALE: "data is old", SourceState.FAILED: "the source failed",
                SourceState.AUTH_FAILED: "the source failed"}.get(state, "waiting for data")
    if "boards" not in view.facts:
        return "not a board source"
    return "" if board_row(view.facts, board) else "no counter on this source"
