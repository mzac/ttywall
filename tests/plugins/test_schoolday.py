"""schoolday plugin (#822): the timetable, weeks, holidays, clock changes, today's override with undo, the bell, the
holiday calendar (a fake server) and the two widgets. An invented school. The source raises no problems, so there is
none that appears or clears."""
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import jsonschema
import pytest

from tests.plugins.fakes.schoolday import TOKEN, FakeHolidays
from tests.plugins.harness import Harness, check_golden, render
from tests.render.gfx import schoolday_data as D
from ttywall.core import boards as B
from ttywall.core import schoolday as S
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError
from ttywall.plugins.base import validate_options
from ttywall.plugins.schoolday import DayWidget, NowWidget, SchoolDayPlugin
from ttywall.render import schooldaymodel as M
from ttywall.render.term import LINUX_BLOCKS


@pytest.fixture(autouse=True)
def engine():
    B.install(None)
    yield
    B.install(None)


@pytest.fixture
async def fake():
    f = FakeHolidays()
    await f.start()
    yield f
    await f.stop()


def day(name: str = "", **kw):
    view, now, _ = D.case(name) if name else (D.view(**kw), kw.get("now", D.NOW), None)
    return M.day_of(view, now)


def test_options_and_what_is_refused():
    jsonschema.Draft202012Validator.check_schema(SchoolDayPlugin.config_schema)
    validate_options(SchoolDayPlugin, {"id": "s", "type": "schoolday", "timezone": "Europe/London", **D.OPTIONS})
    assert S.check_options(D.OPTIONS) is None
    for bad, path in (({"periods": [{"start": "9:00", "end": "8:00", "label": "x"}]}, "periods"),
                      ({"periods": [{"start": "25:00", "end": "26:00", "label": "x"}]}, "periods"),
                      ({"weekdays": [{"days": "someday"}]}, "weekdays"),
                      ({"weekdays": [{"days": "mon", "week": "C"}]}, "weekdays"),
                      ({"weekdays": [{"days": "mon", "week": "A"}]}, "week_start"),
                      ({"holidays": [{"from": "2027-02-19", "to": "2027-02-15"}]}, "holidays"),
                      ({"holidays": [{"from": "next week"}]}, "holidays"),
                      ({"plans": [{"id": "a", "label": "No school"}]}, "plans"),
                      ({"plans": [{"id": "a"}, {"id": "A"}]}, "plans"),
                      ({"week_start": "soon"}, "week_start")):
        assert SchoolDayPlugin.check_config(bad)[0][0] == path, bad


def test_the_day_of_the_mockup():
    d = day()
    assert (d.phase, d.week, d.plan) == (M.LESSON, "B", "normal day")
    assert d.row.now.title == "Period 3" and d.row.next.title == "Period 4" and d.then.title == "Lunch"
    assert d.count_text == ("12", "minutes")
    assert M.marked(d, d.slots[-1]) and M.tag(d) == "Assembly"


def test_breaks_the_last_minutes_and_outside_school():
    assert day("break").phase == M.BREAK
    assert day("lastfive").count_text == ("4:12", "minutes")
    early, close = day("before"), day("justbefore")
    assert early.phase == M.BEFORE and early.count_to is None and close.count_text == ("12", "minutes")
    after = day("after")
    assert after.phase == M.AFTER and after.next_day.date == date(2026, 11, 11)
    weekend = day("weekend")
    assert weekend.phase == M.CLOSED and f"{weekend.next_day.date:%A}" == "Monday"
    holiday = day("holiday")
    assert holiday.holiday == "Winter holiday" and holiday.next_day.date == date(2027, 1, 4)
    assert M.holiday_line(holiday) == "Holiday until Sunday 3 January"
    assert day("empty").phase == M.EMPTY


def test_between_two_periods():
    options = {"periods": [{"start": "09:00", "end": "09:50", "label": "Period 1"},
                           {"start": "09:55", "end": "10:45", "label": "Period 2"}]}
    d = day(now=D.at(11, 10, 9, 52), options=options)
    assert d.phase == M.GAP and d.count_text == ("3:00", "minutes") and M.headline(d) == "Between periods"


def test_weeks_weekdays_and_the_facts_across_midnight():
    options = {**D.OPTIONS, "weekdays": [{"days": "mon-fri", "plan": "normal"},
                                         {"days": "tue", "plan": "short", "week": "B"}]}
    tt = S.build(options)
    assert [tt.week_of(date(2026, 11, n)) for n in (2, 9, 16)] == ["A", "B", "A"]
    assert tt.plan_for(date(2026, 11, 10)) == "short" and tt.plan_for(date(2026, 11, 17)) == "normal"
    assert tt.plan_for(date(2026, 11, 14)) == ""
    # facts of 10 November read on the 11th: tomorrow's plan, and no notice of yesterday
    view = D.view()
    d = M.day_of(view, D.at(11, 11, 9, 0))
    assert d.date == date(2026, 11, 11) and d.row.now.title == "Period 1" and not d.notice
    assert M.day_of(view, D.at(11, 13, 9, 0)) is None


def test_bells_keep_their_wall_clock_time_over_a_clock_change():
    tz = ZoneInfo("Europe/London")
    tt = S.build({"periods": [{"start": "08:40", "end": "09:30", "label": "Period 1"}]})
    for d, hour in ((date(2027, 3, 26), 8), (date(2027, 3, 29), 7)):       # the clocks go forward on the 28th
        start = S.day(tt, d, tz)["periods"][0][0]
        assert datetime.fromtimestamp(start, timezone.utc).hour == hour
        assert datetime.fromtimestamp(start, tz).strftime("%H:%M") == "08:40"


def test_override_ends_at_midnight_and_can_be_undone():
    eng, clock, tt = D.engine()
    d = eng.defs("school")[0]
    assert d.field_def("plan").choices == ("normal day", "Short day", "No school")
    D.do(eng, "set", "Short day")
    D.do(eng, "set", "Fire drill at 11", "notice")
    assert D.view_of(eng, tt).facts["today"]["plan"] == "Short day"
    clock[0] = D.at(11, 11, 0, 0, 1)
    assert eng.values(d)["plan"] is None and eng.values(d)["notice"] == ""
    assert D.view_of(eng, tt, clock[0]).facts["today"]["override"] is False
    D.do(eng, "set", "New day", "notice")           # yesterday's plan does not come back with it
    assert eng.values(d)["plan"] is None and eng.values(d)["notice"] == "New day"
    D.do(eng, "undo", field=None)
    assert eng.values(d)["notice"] == "" and eng.values(d)["plan"] is None
    D.do(eng, "set", "No school")
    assert D.view_of(eng, tt, clock[0]).facts["today"]["periods"] == []
    D.do(eng, "undo", field=None)
    assert D.view_of(eng, tt, clock[0]).facts["today"]["periods"]


def test_a_plan_for_today_holds_on_a_holiday():
    d = day(now=D.at(12, 22, 9, 0), plan="Short day")
    assert d.override and d.plan == "Short day" and d.row.now.title == "Registration" and not d.holiday


def test_pasted_rows_replace_a_plan_and_reset_keeps_them():
    eng, _clock, _tt = D.engine()
    text = "Start,End,Label\n9:00,10:00,Maths club\nsoon,later,x\n10:00,9:00,y\n"
    out = eng.import_rows("school/today", "timetable", text, dry_run=False, by="t", origin="t")
    assert out["read"] == 1 and len(out["notes"]) == 3 and "time of day" in out["notes"][1]
    d = eng.defs("school")[0]
    assert eng.value(d, d.field_def("timetable")) == [["09:00", "10:00", "Maths club", "lesson", ""]]
    tt = S.build(D.OPTIONS, eng.value(d, d.field_def("timetable")))
    assert [p.label for p in tt.plans["normal"]] == ["Maths club"] and len(tt.plans["short"]) == 6
    D.do(eng, "set", "Short day")
    eng.command("school/today", "reset", by="t", origin="t")
    assert eng.values(d)["plan"] is None and eng.values(d)["timetable"]


async def test_run_publishes_and_follows_the_board():
    h = Harness(SchoolDayPlugin(now=lambda: D.NOW), D.OPTIONS)
    B.install(B.BoardEngine(lambda: D.NOW))
    h.start()
    await h.until(lambda: h.snaps)
    assert h.last.facts["today"]["plan"] == "normal day" and not h.last.items
    eng = B.engine()
    eng.command("t1/today", "set", "plan", "Short day", by="t", origin="t")
    await h.until(lambda: h.last.facts["today"]["plan"] == "Short day")
    eng.import_rows("t1/today", "timetable", "9:00,10:00,Exam,lesson,Exam day\n", dry_run=False, by="t", origin="t")
    await h.until(lambda: "Exam day" in eng.defs("t1")[0].field_def("plan").choices)
    await h.stop()
    assert eng.defs("t1") == []


async def test_the_bell_rings_at_a_boundary_only_when_asked():
    for bell, rung in ((True, 1), (False, 0)):
        clock = [D.at(11, 10, 11, 44, 59)]
        B.install(B.BoardEngine(lambda: clock[0]))
        events: list = []
        B.engine().add_listener(events.append)
        h = Harness(SchoolDayPlugin(now=lambda: clock[0]), {**D.OPTIONS, "bell": bell}, interval=0.05)
        h.start()
        await h.until(lambda: h.snaps)
        assert events == []
        clock[0] = D.at(11, 10, 11, 45)
        n = len(h.snaps)
        await h.until(lambda: len(h.snaps) > n + 2)
        assert len(events) == rung
        await h.stop()


def harness(fake, secrets=None):
    return Harness(SchoolDayPlugin(now=lambda: D.NOW), D.OPTIONS,
                   secrets={"holidays_url": fake.feed_url} if secrets is None else secrets, interval=0.05)


async def test_holiday_calendar(fake):
    h = harness(fake)
    h.start()
    await h.until(lambda: h.snaps)
    today = h.last.facts["today"]
    assert (today["holiday"], today["holiday_until"], today["periods"]) == ("Autumn break", "2026-11-10", [])
    assert h.last.facts["next"]["date"] == "2026-11-11"
    assert "Autumn break" not in str(h.last.facts["next"]) and "Parents" not in str(h.last.facts)
    assert "1 holiday(s)" in await h.plugin.test(h.ctx)
    assert fake.violations == []
    await h.stop()


@pytest.mark.parametrize("status,error", [(401, AuthError), (500, ConnectionError)])
async def test_a_refused_or_broken_calendar_keeps_the_timetable(fake, caplog, status, error):
    """Wrong credentials and a server that fails: the source goes on and says so; Test raises. Nothing leaks."""
    caplog.set_level(logging.DEBUG, "ttywall")
    fake.status = status
    h = harness(fake)
    h.start()
    await h.until(lambda: h.snaps)
    assert h.last.facts["holidays_failed"] and h.last.facts["today"]["periods"]
    with pytest.raises(error) as e:
        await h.plugin.test(h.ctx)
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text and TOKEN not in str(h.last.facts)
    await h.stop()


async def test_unreachable_and_malformed_calendar(fake, caplog):
    caplog.set_level(logging.DEBUG, "ttywall")
    fake.body = "<html>sign in</html>"
    h = harness(fake)
    with pytest.raises(ValueError):
        await h.plugin.test(h.ctx)
    await h.sessions.close()
    h = harness(fake, secrets={"holidays_url": f"http://127.0.0.1:1/{TOKEN}.ics"})
    with pytest.raises(ConnectionError) as e:
        await h.plugin.test(h.ctx)
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text
    await h.sessions.close()


def test_widgets_say_why_there_is_nothing():
    view = D.view(state=SourceState.STALE)
    assert "stale" in render(NowWidget(), view, 60, 12, LINUX_BLOCKS)
    assert "No timetable yet" in render(NowWidget(), D.case("empty")[0], 60, 10, LINUX_BLOCKS)


@pytest.mark.parametrize("widget,name", [(NowWidget, "schoolday_now"), (DayWidget, "schoolday_day")])
def test_golden(widget, name):
    check_golden(name, widget(), D.view())


def test_a_narrow_box_keeps_the_name_and_drops_the_week():
    view = D.view(now=D.at(11, 10, 11, 42))
    view = replace(view, facts={**view.facts, "time_format": "12h"})
    top = render(NowWidget(), view, 40, 8, LINUX_BLOCKS).splitlines()[0]
    assert top.startswith("Period 3 ") and "10:55 AM" in top and "Week B" in top
    today = view.facts["today"]
    rows = [[*p[:2], "Independent study", p[3]] for p in today["periods"]]
    view = replace(view, facts={**view.facts, "today": {**today, "periods": rows}})
    top = render(NowWidget(), view, 40, 8, LINUX_BLOCKS).splitlines()[0]
    assert top.startswith("Independent study") and "Week" not in top
    assert day("lastfive").count_short == "4:12" and day().count_short == "12 min"


async def test_test_names_a_plan_without_periods():
    h = Harness(SchoolDayPlugin(now=lambda: D.NOW), {**D.OPTIONS, "weekdays": [{"days": "mon", "plan": "shrot"}]})
    assert "no periods in the source for shrot" in await h.plugin.test(h.ctx)
    await h.sessions.close()
