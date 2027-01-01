"""A counter on the wall (#818): the keys of the page type a number and act on it."""
from __future__ import annotations

from tests.transport.test_keys import Rig
from ttywall.core import boards as B
from ttywall.plugins import board as P

OPTIONS = {"boards": [{"id": "counter", "kind": "counter"}]}


def rig(clock, mode="operate", page=None):
    r = Rig.__new__(Rig)
    page = page or {"graphics": {"scene": "counter", "source": "shop"}}
    over = dict(plugins=[{"id": "nas", "type": "clock"}, {"id": "shop", "type": "board", **OPTIONS}],
                pages={"now": page, "p2": {"boxes": [{"widget": "nas.problems", "at": [0, 0, 12, 12]}]}},
                dashboards={"main": {"pages": ["now", "p2"]}})
    eng = B.BoardEngine(clock)
    B.install(eng)
    eng.configure("shop", B.parse_defs("shop", OPTIONS))
    Rig.__init__(r, clock, {"mode": mode}, **over)
    r.store.register_source("shop", 30, P.BoardPlugin.widgets)
    r.eng = eng
    r.ctl.boards = eng
    r.store.publish("shop", P.build_snapshot("shop", eng))
    r.pass_()
    return r


def nums(r, field):
    d = r.eng.get("shop/counter")
    return [x[0] for x in r.eng.value(d, d.field_def(field))]


def test_counter_keys(clock):
    for page in (None, {"boxes": [{"widget": "shop.numbers", "at": [0, 0, 12, 12]}]}):
        r = rig(clock, page=page)
        assert {"1", "0", "enter", "o", "c", "u", "r"} <= set(r.sent_keys)
        r.key("o", "o", "4", "7", "o")
        assert nums(r, "preparing") == ["1", "2", "47"]
        r.key("enter")                                   # the one waiting longest
        r.key("4", "7", "enter")
        assert nums(r, "preparing") == ["2"] and nums(r, "ready") == ["1", "47"]
        r.key("c")
        assert nums(r, "ready") == ["47"]
        r.key("u")
        assert nums(r, "ready") == ["1", "47"]
        r.key("r")
        assert nums(r, "ready")                          # the first press only asks
        r.key("r")
        assert nums(r, "ready") == [] and nums(r, "preparing") == []
        assert any(a[1] == "board_reset" for a in r.audit)
        assert any(a[1] == "board_order" and "47" in a[2] for a in r.audit)


def test_a_typed_number_is_forgotten(clock):
    r = rig(clock)
    r.key("9", "esc", "o")
    assert nums(r, "preparing") == ["1"]
    r.key("8")
    clock.advance(30)
    r.key("o")
    assert nums(r, "preparing") == ["1", "2"]


def test_arrows_still_change_the_page_and_navigate_mode_cannot_operate(clock):
    r = rig(clock)
    r.key("right")
    assert r.v.page == "p2" and "o" not in r.v.keys.sent
    nav = rig(clock, "navigate")
    assert "o" not in nav.sent_keys
    nav.key("o")
    assert nums(nav, "preparing") == []
