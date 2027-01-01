"""household plugin (#825): bins, the rota with done and swap, dinners, the calendar feeds (a fake server), the widgets,
and privacy: a hidden name is in no fact, item, board row or drawn box. An invented family."""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.household import TOKEN, FakeFeeds
from tests.plugins.harness import Harness, check_golden, render
from tests.render.gfx import household_data as D
from ttywall.core import boards as B
from ttywall.core import household as H
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.household import (BinsWidget, DinnerWidget, EventsWidget, HouseholdPlugin, TurnsWidget,
                                       board_def)
from ttywall.render import householdmodel as M
from ttywall.render.term import LINUX_BLOCKS

WIDGETS = (BinsWidget, TurnsWidget, DinnerWidget, EventsWidget)
NAMES = re.compile(r"\b(Leo|Nora|Sam|Maya|Grandma)\b", re.I)


@pytest.fixture(autouse=True)
def engine():
    B.install(None)
    yield
    B.install(None)


@pytest.fixture
async def fake():
    f = FakeFeeds()
    await f.start()
    yield f
    await f.stop()


def at(day: int, h: int = 12, m: int = 0) -> float:
    return datetime(2026, 11, day, h, m, tzinfo=timezone.utc).timestamp()


def test_options_and_what_is_refused():
    jsonschema.Draft202012Validator.check_schema(HouseholdPlugin.config_schema)
    validate_options(HouseholdPlugin, {"id": "h", "type": "household", **D.OPTIONS})
    assert H.check_options(D.OPTIONS) is None
    for bad, path in (({"bins": [{"keyword": " ", "name": "x"}]}, "bins"),
                      ({"turns": [{"task": "a", "people": " , "}]}, "turns"),
                      ({"turns": [{"task": "a", "people": "x", "start": "monday"}]}, "turns"),
                      ({"turns": [{"task": "a", "people": "x"}, {"task": "A", "people": "y"}]}, "turns"),
                      ({"dates": [{"date": "soon"}]}, "dates"),
                      ({"evening": "25:00"}, "evening")):
        assert HouseholdPlugin.check_config(bad)[0][0] == path, bad


def test_the_rota_advances_swaps_and_is_marked_done():
    eng, clock = D.engine()
    d = eng.defs("home")[0]

    def who():
        return [t["who"] for t in eng.turns(d)]

    assert who() == ["Leo", "Nora", "Sam", "Nora"]
    assert D.do(eng, "done", "1")["changed"] and eng.turns(d)[0]["done"]
    D.do(eng, "done", "dishwasher")             # again: not done
    assert not eng.turns(d)[0]["done"]
    D.do(eng, "done", 1)
    D.do(eng, "swap", "Dishwasher")
    assert who()[0] == "Nora" and eng.turns(d)[0]["swapped"]
    clock[0] = at(12)
    assert who()[0] == "Leo" and not eng.turns(d)[0]["done"]        # the swapped partner, and a new day
    clock[0] = at(13)
    assert who()[0] == "Sam"
    clock[0] = at(16)                           # Monday: the weekly turn moves
    assert who()[2] == "Leo"
    D.do(eng, "undo")
    with pytest.raises(B.BoardError):
        D.do(eng, "done", "9")


def test_swaps_on_successive_days_add_up_and_can_be_taken_back():
    eng, clock = D.engine()
    d = eng.defs("home")[0]

    def now():
        t = eng.turns(d)[0]
        return t["who"], t["swapped"]

    assert now() == ("Leo", False)
    D.do(eng, "swap", 1)
    assert now() == ("Nora", True)
    clock[0] = at(12)
    assert now() == ("Leo", False)              # nothing to swap back today
    D.do(eng, "swap", 1)
    assert now() == ("Sam", True)
    clock[0] = at(13)
    assert now() == ("Leo", False)              # let off twice, not for good
    clock[0] = at(12)
    D.do(eng, "swap", 1)                        # back: yesterday's swap stays
    assert now() == ("Leo", False)
    clock[0] = at(14)
    assert now() == ("Leo", False)              # the fourth day of three people
    D.do(eng, "swap", 1)
    assert eng.clock_state(d)["swap"] == {"Dishwasher": [3]}


def test_bins_tonight_this_morning_and_later():
    facts = D.view().facts
    for now, days, bins in ((at(11, 8), 1, ["Blue bin"]), (at(11, 23), 1, ["Blue bin"]), (at(12, 8), 0, ["Blue bin"]),
                            (at(12, 9), 7, ["Green bin"])):
        c = M.next_collection(facts, now)
        assert (c.days, [b["name"] for b in c.bins]) == (days, bins), now
    assert [b["name"] for b in M.next_collection(facts, at(25)).bins] == ["Blue bin", "Grey bin"]


def test_the_reminder_is_opt_in_and_only_the_evening_before():
    assert not D.view().items
    options = {**D.OPTIONS, "remind": True}
    for now, count in ((at(11, 16, 59), 0), (at(11, 17), 1), (at(12, 8), 0), (at(13, 20), 0)):
        items = D.view(now, options=options).items
        assert len(items) == count, now
        assert not items or (items[0].severity, items[0].title) == (Severity.INFO, "Blue bin out tonight")


def test_the_dinner_list_wins_over_the_feed_and_a_date_over_a_weekday():
    rows = [["wed", "Pasta", "Maya", ""], ["2026-11-11", "Curry", "Sam", "19:00"]]
    assert D.view(rows=rows).facts["dinner"][0]["dish"] == "Curry"
    feeds = {"dinner": D.events((11, "", "Soup"), (12, "", "Rice"))}
    dinner = D.view(rows=[["thu", "Stew", "", ""]], feeds=feeds).facts["dinner"]
    assert [d["dish"] for d in dinner] == ["Soup", "Stew"]
    eng, _ = D.engine(rows=[])
    out = eng.import_rows("home/home", "dinner", "Day,Dish\nFriday,Tacos\nsomeday,x\nsat,\n", dry_run=False,
                          by="t", origin="t")
    assert out["read"] == 1 and "mon .. sun" in out["notes"][1] and "no dish" in out["notes"][2]


def test_events_marked_as_somebodys():
    assert H.tagged("Swimming (Nora)", ["Nora"]) == ("Swimming", ["Nora"])
    assert H.tagged("Nora: dentist", ["Nora"]) == ("dentist", ["Nora"])
    assert H.tagged("Football, away match, Leo", ["Leo"]) == ("Football, away match", ["Leo"])
    assert H.tagged("Lunch with Nora", ["Nora"]) == ("Lunch with Nora", [])
    assert H.initials("Nora", ["Nora", "Noah"]) == "Nor" and H.initials("Leo", ["Leo", "Sam"]) == "L"
    assert H.initials("Leonard", ["Leo", "Leonard"]) == "Le"


def test_an_event_of_next_week_is_not_this_weeks_weekday():
    view = D.view(feeds={"events": D.events((12, "16:30", "Swimming"), (19, "16:30", "Swimming"))})
    assert [e.day for e in M.home_of(view, D.NOW).events] == ["Thu", "Thu 19"]


def _everything(eng, view) -> str:
    """All that leaves the server about a household: the snapshot, the board row and every widget's text."""
    d = eng.defs("home")[0]
    drawn = "".join(render(w(), view, 80, 24, LINUX_BLOCKS) for w in WIDGETS)
    return json.dumps([dict(view.facts), [i.title + i.detail for i in view.items], eng.row(d)], default=str) + drawn


OPTIONS_WITH_NAMES = {**D.OPTIONS, "remind": True,
                      "turns": D.OPTIONS["turns"] + [{"task": "Walk with Grandma", "people": "Sam"}],
                      "bins": [{**D.OPTIONS["bins"][0], "name": "Leo's blue bin", "contents": "ask Maya"}],
                      "dates": [{"date": "2026-11-23", "name": "Nora's birthday"}]}
NAMED_ROWS = [["wed", "Leo's favourite", "Maya and Sam", "19:15"], ["thu", "Grandma pie", "nora", ""]]


def test_hidden_mode_leaves_no_name_anywhere():
    eng, _ = D.engine(OPTIONS_WITH_NAMES, privacy="hidden", rows=NAMED_ROWS)
    out = _everything(eng, D.view_of(eng, OPTIONS_WITH_NAMES))
    assert not NAMES.search(out), NAMES.search(out)
    assert "Busy" in out and "Marked date" in out and "someone" in out
    assert not any("birthday" in str(x) for x in D.view_of(eng, OPTIONS_WITH_NAMES).facts.values())
    assert all(t["who"] == "" and t["i"] == -1 for t in D.view_of(eng, OPTIONS_WITH_NAMES).facts["turns"])


def test_initials_are_the_default_and_no_name_is_in_them():
    options = {k: v for k, v in OPTIONS_WITH_NAMES.items() if k != "privacy"}
    eng, _ = D.engine(options, rows=NAMED_ROWS)
    view = D.view_of(eng, options)
    out = _everything(eng, view)
    assert view.facts["privacy"] == "initials" and "people" not in view.facts
    assert not NAMES.search(out), NAMES.search(out)
    assert view.facts["dinner"][0]["cooks"][0]["who"] == "M"


def test_privacy_is_not_undone_not_reset_and_a_box_can_only_hide_more():
    eng, _ = D.engine()
    d = eng.defs("home")[0]
    D.do(eng, "done", 1)
    D.do(eng, "set", "hidden", "privacy")
    D.do(eng, "undo")                       # takes "done" back, never the hiding
    assert eng.privacy(d) == "hidden" and not eng.turns(d)[0]["done"]
    D.do(eng, "reset")
    assert eng.privacy(d) == "hidden" and eng.values(d)["dinner"]
    D.do(eng, "clear", field="privacy")
    assert eng.privacy(d) == "names"        # the source's own setting
    view = D.view()
    for w in WIDGETS:
        text = render(w({"privacy": "hidden"}), view, 80, 24, LINUX_BLOCKS)
        assert not NAMES.search(text), text
        assert not NAMES.search(render(w({"privacy": "initials"}), view, 80, 24, LINUX_BLOCKS))
    hidden = D.view(privacy="hidden")
    assert M.home_of(hidden, D.NOW, "names").level == "hidden"


def test_a_row_can_be_removed_as_it_is_shown():
    eng, _ = D.engine(privacy="initials")
    d = eng.defs("home")[0]
    shown = next(f for f in eng.row(d)["fields"] if f["id"] == "dinner")["value"]
    assert shown[0][2] == "M"
    D.do(eng, "remove", shown[0], "dinner")
    assert [r[1] for r in eng.values(d)["dinner"]] == ["Fish fingers and peas"]


def harness(fake, secrets=None, **more):
    return Harness(HouseholdPlugin(now=lambda: D.NOW), {**D.OPTIONS, **more},
                   secrets=fake.secrets() if secrets is None else secrets, interval=0.05)


async def test_run_reads_the_feeds_and_follows_the_board(fake):
    B.install(B.BoardEngine(lambda: D.NOW))
    h = harness(fake)
    h.start()
    await h.until(lambda: h.snaps)
    f = h.last.facts
    assert f["collections"][0] == ["2026-11-12", [0]] and f["dinner"][0]["dish"] == "Soup from the feed"
    assert f["events"][0]["title"] == "Swimming" and f["events"][0]["people"][0]["who"] == "Nora"
    B.engine().command("t1/home", "set", "privacy", "hidden", by="t", origin="t")
    await h.until(lambda: h.last.facts["privacy"] == "hidden")
    assert not NAMES.search(json.dumps(h.last.facts, default=dict))
    assert "2 collection day(s)" in await h.plugin.test(h.ctx)
    assert fake.violations == []
    await h.stop()
    assert B.engine().defs("t1") == []


@pytest.mark.parametrize("status,error", [(401, AuthError), (500, ConnectionError)])
async def test_a_refused_or_broken_feed_is_said_and_nothing_leaks(fake, caplog, status, error):
    """Wrong credentials and a server that fails: the source goes on and says so; Test raises."""
    caplog.set_level(logging.DEBUG, "ttywall")
    B.install(B.BoardEngine(lambda: D.NOW))
    fake.status = status
    h = harness(fake)
    h.start()
    await h.until(lambda: h.snaps)
    assert h.last.facts["failed"]["bins"] == "the bin calendar cannot be read" and h.last.facts["turns"]
    assert "bins" in h.last.facts["unread"] and not h.last.items
    with pytest.raises(error) as e:
        await h.plugin.test(h.ctx)
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text and TOKEN not in str(h.last.facts)
    await h.stop()


async def test_unreachable_and_malformed_feed(fake, caplog):
    caplog.set_level(logging.DEBUG, "ttywall")
    fake.bodies["bins"] = "<html>sign in</html>"
    h = harness(fake)
    with pytest.raises(ValueError):
        await h.plugin.test(h.ctx)
    await h.sessions.close()
    h = harness(fake, secrets={"bins_url": f"http://127.0.0.1:1/{TOKEN}.ics"})
    with pytest.raises(ConnectionError) as e:
        await h.plugin.test(h.ctx)
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text
    await h.sessions.close()


def test_the_reminder_problem_appears_and_clears():
    options = {**D.OPTIONS, "remind": True}
    assert D.view(at(11, 18), options=options).items and not D.view(at(12, 18), options=options).items


def test_widgets_say_why_there_is_nothing():
    assert "stale" in render(TurnsWidget(), D.view(state=SourceState.STALE), 60, 12, LINUX_BLOCKS)
    view = D.view(feeds={"bins": None}, failed={"bins": "the bin calendar cannot be read"})
    text = render(BinsWidget(), view, 60, 10, LINUX_BLOCKS)
    assert "cannot be read" in text and "not read yet" in text


@pytest.mark.parametrize("widget,name", [(BinsWidget, "household_bins"), (TurnsWidget, "household_turns"),
                                         (DinnerWidget, "household_dinner"), (EventsWidget, "household_events")])
def test_golden(widget, name):
    check_golden(name, widget(), D.view())
