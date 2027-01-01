"""A household on the wall (#825): the keys mark a turn done, swap it, hide the names and undo."""
from __future__ import annotations

from tests.render.gfx import household_data as D
from tests.transport.test_keys import Rig
from ttywall.core import boards as B
from ttywall.plugin_api import Snapshot
from ttywall.plugins.household import HouseholdPlugin


def rig(clock, mode="operate"):
    r = Rig.__new__(Rig)
    over = dict(plugins=[{"id": "nas", "type": "clock"}, {"id": "home", "type": "household", **D.OPTIONS}],
                pages={"now": {"graphics": {"scene": "household", "source": "home"}},
                       "p2": {"boxes": [{"widget": "nas.problems", "at": [0, 0, 12, 12]}]}},
                dashboards={"main": {"pages": ["now", "p2"]}})
    eng, _ = D.engine()
    eng.clock = clock
    B.install(eng)
    Rig.__init__(r, clock, {"mode": mode}, **over)
    r.store.register_source("home", 30, HouseholdPlugin.widgets)
    r.eng = eng
    r.ctl.boards = eng
    view = D.view_of(eng, now=clock())
    r.store.publish("home", Snapshot(items=view.items, facts=view.facts))
    r.pass_()
    return r


def test_household_keys(clock):
    r = rig(clock)
    d = r.eng.defs("home")[0]
    assert {"1", "w", "v", "u"} <= set(r.sent_keys)
    r.key("1")
    assert r.eng.turns(d)[0]["done"]
    first = r.eng.turns(d)[1]["who"]
    r.key("w")
    r.key("2")
    assert r.eng.turns(d)[1]["who"] != first
    r.key("v")
    assert r.eng.privacy(d) == "hidden"
    r.key("u")                          # takes the swap back, not the hiding
    assert r.eng.privacy(d) == "hidden"
    r.key("v")
    assert r.eng.privacy(d) == "names" and r.eng.turns(d)[1]["who"] == first
    assert any(a[1] == "board_done" for a in r.audit)
    r.key("right")
    assert r.v.page == "p2" and "w" not in r.v.keys.sent


def test_navigate_mode_cannot_operate(clock):
    r = rig(clock, "navigate")
    assert "w" not in r.sent_keys
    r.key("v")
    assert r.eng.privacy(r.eng.defs("home")[0]) == "names"
