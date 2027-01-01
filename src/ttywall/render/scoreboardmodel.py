"""What the scoreboard page, its text widgets and its header show (#813), read from a ``board`` source's facts. Pure
Python."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.core import scoreboard as S
from ttywall.core.state import SourceState


@dataclass(frozen=True)
class Side:
    name: str
    colour: str
    score: int
    sets: int
    fouls: int
    taken: int                       # timeouts taken
    serving: bool


@dataclass(frozen=True)
class Match:
    rules: S.Rules
    home: Side
    away: Side
    period: int
    period_word: str
    results: tuple                   # (number, home, away, current)
    clock: S.Clock | None
    winner: str
    on: bool                         # a match is running (``scoreboard.running_match``)
    last: str
    label: str


def board_row(facts: Mapping[str, Any], board: str = "") -> Mapping[str, Any] | None:
    return next((b for b in facts.get("boards") or [] if b.get("score") and (not board or b.get("id") == board)), None)


def match_of(row: Mapping[str, Any], now: float) -> Match:
    sb = row["score"]
    rules = S.Rules(**{**sb["rules"], "points": tuple(sb["rules"]["points"])})
    v = {f["id"]: f.get("value") for f in row.get("fields") or []}
    stored = sb.get("clock") or {}

    def side(s: str) -> Side:
        return Side(S.name_of(v, s), S.colour_of(v, s), S.num(v, f"{s}_score"), S.num(v, f"{s}_sets"),
                    S.num(v, f"{s}_fouls"), S.num(v, f"{s}_timeouts"), rules.serving and v.get("serving") == s)

    return Match(rules, side("home"), side("away"), S.period_of(v), S.period_label(rules, v),
                 tuple(S.results(rules, v)), S.clock_at(rules, stored, now), S.winner(rules, v),
                 S.running_match(rules, v, stored, row.get("at"), now), str(sb.get("last") or ""),
                 str(row.get("label") or ""))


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
    return "" if board_row(view.facts, board) else "no scoreboard on this source"


def timeouts_left(m: Match, side: Side) -> int:
    return max(0, m.rules.timeouts - side.taken)


def short_name(name: str, width: int) -> str:
    """The name, cut after a whole word when it does not fit."""
    if len(name) <= width:
        return name
    cut = name[:width + 1].rsplit(" ", 1)[0].rstrip()
    return cut if 0 < len(cut) <= width else name[:max(0, width - 1)] + "~"


def line_text(m: Match, width: int = 0) -> str:
    """One line: period, clock, names and score. With a ``width`` the names give way, so the score is never cut off."""
    head = f"{S.period_short(m.rules, m.period)}" + (f" {m.clock.text}" if m.clock else "")
    if m.clock is not None and m.clock.state == "stopped":
        head += " stopped"
    sets = f"  ({m.home.sets}-{m.away.sets})" if m.rules.sets else ""
    home, away = m.home.name, m.away.name
    room = width - len(f"{head}   {m.home.score} : {m.away.score} {sets}")
    if width and len(home) + len(away) > room:
        half = max(3, room // 2)
        home, away = short_name(home, max(half, room - len(away))), short_name(away, max(half, room - len(home)))
    return f"{head}  {home} {m.home.score} : {m.away.score} {away}{sets}"
