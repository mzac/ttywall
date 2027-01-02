"""due_dates plugin (#993): the dates and their repeats, levels, "done" with undo, a lost state, the pasted list, the
widgets. An invented laboratory."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone

import jsonschema
import pytest

from tests.plugins.harness import Harness, check_golden, render
from tests.render.gfx import duedates_data as D
from ttywall.core import boards as B
from ttywall.core import duedates as DD
from ttywall.core.state import SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.due_dates import DueDatesPlugin, ListWidget, NextWidget, board_def
from ttywall.render.term import LINUX_BLOCKS


@pytest.fixture(autouse=True)
def engine():
    B.install(None)
    yield
    B.install(None)


def rows(eng):
    return {r["name"]: r for r in eng.due_rows(eng.defs("due")[0])}


def do(eng, action="done", value=None, **kw):
    return eng.command("due/dates", action, None, value, **kw)


def at(*ymdhm) -> float:
    return datetime(*ymdhm, tzinfo=timezone.utc).timestamp()


def test_options_and_what_is_refused():
    jsonschema.Draft202012Validator.check_schema(DueDatesPlugin.config_schema)
    validate_options(DueDatesPlugin, {"id": "d", "type": "due_dates", **D.OPTIONS})
    assert DD.check_options(D.OPTIONS) is None
    for row, key in (({"name": " ", "date": "2027-01-01"}, "name"), ({"name": "x", "date": "2027-02-29"}, "date"),
                     ({"name": "x", "date": "1.2.2027"}, "date"),
                     ({"name": "x", "date": "2027-01-01", "repeat": "0m"}, "repeat"),
                     ({"name": "x", "date": "2027-01-01", "warn": "soon"}, "warn"),
                     ({"name": "x", "date": "2027-01-01", "crit": "-1"}, "crit")):
        assert DueDatesPlugin.check_config({"items": [row]})[0] == ["items", 0, key], row


@pytest.mark.parametrize("anchor,repeat,days", [
    ("2027-01-31", "monthly", ["2027-02-28", "2027-03-31", "2027-04-30", "2027-05-31"]),
    ("2028-01-29", "monthly", ["2028-02-29", "2028-03-29"]),
    ("2027-01-30", "monthly", ["2027-02-28", "2027-03-30"]),
    ("2028-02-29", "yearly", ["2029-02-28", "2030-02-28", "2031-02-28", "2032-02-29"]),
    ("2027-11-30", "quarterly", ["2028-02-29", "2028-05-30"]),
    ("2027-12-31", "2w", ["2028-01-14", "2028-01-28"]),
    ("2027-02-27", "3d", ["2027-03-02", "2027-03-05"]),
])
def test_repeats_keep_their_day(anchor, repeat, days):
    every, a = DD.parse_repeat(repeat), date.fromisoformat(anchor)
    got, d = [], a
    for _ in days:
        d = DD.next_after(a, every, d)
        got.append(d.isoformat())
    assert got == days


def test_the_end_of_the_calendar_does_not_raise():
    assert DD.next_after(date(2999, 12, 31), (999, "y"), date(9999, 1, 1)) is None


def test_levels():
    assert [DD.level_of(n, 30, 7) for n in (31, 30, 8, 7, 0, -1)] == ["ok", "warn", "warn", "crit", "crit", "crit"]
    assert [DD.level_of(n, None, 7) for n in (30, 8, 7)] == ["ok", "ok", "crit"]
    assert [DD.level_of(n, 30, None) for n in (30, 0, -1)] == ["warn", "warn", "crit"]     # overdue is always red
    assert DD.level_of(0, None, None) == "ok"


def test_days_are_counted_in_the_source_s_time_zone():
    options = {"timezone": "Pacific/Auckland", "items": [{"name": "x", "date": "2027-03-11"}]}
    assert rows(D.engine(options, at(2027, 3, 10, 12))[0])["x"]["days"] == 0     # already the 11th there
    assert rows(D.engine({**options, "timezone": "UTC"}, at(2027, 3, 10, 12))[0])["x"]["days"] == 1


def test_done_moves_a_repeating_row_and_undo_takes_it_back():
    eng, clock = D.engine()
    assert rows(eng)["Eyewash and shower test"]["days"] == -2
    assert do(eng, value="eyewash AND shower test")["changed"]
    r = rows(eng)["Eyewash and shower test"]
    assert (r["due"], r["level"], r["done"]) == ("2027-03-15", "ok", False)
    do(eng, value=r["id"])                                  # early: it counts for the date it was due
    assert rows(eng)["Eyewash and shower test"]["due"] == "2027-03-22"
    do(eng, "undo")
    assert rows(eng)["Eyewash and shower test"]["due"] == "2027-03-15"
    do(eng, "undo")
    assert rows(eng)["Eyewash and shower test"]["due"] == "2027-03-08"


def test_done_very_late_skips_what_was_missed():
    eng, _ = D.engine({"items": [{"name": "Filter", "date": "2026-01-31", "repeat": "monthly"}]})
    do(eng, value="Filter")
    assert rows(eng)["Filter"]["due"] == "2027-03-31"


def test_a_one_off_is_done_once_and_again_undone():
    eng, _ = D.engine()
    do(eng, value="Pipette set to the workshop")
    r = rows(eng)["Pipette set to the workshop"]
    assert r["done"] and r["level"] == "ok" and eng.due_rows(eng.defs("due")[0])[-1]["id"] == r["id"]
    do(eng, value=r["id"])
    assert not rows(eng)["Pipette set to the workshop"]["done"]


def test_unknown_row_and_swap_are_refused():
    eng, _ = D.engine()
    for action, value in (("done", "nothing"), ("done", None), ("swap", "1")):
        with pytest.raises(B.BoardError):
            do(eng, action, value)


def test_a_lost_or_damaged_state_shows_the_original_dates():
    saved = {}
    eng = B.BoardEngine(lambda: D.NOW, save=saved.update)
    eng.configure("due", [board_def("due", D.OPTIONS)])
    do(eng, value="Balance 3 calibration")
    assert rows(eng)["Balance 3 calibration"]["due"] == "2027-09-15"
    kept = json.loads(json.dumps(saved))
    again = B.BoardEngine(lambda: D.NOW, state=kept)
    again.configure("due", [board_def("due", D.OPTIONS)])
    assert rows(again)["Balance 3 calibration"]["due"] == "2027-09-15"
    for state in (None, {"due/dates": {"c": {"done": "no"}}},
                  {"due/dates": {"c": {"done": {rows(eng)["Balance 3 calibration"]["id"]: "soon"}}}}):
        lost = B.BoardEngine(lambda: D.NOW, state=state)
        lost.configure("due", [board_def("due", D.OPTIONS)])
        r = rows(lost)["Balance 3 calibration"]
        assert (r["due"], r["level"]) == ("2027-03-15", "crit")


def test_a_changed_date_is_not_done():
    eng, _ = D.engine()
    do(eng, value="Balance 3 calibration")
    options = {"items": [{"name": "Balance 3 calibration", "date": "2027-03-16", "repeat": "6m"}]}
    eng.configure("due", [board_def("due", options)])
    assert rows(eng)["Balance 3 calibration"]["due"] == "2027-03-16"


def test_the_pasted_list_and_reset():
    eng, _ = D.engine({"warn_days": 10, "items": [{"name": "Typed", "date": "2027-04-01"}]})
    out = eng.import_rows("due/dates", "items", "Name,Date,Repeat,Warn,Critical\n\"Hood, left\",2027-03-20,yearly,,off\n"
                          "Broken,31.12.2027\nCar,2027-08-01\n", dry_run=False)
    assert out["read"] == 2 and any("a date such as" in n for n in out["notes"])
    assert list(rows(eng)) == ["Hood, left", "Typed", "Car"]
    assert rows(eng)["Hood, left"]["level"] == "warn" and rows(eng)["Typed"]["level"] == "ok"
    do(eng, value="Hood, left")
    do(eng, "reset")
    assert rows(eng)["Hood, left"]["due"] == "2027-03-20" and len(rows(eng)) == 3
    do(eng, "undo")
    assert rows(eng)["Hood, left"]["due"] == "2028-03-20"
    with pytest.raises(B.BoardError):
        eng.command("due/dates", "add", "items", ["x", "never"])
    with pytest.raises(B.BoardError):
        eng.command("due/dates", "set", "items", [["x", "2027-01-01"]] * (DD.MAX_ITEMS + 1))


def test_a_full_list_hides_no_row():
    typed = [{"name": f"t{i}", "date": "2027-04-01"} for i in range(DD.MAX_TYPED)]
    eng, _ = D.engine({"items": typed})
    eng.import_rows("due/dates", "items", "\n".join(f"p{i},2027-04-02" for i in range(DD.MAX_ITEMS)), dry_run=False)
    assert len(rows(eng)) == DD.MAX_TYPED + DD.MAX_ITEMS


async def test_the_source_publishes_and_done_resolves():
    h = Harness(DueDatesPlugin(lambda: D.NOW), D.OPTIONS, interval=60)
    B.install(B.BoardEngine(lambda: D.NOW))
    h.start()
    try:
        await h.until(lambda: h.snaps)
        by = {i.title: i for i in h.last.items}
        assert by["Eyewash and shower test"].severity is Severity.CRIT
        assert by["Balance 3 calibration"].severity is Severity.CRIT
        assert by["Fume hood inspection"].severity is Severity.WARN
        assert by["Autoclave service"].severity is Severity.OK
        f = h.last.facts
        assert (f["total"], f["overdue"], f["critical"], f["warning"]) == (6, 1, 2, 1)
        assert (f["next_name"], f["next_days"]) == ("Eyewash and shower test", -2)
        before = len(h.snaps)
        B.engine().command("t1/dates", "done", None, "Eyewash and shower test")
        await h.until(lambda: len(h.snaps) > before)
        after = {i.title: i for i in h.last.items}["Eyewash and shower test"]
        assert after.severity is Severity.OK and after.key != by["Eyewash and shower test"].key
    finally:
        await h.stop()


async def test_nothing_is_fetched():
    class Closed:
        def __call__(self, *a, **k):
            raise AssertionError("due_dates opened a connection")

    h = Harness(DueDatesPlugin(lambda: D.NOW), D.OPTIONS, interval=60)
    h.ctx.http = Closed()
    B.install(B.BoardEngine(lambda: D.NOW))
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert "6 dates" in await DueDatesPlugin().test(h.ctx)
        assert not DueDatesPlugin.secrets
    finally:
        await h.stop()


@pytest.mark.parametrize("widget,name", [(ListWidget, "due_dates_list"), (NextWidget, "due_dates_next")])
def test_golden(widget, name):
    check_golden(name, widget(), D.view())


def test_widgets_say_what_is_wrong():
    for widget in (ListWidget(), NextWidget()):
        assert "no dates yet" in render(widget, D.view({}), 40, 8, LINUX_BLOCKS)
        assert "data is stale" in render(widget, D.view(state=SourceState.STALE), 40, 8, LINUX_BLOCKS)
    text = render(ListWidget(), D.view(), 40, 8, LINUX_BLOCKS)
    assert "CRIT" in text and "Eyewash" in text and "2d late" in text
    assert "2 days overdue" in render(ListWidget(), D.view(), 80, 24, LINUX_BLOCKS)
    assert "overdue" in render(NextWidget(), D.view(), 40, 8, LINUX_BLOCKS)
