"""rtl433 plugin against a fake MQTT broker and a fake rtl_433 HTTP server (synthetic events, no real device ids)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.mqtt import FakeMqtt
from tests.plugins.fakes.rtl433_http import FakeRtl433Http
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _weather
from ttywall.plugins.base import validate_options
from ttywall.render.term import LINUX
from ttywall.plugins.rtl433 import ListWidget, Devices, Rtl433Plugin, parse_device, parse_devices

NOW = 1_800_000_000.0
FREEZER = "freezer model=Acme-Thermo id=11 channel=1 warn=temperature_C>-10 crit=temperature_C>-5"
STATION = "garden model=Acme-Weather weather"
LEAK = "cellar model=Acme-Leak id=7"
DOOR = "shed model=Acme-Door open_warn=60"
DEVICES = [FREEZER, STATION, LEAK, DOOR]
EVENTS = [
    {"model": "Acme-Thermo", "id": 11, "channel": 1, "battery_ok": 1, "temperature_C": -18.2, "humidity": 40},
    {"model": "Acme-Weather", "id": 5, "battery_ok": 0, "temperature_C": 12.5, "humidity": 70, "wind_avg_km_h": 9.0,
     "wind_max_km_h": 14.0, "wind_dir_deg": 200, "rain_mm": 100.0, "pressure_hPa": 1011.0, "uvi": 3},
    {"model": "Acme-Leak", "id": 7, "battery_ok": 1, "water": 1},
    {"model": "Toyota", "type": "TPMS", "id": "aa11bb22", "pressure_kPa": 220},
    {"model": "Neighbour-Thermo", "id": 999, "channel": 2, "temperature_C": 20.0},
]


def by_key(snap):
    return {i.key: i for i in snap.items}


def model(clock=lambda: NOW, **kw):
    return Devices(parse_devices(DEVICES), ["TPMS"], clock, **kw)


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(Rtl433Plugin.config_schema)
    validate_options(Rtl433Plugin, {"id": "r", "type": "rtl433", "devices": [FREEZER]})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(Rtl433Plugin, {"id": "r", "type": "rtl433"})
    assert Rtl433Plugin.check_config({"devices": [FREEZER]}) is None
    assert Rtl433Plugin.check_config({"devices": ["x"]})[0] == ["devices"]
    assert Rtl433Plugin.check_config({"devices": [FREEZER], "input": "http"})[0] == ["host"]
    assert Rtl433Plugin.check_config({"devices": [FREEZER], "topic": "a/#/b"})[0] == ["topic"]
    assert Rtl433Plugin.inherits_server_mqtt_when({}) and not Rtl433Plugin.inherits_server_mqtt_when({"input": "http"})


def test_device_lines():
    d = parse_device(FREEZER)
    assert d["name"] == "freezer" and d["id"] == "11" and len(d["limits"]) == 2
    for bad in ("", "model=x", "a", "a model=x bogus=1", "a model=x warn=temp", "a model=x stale=0", "a model=x stale=zz"):
        with pytest.raises(ValueError):
            parse_device(bad)
    with pytest.raises(ValueError):
        parse_devices(["a model=x", "a model=y"])
    for bad in ("'my freezer' model=x", "a/b model=x", "K\u00fcche model=x"):
        with pytest.raises(ValueError):
            parse_device(bad)
    assert parse_device("cellar-2.left model=x")["name"] == "cellar-2.left"


def test_battery_words():
    from ttywall.plugins.rtl433 import battery_low
    assert battery_low({"battery_ok": 0}) and battery_low({"battery": "LOW"}) and battery_low({"battery_ok": "0"})
    assert not battery_low({"battery_ok": 1}) and not battery_low({"battery_ok": 0.4}) and not battery_low({"battery": "OK"})
    assert not battery_low({}) and battery_low({"battery": 0})


def test_only_approved_devices_are_kept():
    m = model()
    for ev in EVENTS:
        m.feed(ev)
    snap = m.snapshot()
    assert set(by_key(snap)) == {"device/freezer", "device/garden", "device/cellar", "device/shed"}
    text = json.dumps([dict(snap.facts), [i.detail for i in snap.items]])
    assert "Neighbour" not in text and "999" not in text and "Toyota" not in text and "aa11bb22" not in text
    assert snap.facts["dropped"] == 1 and snap.facts["ignored"] == 1 and "seen" not in snap.facts


def test_severities():
    m = model()
    for ev in EVENTS:
        m.feed(ev)
    it = by_key(m.snapshot())
    assert it["device/freezer"].severity == Severity.OK
    assert it["device/garden"].severity == Severity.WARN and "battery" in it["device/garden"].detail
    assert it["device/cellar"].severity == Severity.CRIT and "leak" in it["device/cellar"].detail
    m.feed({"model": "Acme-Thermo", "id": 11, "channel": 1, "temperature_C": -7.0})
    assert by_key(m.snapshot())["device/freezer"].severity == Severity.WARN
    m.feed({"model": "Acme-Thermo", "id": 11, "channel": 1, "temperature_C": -2.0})
    assert by_key(m.snapshot())["device/freezer"].severity == Severity.CRIT
    assert m.feed({"model": "Acme-Thermo", "id": 12, "channel": 1, "temperature_C": 50}) is False   # other id


def test_door_open_too_long_and_stale():
    t = [NOW]
    m = model(clock=lambda: t[0])
    m.feed({"model": "Acme-Door", "contact_open": 1})
    assert by_key(m.snapshot())["device/shed"].severity == Severity.INFO
    t[0] += 120
    assert by_key(m.snapshot())["device/shed"].severity == Severity.WARN
    m.feed({"model": "Acme-Door", "contact_open": 0})
    assert by_key(m.snapshot())["device/shed"].severity == Severity.OK
    t[0] += 3600
    it = by_key(m.snapshot())
    assert it["device/shed"].severity == Severity.UNKNOWN and "no message" in it["device/shed"].detail
    assert it["device/garden"].severity == Severity.UNKNOWN      # never heard, past the stale time


def test_weather_contract():
    m = model()
    m.feed(EVENTS[1])
    f = m.snapshot().facts
    assert f["temperature"] == 12.5 and f["temp_unit"] == "C" and f["wind"] == 9.0 and f["wind_gust"] == 14.0
    assert f["wind_unit"] == "km/h" and f["wind_dir"] == 200 and f["pressure_station"] == 1011.0
    assert f["rain_today"] == 0.0 and f["rain_unit"] == "mm" and f["uv"] == 3
    m.feed({**EVENTS[1], "rain_mm": 102.5})
    assert m.snapshot().facts["rain_today"] == 2.5
    assert _weather.check_facts(m.snapshot().facts, Rtl433Plugin.weather_fields) == []


def test_discover_keeps_only_identity():
    m = model(discover=True)
    for ev in EVENTS:
        m.feed(ev)
    seen = m.snapshot().facts["seen"]
    assert seen == [{"model": "Neighbour-Thermo", "id": "999", "channel": "2", "last": NOW, "count": 1}]


async def test_mqtt_input_is_read_only():
    b = FakeMqtt()
    await b.start()
    try:
        h = Harness(Rtl433Plugin(clock=lambda: NOW), {"host": b.host, "port": b.port, "timeout": 2, "devices": DEVICES}, interval=2.0)
        h.start()
        await h.until(lambda: b.subs)
        for ev in EVENTS:
            await b.publish("rtl_433/node1/events", json.dumps(ev))
        await b.publish("rtl_433/node1/events", "not json")
        await h.until(lambda: h.snaps and h.last.facts["dropped"] and "device/cellar" in by_key(h.last) and
                      h.last.facts.get("temperature") == 12.5)
        assert by_key(h.last)["device/cellar"].severity == Severity.CRIT
        assert not b.violations and 3 not in b.packets
        await h.stop()
    finally:
        await b.stop()


async def test_mqtt_auth_failure():
    b = FakeMqtt(user="u")
    await b.start()
    try:
        h = Harness(Rtl433Plugin(), {"host": b.host, "port": b.port, "timeout": 2, "devices": [FREEZER], "username": "u"},
                    {"password": "wrong"})
        with pytest.raises(AuthError):
            await h.plugin.run(h.ctx)
    finally:
        await b.stop()


async def test_http_stream_input():
    srv = FakeRtl433Http([json.dumps(e) for e in EVENTS] + ["data: " + json.dumps(EVENTS[0]), "garbage"])
    url = await srv.start()
    try:
        port = int(url.rsplit(":", 1)[1])
        h = Harness(Rtl433Plugin(clock=lambda: NOW), {"input": "http", "host": "127.0.0.1", "port": port, "devices": DEVICES}, interval=2.0)
        h.start()
        await h.until(lambda: h.snaps and h.last.facts.get("temperature") == 12.5 and "device/cellar" in by_key(h.last))
        assert by_key(h.last)["device/freezer"].severity == Severity.OK
        assert not srv.violations and srv.requests[0] == ("GET", "/stream")
        await h.stop()
    finally:
        await srv.stop()


async def test_http_errors():
    srv = FakeRtl433Http([], hold=False)
    url = await srv.start()
    try:
        h = Harness(Rtl433Plugin(), {"input": "http", "host": "127.0.0.1", "port": int(url.rsplit(":", 1)[1]), "devices": [FREEZER]})
        with pytest.raises(ConnectionError):
            await h.plugin.run(h.ctx)          # the stream ends at once
    finally:
        await h.sessions.close()
        await srv.stop()


def test_list_widget_renders():
    m = model()
    for ev in EVENTS:
        m.feed(ev)
    snap = m.snapshot()
    text = render(ListWidget(), view_of(snap, now=NOW + 5), 80, 8, LINUX)
    assert "freezer" in text and "cellar" in text and "CRIT" in text and "Neighbour" not in text


def test_golden_list_widget():
    m = model()
    for ev in EVENTS:
        m.feed(ev)
    check_golden("rtl433_list", ListWidget(), view_of(m.snapshot(), now=NOW + 5))


def test_malformed_events_are_ignored_and_problems_clear():
    m = model()
    for bad in (None, [], "x", {"id": 1}, {"model": 5}, {"model": "Acme-Thermo", "temperature_C": "warm", "id": 11, "channel": 1}):
        m.feed(bad)
    assert by_key(m.snapshot())["device/freezer"].severity == Severity.OK
    m.feed({"model": "Acme-Leak", "id": 7, "water": 1})
    assert by_key(m.snapshot())["device/cellar"].severity == Severity.CRIT
    m.feed({"model": "Acme-Leak", "id": 7, "water": 0})
    assert by_key(m.snapshot())["device/cellar"].severity == Severity.OK


async def test_secret_never_in_logs_or_snapshots(caplog):
    secret = "synthetic-mqtt-pw-rtl-0001"
    b = FakeMqtt(user="u", password=secret)
    await b.start()
    caplog.set_level(logging.DEBUG)
    try:
        h = Harness(Rtl433Plugin(clock=lambda: NOW), {"host": b.host, "port": b.port, "timeout": 2, "devices": DEVICES, "username": "u"},
                    {"password": secret}, interval=2.0)
        h.start()
        await h.until(lambda: b.subs)
        await b.publish("rtl_433/node1/events", json.dumps(EVENTS[0]))
        await h.until(lambda: h.snaps and "device/freezer" in by_key(h.last) and h.last.facts.get("device/freezer/temperature_C"))
        assert secret not in caplog.text and secret not in json.dumps(dict(h.last.facts), default=str)
        await h.stop()
    finally:
        await b.stop()
