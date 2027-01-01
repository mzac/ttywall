"""A school day on the wall (#822): the keys of the page choose another plan for today and undo it."""
from __future__ import annotations

from tests.render.gfx import schoolday_data as D
from tests.transport.test_keys import Rig
from ttywall.core import boards as B
from ttywall.core import schoolday as S
from ttywall.plugins.schoolday import SchoolDayPlugin


def rig(clock, mode="operate", page=None):
    r = Rig.__new__(Rig)
    page = page or {"graphics": {"scene": "schoolday", "source": "school"}}
    over = dict(plugins=[{"id": "nas", "type": "clock"}, {"id": "school", "type": "schoolday", **D.OPTIONS}],
                pages={"now": page, "p2": {"boxes": [{"widget": "nas.problems", "at": [0, 0, 12, 12]}]}},
                dashboards={"main": {"pages": ["now", "p2"]}})
    eng = B.BoardEngine(clock)
    B.install(eng)
    tt = S.build(D.OPTIONS)
    eng.configure("school", [S.board_def("school", tt, "UTC")])
    Rig.__init__(r, clock, {"mode": mode}, **over)
    r.store.register_source("school", 30, SchoolDayPlugin.widgets)
    r.eng = eng
    r.ctl.boards = eng
    r.store.publish("school", SchoolDayPlugin().snapshot(eng, eng.defs("school")[0], tt, clock()))
    r.pass_()
    return r


def plan(r):
    d = r.eng.defs("school")[0]
    return r.eng.value(d, d.field_def("plan"))


def test_school_day_keys(clock):
    for page in (None, {"boxes": [{"widget": "school.day", "at": [0, 0, 12, 12]}]}):
        r = rig(clock, page=page)
        assert {"v", "u"} <= set(r.sent_keys)
        seen = []
        for _ in range(4):                  # every plan, no school, and back to the timetable
            r.key("v")
            seen.append(plan(r))
        assert seen == ["normal day", "Short day", "No school", None]
        r.key("u")
        assert plan(r) == "No school"
        assert any(a[1] == "board_set" for a in r.audit)


def test_arrows_still_change_the_page_and_navigate_mode_cannot_operate(clock):
    r = rig(clock)
    r.key("right")
    assert r.v.page == "p2" and "v" not in r.v.keys.sent
    nav = rig(clock, "navigate")
    assert "v" not in nav.sent_keys
    nav.key("v")
    assert plan(nav) is None
