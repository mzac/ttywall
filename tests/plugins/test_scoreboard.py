"""Scoreboards (#813): the presets, the clock, next period and set, undo, what holds a page, and the text widgets."""
from __future__ import annotations

import json

import pytest

from tests.plugins.harness import T0, check_golden, render, view_of
from ttywall.core import boards as B
from ttywall.core import scoreboard as S
from ttywall.plugins import board as P
from ttywall.render.term import XTERM

KEY = "hall/court"


def engine(sport="basketball", state=None, **entry):
    clock = [T0]
    saved: list = []
    e = B.BoardEngine(lambda: clock[0], state=state, save=saved.append)
    e.t, e.saved = clock, saved
    e.configure("hall", B.parse_defs("hall", {"boards": [{"id": "court", "kind": "scoreboard", "sport": sport,
                                                          **entry}]}))
    return e


def do(e, action, field=None, value=None):
    return e.command(KEY, action, field, value, by="t", origin="test")


def val(e, fid):
    d = e.get(KEY)
    return e.value(d, d.field_def(fid))


def face(e):
    d = e.get(KEY)
    return S.clock_at(d.score, e.clock_state(d), e.clock())


def entry(e):
    return e.row(e.get(KEY))["score"]["last"]


def refused(e, *a):
    with pytest.raises(B.BoardError):
        do(e, *a)


def test_presets_and_options():
    assert {"football", "basketball", "handball", "volleyball", "table_tennis", "generic"} <= set(S.SPORTS)
    for sport in S.SPORTS:
        d = engine(sport).get(KEY)
        assert d.kind == "scoreboard" and {"home", "away", "home_score", "away_score", "history"} <= \
            {f.id for f in d.fields}
    assert engine("basketball", period_minutes=12).get(KEY).score.length == 720
    assert engine("volleyball", set_points=15).get(KEY).score.decider == 15
    assert engine("table_tennis", set_points=21).get(KEY).score.decider == 21
    assert engine("generic", clock="down", period_minutes=2).get(KEY).score.clock == "down"
    for bad in ({"sport": "chess"}, {"sport": "volleyball", "clock": "up"}, {"period_minutes": 0}):
        assert B.check_options({"boards": [{"id": "a", "kind": "scoreboard", **bad}]}) is not None, bad
    # a scoreboard has its own fields
    assert B.check_options({"boards": [{"id": "a", "kind": "scoreboard"}],
                            "fields": [{"board": "a", "id": "x"}]}) is not None
    assert B.check_options({"boards": [{"id": "a", "kind": "scoreboard"}]}) is None


def test_clock_runs_on_the_server_and_survives_a_restart():
    e = engine()
    assert face(e).state == "ready" and face(e).text == "10:00"
    do(e, "clock", value="toggle")
    e.t[0] = T0 + 60.5
    assert face(e).state == "running" and face(e).text == "09:00"
    again = engine(state=json.loads(json.dumps(e.saved[-1])))
    again.t[0] = T0 + 120
    assert face(again).text == "08:00"
    do(again, "clock", value="stop")
    again.t[0] = T0 + 500
    assert face(again).state == "stopped" and face(again).text == "08:00"
    do(again, "clock", value="07:30")
    assert face(again).text == "07:30"
    do(again, "undo")
    assert face(again).text == "08:00"
    do(again, "clock", value="reset")
    assert face(again).state == "ready"
    refused(again, "clock", None, "soon")
    refused(engine("volleyball"), "clock")


def test_count_down_stops_at_zero_and_sounds_the_horn_once():
    e = engine(horn=True)
    rung = []
    e.add_listener(rung.append)
    do(e, "clock", value="start")
    assert e.next_end("hall") == 600
    e.t[0] = T0 + 601
    e.tick("hall")
    e.tick("hall")
    assert face(e).state == "ended" and face(e).text == "00:00" and len(rung) == 1 and rung[0].bell
    refused(e, "clock", None, "start")
    up = engine("football", horn=True)
    up.add_listener(rung.append)
    do(up, "clock", value="start")
    up.t[0] = T0 + 46 * 60
    up.tick("hall")
    up.tick("hall")
    assert face(up).state == "running" and face(up).text == "46:00" and len(rung) == 2  # stoppage time goes on
    assert up.next_end("hall") is None
    do(up, "clock", value="stop")
    do(up, "clock", value="start")  # an injury in stoppage time: no second horn
    assert up.next_end("hall") is None
    up.tick("hall")
    assert len(rung) == 2


def test_scoring_undo_and_the_last_entry():
    e = engine()
    do(e, "set", "away", "North End")
    do(e, "clock", value="start")
    e.t[0] = T0 + 319
    do(e, "inc", "away_score", 2)
    assert entry(e) == "+2  North End  at 04:41"
    do(e, "inc", "home_fouls")
    assert entry(e) == "Foul  Home"
    do(e, "undo")
    assert val(e, "home_fouls") is None and val(e, "away_score") == 2


def test_next_period_keeps_the_points_and_starts_fouls_and_clock_again():
    e = engine()
    do(e, "inc", "home_score", 3)
    do(e, "inc", "home_fouls")
    do(e, "clock", value="start")
    refused(e, "next_period")  # the clock runs
    e.t[0] = T0 + 100
    do(e, "clock", value="stop")
    do(e, "next_period")
    assert val(e, "period") == 2 and val(e, "home_score") == 3 and val(e, "home_fouls") is None
    assert val(e, "history") == [["3", "0"]] and face(e).state == "ready"
    do(e, "inc", "away_score", 2)
    assert S.results(e.get(KEY).score, e.values(e.get(KEY))) == [(1, 3, 0, False), (2, 0, 2, True)]
    do(e, "undo")
    do(e, "undo")
    assert val(e, "period") is None and val(e, "history") == [] and val(e, "home_fouls") == 1
    assert face(e).state == "stopped" and face(e).text == "08:20"


def test_sets_rally_serve_and_the_end_of_a_match():
    e = engine("volleyball", best_of=3)
    do(e, "inc", "home_score")
    assert val(e, "serving") == "home" and entry(e) == "+1  Home  1 : 0"
    do(e, "inc", "away_score")
    assert val(e, "serving") == "away"
    refused(e, "next_period")  # level
    do(e, "inc", "away_score")
    do(e, "next_period")
    assert val(e, "away_sets") == 1 and val(e, "home_score") is None and val(e, "period") == 2
    do(e, "inc", "away_score")
    do(e, "next_period")
    r = e.get(KEY).score
    assert S.winner(r, e.values(e.get(KEY))) == "away" and val(e, "away_score") == 1  # the last set stays up
    assert not e.match_running("hall")
    refused(e, "next_period")
    do(e, "undo")
    assert val(e, "away_sets") == 1 and not S.winner(r, e.values(e.get(KEY)))


def test_reset_keeps_the_names_and_is_one_step():
    e = engine()
    do(e, "set", "home", "Riverside")
    do(e, "set", "home_colour", "blue")
    do(e, "inc", "home_score", 2)
    do(e, "clock", value="start")
    do(e, "reset")
    assert val(e, "home") == "Riverside" and val(e, "home_colour") == "blue" and val(e, "home_score") is None
    assert face(e).state == "ready"
    do(e, "undo")
    assert val(e, "home_score") == 2 and face(e).state == "running"
    for i in ("clock", "next_period"):
        plain = B.BoardEngine(lambda: T0)
        plain.configure("t", B.parse_defs("t", {"boards": [{"id": "m"}], "fields": [{"board": "m", "id": "x"}]}))
        with pytest.raises(B.BoardError):
            plain.command("t/m", i)


def test_what_holds_a_page():
    e = engine()
    assert not e.match_running("hall")
    do(e, "set", "home", "Riverside")
    assert not e.match_running("hall")  # a name is no match
    do(e, "clock", value="start")
    assert e.match_running("hall") and e.match_running("hall", "court") and not e.match_running("hall", "x")
    do(e, "inc", "home_score")
    do(e, "clock", value="stop")
    e.t[0] = T0 + 600
    assert e.match_running("hall")  # a time-out
    e.t[0] = T0 + S.HOLD_S + 1
    assert not e.match_running("hall")  # forgotten
    do(e, "reset")
    assert not e.match_running("hall")


def test_widgets():
    e = engine()
    for k, v in (("home", "Riverside"), ("away", "North End"), ("home_score", 58), ("away_score", 61), ("period", 3),
                 ("history", [["21", "18"], ["19", "24"]]), ("home_fouls", 3)):
        do(e, "set", k, v)
    view = view_of(P.build_snapshot("hall", e), now=T0)
    for name in ("score", "line"):
        check_golden(f"board_{name}", P.BoardPlugin.widgets[name](), view)

    small = render(P.BoardPlugin.widgets["score"](), view, 40, 8, XTERM)
    assert "Riverside" in small and "North End" in small and "Quarter 3   10:00  ready" in small, small


def test_a_long_line_cuts_the_names_and_never_the_score():
    e = engine()
    for k, v in (("home", "Meadow Rovers Athletic"), ("away", "Old Mill Wanderers"), ("home_score", 101),
                 ("away_score", 99), ("period", 3)):
        do(e, "set", k, v)
    do(e, "clock", value="start")
    do(e, "clock", value="stop")
    line = render(P.BoardPlugin.widgets["line"](), view_of(P.build_snapshot("hall", e), now=T0), 40, 1, XTERM)
    assert "101 : 99" in line and "Meadow" in line and "Old" in line, line
