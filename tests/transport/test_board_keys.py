"""Boards on the display's keyboard (#812): the opened box picks a field and changes it, in operate mode only."""
from __future__ import annotations

from tests.transport.test_keys import Rig
from ttywall.core import boards as B
from ttywall.core import keyboard as K
from ttywall.plugins import board as P

OPTIONS = {"boards": [{"id": "match"}],
           "fields": [{"board": "match", "id": "home", "label": "Home"}, {"board": "match", "id": "away", "label": "Guests"},
                      {"board": "match", "id": "ready", "label": "Ready", "type": "list"}]}


def rig(clock, mode, widget="sb.fields"):
    r = Rig.__new__(Rig)
    over = dict(plugins=[{"id": "nas", "type": "clock"}, {"id": "sb", "type": "board", **OPTIONS}],
                pages={"p1": {"boxes": [{"widget": widget, "at": [0, 0, 12, 12]}]}}, dashboards={"main": {"pages": ["p1"]}})
    eng = B.BoardEngine(clock)
    B.install(eng)
    eng.configure("sb", B.parse_defs("sb", OPTIONS))
    Rig.__init__(r, clock, {"mode": mode}, **over)
    r.store.register_source("sb", 30, P.BoardPlugin.widgets)
    r.eng = eng
    r.ctl.boards = eng
    r.publish = lambda: r.store.publish("sb", P.build_snapshot("sb", eng))
    r.publish()
    r.pass_()
    return r


def value(r, field):
    d = r.eng.get("sb/match")
    return r.eng.value(d, d.field_def(field))


def test_operate_mode_changes_and_undoes(clock):
    r = rig(clock, "operate")
    assert {"+", "-", "u"} <= set(r.sent_keys)
    r.key("tab", "enter")
    assert r.v.keys.overlay.kind == K.BOX and "> Home" in r.screen_text()
    r.key("+", "+", "-")
    assert value(r, "home") == 1 and "> Home    1" in r.screen_text()
    r.key("down", "+")
    assert value(r, "away") == 1 and value(r, "home") == 1
    assert ("display desk-1 keyboard", "board_inc", "sb/match away = 1 (keyboard)") in r.audit
    r.key("u")
    assert value(r, "away") is None
    r.key("esc")
    assert r.v.keys.overlay is None


def test_list_rows_are_removed(clock):
    r = rig(clock, "operate", "sb.list")
    for n in ("47", "48", "49"):
        r.eng.command("sb/match", "add", "ready", n)
    r.publish()
    r.pass_()
    r.key("tab", "enter", "down", "down")
    assert "> 48" in r.screen_text()
    r.key("-")
    assert value(r, "ready") == [["47"], ["49"]]
    r.key("u")
    assert value(r, "ready") == [["47"], ["48"], ["49"]]


def test_navigate_mode_changes_nothing(clock):
    r = rig(clock, "navigate")
    assert "u" not in r.sent_keys
    r.key("tab", "enter")
    for k in ("+", "-", "u"):
        r.reg.keyboard.on_key(r.v, k)
    assert value(r, "home") is None and "cannot change boards" in r.screen_text()


def test_other_widgets_of_a_board_source_have_no_board_keys(clock):
    """A ``value`` box names no field the keys could mean: + must not change the first one."""
    r = rig(clock, "operate")
    assert r.reg.keyboard._board_box(r.v, 0) is not None
    for m in r.v.marks:
        m.widget = "value"
    assert r.reg.keyboard._board_box(r.v, 0) is None
