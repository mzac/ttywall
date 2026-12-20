"""calendar plugin: CalDAV and Home Assistant calendar kinds against fake servers (synthetic events only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.caldav import PASSWORD, TOKEN, USER, FakeCalDav, FakeHaCalendar
from tests.plugins.harness import Harness, render, view_of
from ttywall.plugin_api import AuthError
from ttywall.plugins._caldav import ALLOWED_METHODS, caldav_objects, ha_events
from ttywall.plugins._ical import NotCalendar
from ttywall.plugins.base import validate_options
from ttywall.plugins.calendar_ics import CalendarPlugin
from ttywall.render.term import LINUX

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
async def dav():
    f = FakeCalDav()
    await f.start()
    yield f
    await f.stop()


@pytest.fixture
async def ha():
    f = FakeHaCalendar()
    await f.start()
    yield f
    await f.stop()


async def run(config, secrets):
    h = Harness(CalendarPlugin(now=lambda: NOW), config, secrets=secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def dav_secrets(dav, **kw):
    return {"url": dav.calendar, "username": USER, "password": PASSWORD, **kw}


async def test_caldav_events_and_recurrence(dav):
    snap = await run({"kind": "caldav", "days": 3}, dav_secrets(dav))
    t = [i.title for i in snap.items]
    assert "Dentist" in t and "Board games" in t and t.count("Daily") == 2  # the 19th at 08:00 is over
    assert snap.facts["next_title"] == "Dentist"


async def test_caldav_is_read_only_and_sends_a_time_range(dav, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await run({"kind": "caldav"}, dav_secrets(dav))
    assert dav.requests and {m for m, _ in dav.requests} <= {"REPORT"} and not dav.violations
    assert {"REPORT", "PROPFIND", "GET"} == set(ALLOWED_METHODS)
    body = dav.bodies[0].decode()
    assert "calendar-query" in body and 'time-range start="20261219T000000Z" end="20261226T000000Z"' in body
    assert PASSWORD not in repr(snap) and PASSWORD not in "".join(r.getMessage() for r in caplog.records)


async def test_caldav_wrong_password_and_errors(dav):
    with pytest.raises(AuthError) as e:
        await run({"kind": "caldav"}, dav_secrets(dav, password="nope"))
    assert PASSWORD not in str(e.value) and "nope" not in str(e.value)
    dav.status = 500
    with pytest.raises(ConnectionError):
        await run({"kind": "caldav"}, dav_secrets(dav))
    dav.status = 207
    dav.raw = b"<html>login</html>"
    with pytest.raises(ValueError):
        await run({"kind": "caldav"}, dav_secrets(dav))


async def test_caldav_one_bad_object_is_skipped(dav):
    dav.objects = [*dav.objects, "not a calendar"]
    snap = await run({"kind": "caldav"}, dav_secrets(dav))
    assert snap.facts["skipped"] == 1 and "Dentist" in [i.title for i in snap.items]


def test_caldav_refuses_entities_and_garbage():
    for bad in (b'<!DOCTYPE x [<!ENTITY a "b">]><d:multistatus xmlns:d="DAV:"/>', b"<x/>", b"nope"):
        with pytest.raises(NotCalendar):
            caldav_objects(bad)


async def test_caldav_two_calendars_and_busy(dav):
    snap = await run({"kind": "caldav", "calendars": [{"name": "Home", "busy_only": True}]},
                     dav_secrets(dav, url2=dav.calendar))
    assert snap.facts["feeds"] == 2 and "Busy" in [i.title for i in snap.items]


async def test_ha_calendar_events(ha):
    cfg = {"kind": "homeassistant", "ha_url": ha.url, "entity": "calendar.family", "timezone": "Europe/Berlin"}
    snap = await run(cfg, {"token": TOKEN})
    t = {i.title: i for i in snap.items}
    assert set(t) == {"Piano", "Trash day"} and snap.facts["skipped"] == 1
    assert t["Trash day"].labels["allday"] == "1"
    assert t["Piano"].labels["start"] == str(int(datetime(2026, 12, 19, 16, tzinfo=timezone.utc).timestamp()))
    assert {m for m, _ in ha.requests} == {"GET"} and ha.requests[0][1].startswith("/api/calendars/calendar.family?start=")
    w = CalendarPlugin.widgets["agenda"]({})
    assert "Piano" in render(w, view_of(snap, now=NOW), 50, 10, LINUX)


async def test_ha_errors_and_token_not_leaked(ha):
    cfg = {"kind": "homeassistant", "ha_url": ha.url, "entity": "calendar.family"}
    with pytest.raises(AuthError) as e:
        await run(cfg, {"token": "wrong"})
    assert "wrong" not in str(e.value)
    with pytest.raises(ConnectionError):
        await run({**cfg, "entity": "calendar.other"}, {"token": TOKEN})
    ha.status = 500
    with pytest.raises(ConnectionError):
        await run(cfg, {"token": TOKEN})
    snap_ok = ha_events([], datetime.now(timezone.utc), datetime.now(timezone.utc), timezone.utc)
    assert snap_ok == ([], 0)
    with pytest.raises(ValueError):
        ha_events({"x": 1}, datetime.now(timezone.utc), datetime.now(timezone.utc), timezone.utc)


async def test_ha_two_entities(ha):
    cfg = {"kind": "homeassistant", "ha_url": ha.url, "entity": "calendar.family",
           "calendars": [{"entity": "calendar.family", "name": "Again", "busy_only": True}]}
    snap = await run(cfg, {"token": TOKEN})
    assert snap.facts["feeds"] == 2 and "Busy" in [i.title for i in snap.items]


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(CalendarPlugin.config_schema)
    validate_options(CalendarPlugin, {"id": "c", "type": "calendar", "kind": "caldav"})
    validate_options(CalendarPlugin, {"id": "c", "type": "calendar", "kind": "homeassistant",
                                      "ha_url": "http://ha.example.net:8123", "entity": "calendar.family"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(CalendarPlugin, {"id": "c", "type": "calendar", "kind": "google"})
    ok = {"kind": "homeassistant", "ha_url": "http://ha.example.net:8123", "entity": "calendar.family"}
    CalendarPlugin.check_config(ok)
    for bad in ({**ok, "entity": "sensor.x"}, {**ok, "ha_url": ""}, {**ok, "calendars": [{}]}):
        with pytest.raises(ValueError):
            CalendarPlugin.check_config(bad)
    assert {"username", "password", "token"} <= set(CalendarPlugin.secrets)


def test_caldav_object_cap_is_reported():
    from ttywall.plugins._caldav import MAX_OBJECTS
    one = "<d:response><c:calendar-data>BEGIN:VCALENDAR</c:calendar-data></d:response>"
    xml = ('<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">' + one * (MAX_OBJECTS + 1)
           + "</d:multistatus>").encode()
    objs, cut = caldav_objects(xml)
    assert len(objs) == MAX_OBJECTS and cut
    assert caldav_objects(xml.replace(one.encode(), b"", 1))[1] is False


async def test_ha_supervisor_proxy(ha, monkeypatch):
    cfg = {"kind": "homeassistant", "supervisor": True, "entity": "calendar.family"}
    CalendarPlugin.check_config(cfg)  # no ha_url needed
    monkeypatch.delenv("TTYWALL_HA_SUPERVISOR_PROXY", raising=False)
    with pytest.raises(AuthError, match="homeassistant_via_supervisor"):
        await run(cfg, {})
    # app option on: the Supervisor token authenticates, the REST API is reached under <supervisor>/core
    monkeypatch.setenv("TTYWALL_HA_SUPERVISOR_PROXY", "1")
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    monkeypatch.setenv("TTYWALL_HA_SUPERVISOR_URL", ha.url + "/x")
    ha.prefix = "/x/core"
    snap = await run(cfg, {})
    assert "Piano" in [i.title for i in snap.items]
