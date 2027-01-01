"""A scoreboard on the wall (#813): the keys of the page, and a running match that keeps it."""
from __future__ import annotations

from tests.transport.test_keys import Rig
from ttywall.core import boards as B
from ttywall.core import keyboard as K
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.plugins import board as P

OPTIONS = {"boards": [{"id": "court", "kind": "scoreboard", "sport": "basketball"}]}


def rig(clock, mode="operate", page=None, **board):
    r = Rig.__new__(Rig)
    opts = {"boards": [{**OPTIONS["boards"][0], **board}]}
    page = page or {"graphics": {"scene": "scoreboard", "source": "hall"}}
    over = dict(plugins=[{"id": "nas", "type": "clock"}, {"id": "hall", "type": "board", **opts}],
                pages={"match": page, "p2": {"boxes": [{"widget": "nas.problems", "at": [0, 0, 12, 12]}]}},
                dashboards={"main": {"pages": ["match", "p2"], "every": 10}})
    eng = B.BoardEngine(clock)
    B.install(eng)
    eng.configure("hall", B.parse_defs("hall", opts))
    Rig.__init__(r, clock, {"mode": mode}, **over)
    r.store.register_source("hall", 30, P.BoardPlugin.widgets)
    r.eng = eng
    r.ctl.boards = eng
    r.publish = lambda: r.store.publish("hall", P.build_snapshot("hall", eng))
    r.publish()
    r.pass_()
    return r


def value(r, field):
    d = r.eng.get("hall/court")
    return r.eng.value(d, d.field_def(field))


def test_score_keys(clock):
    r = rig(clock)
    assert {"1", "8", "0", "f", "g", "t", "y", "u", "r", "space"} <= set(r.sent_keys)
    r.key("3", "1", "9", "space", "f", "t", "g")
    assert value(r, "home_score") == 4 and value(r, "away_score") == 2
    assert value(r, "home_fouls") == 1 and value(r, "away_fouls") == 1 and value(r, "home_timeouts") == 1
    assert r.eng.clock_state(r.eng.get("hall/court"))["state"] == "running"
    r.key("u")
    assert value(r, "away_fouls") is None
    r.key("4", "space")
    assert value(r, "home_score") == 3
    r.key("p")
    assert value(r, "period") == 2
    r.key("r")
    assert value(r, "home_score") == 3  # the first press only asks
    r.key("r")
    assert value(r, "home_score") is None
    assert any(a[1] == "board_reset" for a in r.audit)


def test_arrows_still_change_the_page_and_navigate_mode_cannot_score(clock):
    r = rig(clock)
    r.key("right")
    assert r.v.page == "p2" and "f" not in r.v.keys.sent
    nav = rig(clock, "navigate")
    assert "f" not in nav.sent_keys
    nav.key("3")
    assert value(nav, "home_score") is None


def _crit(r):
    r.store.publish("nas", Snapshot(items=(Item("x", "disk failed", Severity.CRIT),)))
    r.pass_()


def test_a_running_match_keeps_its_page(clock):
    for hold in (True, False):
        r = rig(clock, "off", page={"graphics": {"scene": "scoreboard", "source": "hall", "hold": hold}})
        r.eng.command("hall/court", "clock", value="start")
        r.publish()
        _crit(r)
        seen = set()
        for _ in range(4):
            clock.advance(11)
            r.pass_()
            seen.add(r.v.page)
        assert (seen == {"match"}) is hold, (hold, seen)


def test_a_match_that_is_not_on_rotates(clock):
    r = rig(clock, "off")
    clock.advance(11)
    r.pass_()
    assert r.v.page == "p2"


def test_a_score_box_holds_too(clock):
    r = rig(clock, "off", page={"boxes": [{"widget": "hall.score", "at": [0, 0, 12, 12]}]})
    r.eng.command("hall/court", "inc", "home_score")
    clock.advance(11)
    r.pass_()
    assert r.v.page == "match"


def test_key_table():
    assert set(K.SCORE_KEYS.values()) <= set(K._NEEDS)


def test_the_footer_names_the_keys_of_the_match(clock, monkeypatch):
    r = rig(clock)
    monkeypatch.setattr(r.reg.keyboard, "picture", lambda v: "clock")  # a source page as pixels
    r.key("1")
    for graphics in (False, True):
        hints = r.reg.keyboard.footer(r.v, clock(), graphics=graphics)[0]
        said = {h[0]: h[1] for h in hints}
        assert said.get("Space") == "clock" and said.get("U") == "undo", said
