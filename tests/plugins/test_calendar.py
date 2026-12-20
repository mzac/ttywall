"""calendar plugin against a fake ICS feed (synthetic events only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.ics import ICS, TOKEN, FakeIcs
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._ical import NotCalendar
from ttywall.plugins.base import validate_options
from ttywall.plugins.calendar_ics import CalendarPlugin, countdown, feed_url
from ttywall.render.term import LINUX

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc).timestamp()  # a Saturday


@pytest.fixture
async def ics():
    f = FakeIcs()
    await f.start()
    yield f
    await f.stop()


async def poll(ics, plugin=None, secret=None, **config):
    h = Harness(plugin or CalendarPlugin(now=lambda: NOW), config, secrets={"url": secret or ics.feed})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def titles(snap):
    return [i.title for i in snap.items]


def test_schema_and_secrets():
    jsonschema.Draft202012Validator.check_schema(CalendarPlugin.config_schema)
    validate_options(CalendarPlugin, {"id": "c", "type": "calendar", "timezone": "Europe/Berlin", "days": 14,
                                      "busy_only": True, "keywords": ["maintenance"], "interval": "10m"})
    for bad in ({"id": "c", "type": "calendar", "days": 0}, {"id": "c", "type": "calendar", "color": "pink"},
                {"id": "c", "type": "calendar", "url": "https://example.com/x.ics"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(CalendarPlugin, bad)
    assert list(CalendarPlugin.secrets)[0] == "url"
    with pytest.raises(ValueError):
        CalendarPlugin.check_config({}, interval=10)


def test_feed_url():
    assert feed_url("webcal://calendar.example.com/a.ics") == "https://calendar.example.com/a.ics"
    for bad in ("", "file:///etc/passwd", "ftp://example.com/a.ics", "calendar.example.com"):
        with pytest.raises(ValueError) as e:
            feed_url(bad)
        assert bad not in str(e.value) or not bad


def test_countdown():
    assert [countdown(s) for s in (10, 300, 3600, 7500, 90000, 86400)] == ["now", "5 min", "1h", "2h 05m", "1d 1h", "1d"]


async def test_events_recurrence_exdate_override_allday_and_filters(ics):
    snap = await poll(ics, timezone="Europe/Berlin", days=10)
    t = titles(snap)
    assert "Already finished" not in t and "Cancelled meeting" not in t and "Far away" not in t
    assert t.count("Team standup") == 4  # weekdays 23, 24, 25, 28: the 21st moved, the 22nd is an EXDATE, the window ends on the 29th
    assert "Team standup (moved)" in t
    standups = [i for i in snap.items if i.title == "Team standup"]
    starts = {datetime.fromtimestamp(int(i.labels["start"]), timezone.utc).strftime("%m-%d %H:%M") for i in standups}
    assert "12-22 08:00" not in starts and "12-21 08:00" not in starts  # EXDATE and the moved occurrence (CET = UTC+1)
    assert "12-23 08:00" in starts
    brk = next(i for i in snap.items if i.title == "Winter break")
    assert brk.labels["allday"] == "1" and "all day" in brk.detail
    assert datetime.fromtimestamp(int(brk.labels["end"]) - int(brk.labels["start"]), timezone.utc).day == 4  # 3 days
    assert all(i.severity is Severity.OK for i in snap.items)  # nothing is a problem by default
    assert snap.facts["events"] == len(snap.items) and snap.facts["next_title"] == "Network maintenance window"


async def test_untrusted_text_is_printable(ics):
    snap = await poll(ics)
    dinner = next(i for i in snap.items if i.title.startswith("Dinner"))
    assert dinner.title.isprintable() and "\x1b" not in dinner.title and "\n" not in dinner.title


async def test_busy_only_hides_titles_but_keywords_still_match(ics):
    snap = await poll(ics, busy_only=True, keywords=["Maintenance"])
    assert set(titles(snap)) == {"Busy"}
    info = [i for i in snap.items if i.severity is Severity.INFO]
    assert len(info) == 1 and info[0].labels["start"] == str(int(datetime(2026, 12, 19, 14, tzinfo=timezone.utc).timestamp()))
    assert "maintenance" not in repr(snap).lower() and "standup" not in repr(snap).lower()


async def test_keyword_is_info_not_a_problem(ics):
    snap = await poll(ics, keywords=["maintenance"])
    assert {i.title: i.severity for i in snap.items}["Network maintenance window"] is Severity.INFO


async def test_max_events_and_days(ics):
    assert len((await poll(ics, max_events=2)).items) == 2
    short = await poll(ics, days=1)
    assert "Winter break" not in titles(short)


async def test_wrong_credentials_and_errors(ics):
    ics.status_override = 403
    with pytest.raises(AuthError):
        await poll(ics)
    ics.status_override = 500
    with pytest.raises(ConnectionError):
        await poll(ics)
    ics.status_override = None
    with pytest.raises(ConnectionError):
        await poll(ics, secret=f"{ics.url}/cal/wrong/basic.ics")  # 404: revoked address


async def test_malformed_answers(ics):
    for body in ("<html>login</html>", "BEGIN:VCALENDAR\r\nBEGIN:VEVEN"):
        ics.body = body
        with pytest.raises(ValueError):
            await poll(ics)


async def test_unreachable_does_not_leak_the_url():
    h = Harness(CalendarPlugin(now=lambda: NOW), {}, secrets={"url": f"http://127.0.0.1:9/{TOKEN}.ics"})
    try:
        with pytest.raises(ConnectionError) as e:
            await h.plugin.poll(h.ctx)
        assert TOKEN not in str(e.value) and "127.0.0.1" not in str(e.value)
    finally:
        await h.sessions.close()


async def test_read_only_and_secret_never_in_output(ics, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(ics)
    assert ics.requests and all(m == "GET" for m, _ in ics.requests) and not ics.violations
    assert TOKEN not in repr(snap) and TOKEN not in "".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access"))


async def test_run_loop_publishes(ics):
    h = Harness(CalendarPlugin(now=lambda: NOW), {"timezone": "UTC"}, secrets={"url": ics.feed}, interval=60)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert h.last.facts["events"] > 0
    finally:
        await h.stop()


async def test_widget_golden_frames(ics):
    snap = await poll(ics, timezone="Europe/Berlin", days=10, keywords=["maintenance"], name="Team")
    v = view_of(snap, now=NOW)
    check_golden("calendar_agenda", CalendarPlugin.widgets["agenda"]({}), v)
    check_golden("calendar_today", CalendarPlugin.widgets["today"]({}), v)
    check_golden("calendar_next", CalendarPlugin.widgets["next"]({}), v)


async def test_next_counts_from_view_time_and_running_event(ics):
    snap = await poll(ics, timezone="UTC")
    start = int(datetime(2026, 12, 19, 14, tzinfo=timezone.utc).timestamp())
    w = CalendarPlugin.widgets["next"]({})
    assert "Next in 1h 30m" in render(w, view_of(snap, now=start - 5400), 40, 8, LINUX)
    assert "Now ends in 1h 30m" in render(w, view_of(snap, now=start + 1800), 40, 8, LINUX)


async def test_empty_and_tiny_sizes(ics):
    ics.body = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
    snap = await poll(ics)
    assert not snap.items
    for name in ("agenda", "today", "next"):
        assert "no upcoming" in render(CalendarPlugin.widgets[name]({}), view_of(snap, now=NOW), 40, 8, LINUX) \
            or "nothing" in render(CalendarPlugin.widgets[name]({}), view_of(snap, now=NOW), 40, 8, LINUX)
    ics.body = ICS
    full = await poll(ics)
    for name in ("agenda", "today", "next"):
        for w, h in ((40, 8), (20, 1), (10, 2)):
            render(CalendarPlugin.widgets[name]({}), view_of(full, now=NOW), w, h, LINUX)


async def test_keyword_info_appears_and_clears(ics):
    assert any(i.severity is Severity.INFO for i in (await poll(ics, keywords=["maintenance"])).items)
    ics.body = ICS.replace("Network maintenance window", "Network update window")  # the problem clears
    assert not any(i.severity is Severity.INFO for i in (await poll(ics, keywords=["maintenance"])).items)


async def test_allday_ended_yesterday_is_left_out_today_is_kept(ics):
    extra = ("BEGIN:VEVENT\r\nUID:y1@example.com\r\nDTSTART;VALUE=DATE:20261218\r\nDTEND;VALUE=DATE:20261219\r\n"
             "SUMMARY:Yesterday trip\r\nEND:VEVENT\r\n"
             "BEGIN:VEVENT\r\nUID:t1@example.com\r\nDTSTART;VALUE=DATE:20261219\r\nDTEND;VALUE=DATE:20261220\r\n"
             "SUMMARY:Office closed\r\nEND:VEVENT\r\nEND:VCALENDAR")
    ics.body = ICS.replace("END:VCALENDAR", extra)
    snap = await poll(ics, timezone="UTC")
    assert "Yesterday trip" not in titles(snap) and "Office closed" in titles(snap)


async def test_next_shows_the_calendar_name(ics):
    snap = await poll(ics, timezone="UTC", name="Team")
    assert "Team" in render(CalendarPlugin.widgets["next"]({}), view_of(snap, now=NOW), 40, 8, LINUX)


async def test_agenda_says_more_when_cut_at_any_height(ics):
    snap = await poll(ics, timezone="UTC", days=10)
    last = sorted(snap.items, key=lambda i: int(i.labels["start"]))[-1].title
    w = CalendarPlugin.widgets["agenda"]({})
    for h in range(2, 30):
        out = render(w, view_of(snap, now=NOW), 40, h, LINUX)
        assert last in out or "more" in out, h  # a cut list always says so, also when a day heading is last


# ---- several calendars, last good feed, bounded expansion (#523) ------------------------------------------------------

def _ev(uid, title, start, end):
    return (f"BEGIN:VEVENT\r\nUID:{uid}@example.com\r\nDTSTAMP:20261201T000000Z\r\nDTSTART:{start}\r\nDTEND:{end}\r\n"
            f"SUMMARY:{title}\r\nEND:VEVENT\r\n")


def _cal(*events):
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//example//t//EN\r\n" + "".join(events) + "END:VCALENDAR\r\n"


WORK = _cal(_ev("w1", "Sprint review", "20261219T130000Z", "20261219T140000Z"))
HOME = _cal(_ev("h1", "Dentist", "20261219T150000Z", "20261219T153000Z"),
            _ev("h2", "Dinner", "20261219T120500Z", "20261219T130000Z"))


async def multi(ics, plugin, snaps=None, **config):
    h = Harness(plugin, config, secrets={"url": ics.feed_named("work"), "url2": ics.feed_named("home")})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_several_calendars():
    cfg = {"id": "c", "type": "calendar", "calendars": [{"name": "Home", "color": "green", "busy_only": True}],
           "stale_after": 2}
    validate_options(CalendarPlugin, cfg)
    assert list(CalendarPlugin.secrets)[:6] == ["url", "url2", "url3", "url4", "url5", "url6"]
    for bad in ({"calendars": [{"url": "https://example.com/x.ics"}]}, {"calendars": [{}] * 6}, {"stale_after": 0}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(CalendarPlugin, {"id": "c", "type": "calendar", **bad})


async def test_two_calendars_merge_with_own_name_colour_and_busy(ics):
    ics.by_name = {"work": WORK, "home": HOME}
    snap = await multi(ics, CalendarPlugin(now=lambda: NOW), name="Work", color="blue",
                       calendars=[{"name": "Home", "color": "green", "busy_only": True}])
    assert [i.title for i in snap.items] == ["Busy", "Sprint review", "Busy"]  # merged by start; Dinner is running
    assert [i.labels["calendar"] for i in snap.items] == ["Home", "Work", "Home"]
    assert [i.labels["color"] for i in snap.items] == ["2", "9", "2"]
    assert len({i.key for i in snap.items}) == 3
    assert "dentist" not in repr(snap).lower() and "dinner" not in repr(snap).lower()
    assert snap.facts["feeds"] == 2 and snap.facts["events"] == 3 and snap.facts["feeds_failing"] == 0
    v = view_of(snap, now=NOW)
    assert "Sprint review" in render(CalendarPlugin.widgets["agenda"]({}), v, 40, 8, LINUX)
    check_golden("calendar_agenda_multi", CalendarPlugin.widgets["agenda"]({}), v)


async def test_a_failed_feed_keeps_its_last_good_events_then_goes_stale(ics):
    ics.by_name = {"work": WORK, "home": HOME}
    plugin = CalendarPlugin(now=lambda: NOW)
    h = Harness(plugin, {"calendars": [{"name": "Home"}], "stale_after": 2},
                secrets={"url": ics.feed_named("work"), "url2": ics.feed_named("home")})
    try:
        ok = await plugin.poll(h.ctx)
        assert len(ok.items) == 3
        ics.by_name["home"] = 500
        one = await plugin.poll(h.ctx)  # first failure: the last good events stay, not marked
        assert [i.title for i in one.items] == [i.title for i in ok.items]
        assert not any(i.labels.get("stale") for i in one.items) and one.facts["feeds_failing"] == 1
        two = await plugin.poll(h.ctx)  # second in a row: marked stale
        stale = [i for i in two.items if i.labels.get("stale")]
        assert {i.title for i in stale} == {"Dentist", "Dinner"} and two.facts["feeds_stale"] == 1
        assert "~ Dentist" in render(CalendarPlugin.widgets["agenda"]({}), view_of(two, now=NOW), 40, 8, LINUX)
        ics.by_name["home"] = HOME  # recovers: fresh again
        back = await plugin.poll(h.ctx)
        assert not any(i.labels.get("stale") for i in back.items) and back.facts["feeds_failing"] == 0
    finally:
        await h.sessions.close()


async def test_every_feed_down_fails_the_source(ics):
    ics.by_name = {"work": 500, "home": 500}
    with pytest.raises(ConnectionError):  # nothing was ever read
        await multi(ics, CalendarPlugin(now=lambda: NOW), calendars=[{}])
    ics.by_name = {"work": WORK, "home": 403}
    plugin = CalendarPlugin(now=lambda: NOW)
    h = Harness(plugin, {"calendars": [{}], "stale_after": 1}, secrets={"url": ics.feed_named("work"), "url2": ics.feed_named("home")})
    try:
        snap = await plugin.poll(h.ctx)  # one feed is down, the other works: the source stays up
        assert [i.title for i in snap.items] == ["Sprint review"] and snap.facts["feeds_failing"] == 1
        ics.by_name = {"work": 500, "home": 403}  # both down after good data and past stale_after: the source fails
        with pytest.raises((ConnectionError, AuthError)):
            await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_missing_second_address_is_a_configuration_error(ics):
    h = Harness(CalendarPlugin(now=lambda: NOW), {"calendars": [{}]}, secrets={"url": ics.feed})
    try:
        with pytest.raises(Exception, match="url2"):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_single_feed_keeps_its_item_keys(ics):
    snap = await poll(ics)
    import re
    assert all(re.fullmatch(r"event/[0-9a-f]{12}/\d+(/\d+)?", i.key) for i in snap.items)


def test_runaway_recurrence_is_cut_while_expanding():
    from ttywall.plugins._ical import parse
    from datetime import timedelta
    text = _cal("BEGIN:VEVENT\r\nUID:r@example.com\r\nDTSTAMP:20261201T000000Z\r\nDTSTART:20261201T000000Z\r\n"
                "DTEND:20261201T000001Z\r\nRRULE:FREQ=SECONDLY\r\nSUMMARY:Spam\r\nEND:VEVENT\r\n")
    start = datetime(2026, 12, 19, tzinfo=timezone.utc)
    import time
    t0 = time.monotonic()
    evs, skipped, cut = parse(text.encode(), start, start + timedelta(days=60), timezone.utc, limit=500)
    assert cut and len(evs) <= 500 and time.monotonic() - t0 < 5
    evs, _, cut = parse(WORK.encode(), start, start + timedelta(days=7), timezone.utc)
    assert not cut and len(evs) == 1


def test_rule_with_a_long_history_is_dropped_before_expanding():
    # the expansion walks from DTSTART: a SECONDLY rule that began years ago would cost minutes, whatever the window
    from ttywall.plugins._ical import parse
    from datetime import timedelta
    import time
    text = _cal("BEGIN:VEVENT\r\nUID:r@example.com\r\nDTSTAMP:20200101T000000Z\r\nDTSTART:20200101T000000Z\r\n"
                "DTEND:20200101T000001Z\r\nRRULE:FREQ=SECONDLY\r\nSUMMARY:Spam\r\nEND:VEVENT\r\n"
                + _ev("w1", "Sprint review", "20261219T130000Z", "20261219T140000Z"))
    start = datetime(2026, 12, 19, tzinfo=timezone.utc)
    t0 = time.monotonic()
    evs, skipped, cut = parse(text.encode(), start, start + timedelta(days=7), timezone.utc)
    assert time.monotonic() - t0 < 5
    assert [e.title for e in evs] == ["Sprint review"] and skipped == 1 and cut
    daily = _cal("BEGIN:VEVENT\r\nUID:d@example.com\r\nDTSTAMP:19000101T000000Z\r\nDTSTART:19000101T080000Z\r\n"
                 "DTEND:19000101T081500Z\r\nRRULE:FREQ=DAILY\r\nSUMMARY:Daily\r\nEND:VEVENT\r\n")
    evs, skipped, cut = parse(daily.encode(), start, start + timedelta(days=7), timezone.utc)
    assert len(evs) == 7 and not skipped and not cut  # an old daily rule is ordinary


async def test_test_names_the_calendar_that_fails(ics):
    ics.by_name = {"work": WORK, "home": 404}
    h = Harness(CalendarPlugin(now=lambda: NOW), {"calendars": [{"name": "Home"}]},
                secrets={"url": ics.feed_named("work"), "url2": ics.feed_named("home")})
    try:
        with pytest.raises(ConnectionError, match="calendar 2: .*404") as e:
            await h.plugin.test(h.ctx)
        assert TOKEN not in str(e.value)
        ics.by_name["home"] = HOME
        assert "2 calendar(s), 3 events" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_kept_events_belong_to_the_address_they_came_from(ics):
    ics.by_name = {"work": WORK, "home": HOME, "other": 500}
    plugin = CalendarPlugin(now=lambda: NOW)
    cfg = {"calendars": [{"name": "Home"}]}
    h = Harness(plugin, cfg, secrets={"url": ics.feed_named("work"), "url2": ics.feed_named("home")})
    try:
        assert len((await plugin.poll(h.ctx)).items) == 3
    finally:
        await h.sessions.close()
    h = Harness(plugin, cfg, secrets={"url": ics.feed_named("work"), "url2": ics.feed_named("other")})
    try:  # the 2nd address changed and the new one fails: Home's events are not shown under it
        snap = await plugin.poll(h.ctx)
        assert [i.title for i in snap.items] == ["Sprint review"] and snap.facts["feeds_failing"] == 1
    finally:
        await h.sessions.close()
