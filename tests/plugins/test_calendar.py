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
    assert list(CalendarPlugin.secrets) == ["url"]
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
