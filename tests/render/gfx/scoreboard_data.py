"""Invented matches for the scoreboard page (#813): built with the real engine, so the facts are what a display gets."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core import boards as B
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.board import build_snapshot

NOW = datetime(2026, 11, 14, 19, 42, tzinfo=timezone.utc).timestamp()
TITLE = "Example Sports Hall"


def engine(sport: str = "basketball", *, at: float = NOW, **entry) -> tuple[B.BoardEngine, list]:
    clock = [at]
    eng = B.BoardEngine(lambda: clock[0])
    eng.configure("hall", B.parse_defs("hall", {"boards": [{"id": "court", "kind": "scoreboard", "sport": sport,
                                                            **entry}]}))
    return eng, clock


def do(eng: B.BoardEngine, action: str, field: str | None = None, value=None) -> dict:
    return eng.command("hall/court", action, field, value, by="test", origin=f"test{action}{field}{len(eng._posts)}")


def put(eng: B.BoardEngine, **values) -> None:
    for i, (k, v) in enumerate(values.items()):
        eng.command("hall/court", "set", k, v, by=f"setup{i}", origin="setup")


def basketball() -> tuple[B.BoardEngine, float]:
    eng, t = engine(at=NOW - 324)
    put(eng, home="Riverside", away="North End", home_score=58, away_score=59, period=3,
        history=[["21", "18"], ["19", "24"]], home_fouls=3, away_fouls=4, home_timeouts=1, away_timeouts=2)
    do(eng, "clock", value="start")
    t[0] = NOW - 5
    do(eng, "inc", "away_score", 2)
    t[0] = NOW
    return eng, NOW


def volleyball() -> tuple[B.BoardEngine, float]:
    eng, t = engine("volleyball")
    put(eng, home="Harbour VC", away="Hilltop", home_score=16, away_score=14, period=4, home_sets=2, away_sets=1,
        history=[["25", "21"], ["19", "25"], ["25", "23"]], home_timeouts=1, serving="away")
    do(eng, "inc", "home_score", 1)
    return eng, NOW


def view_of(eng: B.BoardEngine, now: float = NOW, state: SourceState = SourceState.FRESH) -> SourceView:
    snap = build_snapshot("hall", eng)
    return SourceView("hall", (), snap.facts, SourceStatus(state=state, last_ok=now - 1), now)


def view(sets: bool = False) -> SourceView:
    """The basketball match of the mockup (``sets``: the volleyball one)."""
    eng, now = volleyball() if sets else basketball()
    return view_of(eng, now)


def case(name: str):
    """(scene options, view, now, alert counts, keys on this display) of one picture."""
    opts = {"title": TITLE, "tz": "UTC", "hour_format": "24h"}
    alert, keys, state = (0, 0, False), True, SourceState.FRESH
    if name == "volleyball":
        eng, now = volleyball()
    elif name == "football":
        eng, t = engine("football", at=NOW - 1900)
        put(eng, home="Meadow Rovers Athletic", away="Old Mill")
        do(eng, "clock", value="start")
        do(eng, "inc", "home_score", 1)
        t[0] = now = NOW
    elif name == "generic":
        eng, _ = engine("generic")
        put(eng, home="Quiz Owls", away="The Foxes", home_score=112, away_score=7, home_colour="sky",
            away_colour="white")
        now = NOW
    else:
        eng, now = basketball()
        if name == "paused_crit":
            do(eng, "clock", value="stop")
            alert = (1, 0, False)
        elif name == "stale":
            state = SourceState.STALE
        elif name == "nooper":
            opts["operator"] = False
            keys = False
    return opts, view_of(eng, now, state), now, alert, keys
