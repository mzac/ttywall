"""Timers on the display's keyboard (#105): the box details overlay carries the actions, in operate mode only."""
from __future__ import annotations

from tests.transport.test_keys import Rig
from ttywall.core import keyboard as K
from ttywall.core import timers as T
from ttywall.plugins import timer as P

TIMERS = [{"id": "tea", "label": "Tea", "kind": "timer", "duration": "5m"}]
PAGES = {"p1": {"boxes": [{"widget": "tm.big", "at": [0, 0, 12, 12]}]}}


def rig(clock, mode):
    cfg = {"mode": mode}
    r = Rig.__new__(Rig)
    over = dict(plugins=[{"id": "nas", "type": "clock"}, {"id": "tm", "type": "timer", "timers": TIMERS}], pages=PAGES,
                dashboards={"main": {"pages": ["p1"]}})
    eng = T.TimerEngine(clock)
    T.install(eng)
    eng.configure("tm", T.parse_defs("tm", {"timers": TIMERS}))
    Rig.__init__(r, clock, cfg, **over)
    r.store.register_source("tm", 30, P.TimerPlugin.widgets)
    r.eng = eng
    r.ctl.timers = eng
    r.store.publish("tm", P.build_snapshot("tm", eng))
    r.pass_()
    return r


def open_box(r):
    r.key("tab", "enter")
    assert r.v.keys.overlay is not None and r.v.keys.overlay.kind == K.BOX


def test_operate_mode_starts_pauses_and_cancels(clock):
    r = rig(clock, "operate")
    assert {"s", "c", "p", "+"} <= set(r.sent_keys)
    open_box(r)
    assert "s start" in r.screen_text()
    r.key("s")
    assert r.eng.row(r.eng.get("tm/tea"))["state"] == "running"
    assert ("display desk-1 keyboard", "timer_start", "tm/tea") in r.audit
    assert r.eng.state("tm/tea")["by"].startswith("keyboard")
    r.key("+")
    assert r.eng.row(r.eng.get("tm/tea"))["end"] == r.eng.state("tm/tea")["started"] + 360
    r.key("p")
    assert r.eng.row(r.eng.get("tm/tea"))["state"] == "paused"
    r.key("p")
    assert r.eng.row(r.eng.get("tm/tea"))["state"] == "running"
    r.key("c")
    assert r.eng.row(r.eng.get("tm/tea"))["state"] == "idle"
    r.key("p")                                           # not running: a short message, no crash
    assert r.eng.row(r.eng.get("tm/tea"))["state"] == "idle"


def test_navigate_mode_never_asks_for_or_acts_on_them(clock):
    r = rig(clock, "navigate")
    assert "c" not in r.sent_keys     # (s and p are navigate keys already: sweep, previous page)
    open_box(r)
    r.reg.keyboard.on_key(r.v, "s")
    assert r.eng.row(r.eng.get("tm/tea"))["state"] == "idle"


def test_other_boxes_ignore_the_keys(clock):
    r = Rig(clock, {"mode": "operate"})
    r.key("tab", "enter")
    r.key("s", "c")
    assert r.audit == [] or all("timer" not in a[1] for a in r.audit)
