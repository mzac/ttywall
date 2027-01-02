"""Due dates on the wall (#993): the opened box marks a date done with ``d`` and undoes it with ``u``."""
from __future__ import annotations

from tests.render.gfx import duedates_data as D
from tests.transport.test_keys import Rig
from ttywall.core import boards as B
from ttywall.plugin_api import Snapshot
from ttywall.plugins.due_dates import DueDatesPlugin


def rig(clock, mode="operate"):
    r = Rig.__new__(Rig)
    over = dict(plugins=[{"id": "due", "type": "due_dates", **D.OPTIONS}],
                pages={"now": {"boxes": [{"widget": "due.list", "at": [0, 0, 12, 12]}]}},
                dashboards={"main": {"pages": ["now"]}})
    eng, _ = D.engine()
    eng.clock = clock
    B.install(eng)
    Rig.__init__(r, clock, {"mode": mode}, **over)
    r.store.register_source("due", 60, DueDatesPlugin.widgets)
    r.eng = eng
    r.ctl.boards = eng
    view = D.view(eng=eng, now=clock())
    r.store.publish("due", Snapshot(items=view.items, facts=view.facts))
    r.pass_()
    return r


def done_marks(r):
    return r.eng.clock_state(r.eng.defs("due")[0]).get("done") or {}


def test_due_keys(clock):
    r = rig(clock)
    rows = r.eng.due_rows(r.eng.defs("due")[0])
    r.key("d")
    assert not done_marks(r)            # outside the box "d" does nothing to the dates
    r.key("tab")
    r.key("enter")
    assert r.v.keys.overlay.kind == "box"
    assert "DUE DATES" in r.screen_text() and "> 2027-03-08" in r.screen_text()
    r.key("down")
    assert "> 2027-03-15" in r.screen_text()
    r.key("d")
    assert list(done_marks(r)) == [rows[1]["id"]]
    assert any(a[1] == "board_done" for a in r.audit)
    r.key("u")
    assert not done_marks(r)


def test_a_repeating_key_marks_one_date(clock):
    """A held or doubled ``d`` is one "done", and the mark stays on its row (not on the next one due)."""
    r = rig(clock)
    first, second = [x["id"] for x in r.eng.due_rows(r.eng.defs("due")[0])][:2]
    r.key("tab")
    r.key("enter")
    r.key("d")
    after = dict(done_marks(r))
    assert list(after) == [first]
    for _ in range(4):
        clock.advance(0.3)
        r.key("d")
    assert done_marks(r) == after
    clock.advance(1.5)
    r.key("d")                          # meant: still the same row, a week further
    assert list(done_marks(r)) == [first] and done_marks(r) != after
    r.key("down")
    r.key("up")
    r.key("u")
    assert done_marks(r) == after and second not in done_marks(r)


def test_navigate_mode_cannot_mark(clock):
    r = rig(clock, "navigate")
    r.key("tab")
    r.key("enter")
    r.key("d")
    assert not done_marks(r)
