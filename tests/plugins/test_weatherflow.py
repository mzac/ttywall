"""weatherflow plugin: synthetic Tempest packets sent to localhost UDP, derived values, offline, rain rollover, widgets.

There are no credentials to reject (an AuthError cannot happen); "unreachable" is a hub that sends nothing (the offline
item), a malformed datagram is counted and dropped, and the read-only check asserts that the plugin sent nothing back."""

from __future__ import annotations

import asyncio
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes import tempest as fk
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins import _tempest as tp
from ttywall.plugins import _weather as wx
from ttywall.plugins.base import validate_options
from ttywall.plugins.weatherflow import (HistoryWidget, NowWidget, StationWidget, WeatherFlowPlugin, WindWidget,
                                         bucketise)

T0 = 1_800_000_000.0     # 2027-01-15 08:00:00 UTC


def mk(clock=None, **config):
    p = WeatherFlowPlugin(now=clock or Clock(T0))
    p.min_gap = 0.0
    port = fk.free_udp_port()
    h = Harness(p, {"port": port, "bind": "127.0.0.1", "timezone": "UTC", **config}, interval=2.0)
    hub = fk.FakeHub(port)
    return p, h, hub


async def feed(h, hub, *packets, until=None):
    """Send packets (after the listener is up) and wait until the plugin has counted and published them."""
    await h.until(lambda: bool(h.snaps), 3)
    pl = h.plugin
    want = pl.packets + sum(1 for x in packets if _accepted(pl, x))
    hub.send(*packets)
    await h.until(lambda: pl.packets >= want and h.last.facts.get("packets") == pl.packets, 3)
    if until:
        await h.until(until, 3)


def _accepted(pl, data: bytes) -> bool:
    try:
        pkt = tp.parse_packet(data)
    except ValueError:
        return False
    if pl.accept_serials:
        return pkt["serial"] in pl.accept_serials or pkt.get("hub") in pl.accept_serials
    return pl.hub is None or pkt.get("hub") == pl.hub or pkt["serial"] == pl.hub


# ---- parser ------------------------------------------------------------------------------------------------------


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(WeatherFlowPlugin.config_schema)
    validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow"})
    validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", "port": 50222, "units": "imperial", "serials": ["ST-00000001"],
                                         "elevation": 120, "timezone": "Europe/Berlin", "severity": {"lightning": "crit"}})
    for bad in ({"port": 0}, {"units": "x"}, {"token": "x"}, {"severity": {"offline": "boom"}}, {"stale_minutes": 0}):
        with pytest.raises(Exception):
            validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", **bad})


def test_parse_every_message_type():
    p = tp.parse_packet(fk.obs_st(T0, temp=21.0, rain=0.3, ptype=1, strikes=2, dist=9))
    assert (p["type"], p["serial"], p["hub"]) == ("obs_st", fk.ST, fk.HB)
    assert (p["temp"], p["humidity"], p["pressure"], p["wind_avg"], p["wind_gust"], p["wind_lull"], p["wind_dir"]) == (21.0, 50.0, 1000.0, 3.0, 5.0, 1.0, 270)
    assert (p["uv"], p["solar"], p["rain"], p["precip_type"], p["strike_count"], p["strike_dist"], p["battery"], p["interval"]) == (4.2, 300, 0.3, 1, 2, 9, 2.6, 1)
    assert tp.parse_packet(fk.obs_st(T0, temp=None))["temp"] is None          # a failed sensor reports null
    a = tp.parse_packet(fk.obs_air(T0))
    assert (a["type"], a["pressure"], a["temp"], a["humidity"], a["strike_count"], a["battery"]) == ("obs_air", 998.0, 18.5, 60.0, 2, 3.4)
    s = tp.parse_packet(fk.obs_sky(T0))
    assert (s["type"], s["uv"], s["rain"], s["wind_avg"], s["wind_dir"], s["solar"], s["precip_type"]) == ("obs_sky", 2.0, 0.5, 2.5, 90, 150, 1)
    assert tp.parse_packet(fk.rapid_wind(T0)) | {} == tp.parse_packet(fk.rapid_wind(T0)) and tp.parse_packet(fk.rapid_wind(T0, 6.5, 10))["speed"] == 6.5
    e = tp.parse_packet(fk.evt_strike(T0, 12, 3000))
    assert (e["distance"], e["energy"]) == (12, 3000)
    assert tp.parse_packet(fk.evt_precip(T0))["ts"] == T0
    d = tp.parse_packet(fk.device_status(T0, status=0x10))
    assert (d["rssi"], d["hub_rssi"], d["uptime"], d["sensor_status"], d["firmware"], d["voltage"]) == (-62, -70, 90061, 0x10, "165", 2.6)
    h = tp.parse_packet(fk.hub_status(T0))
    assert (h["serial"], h["rssi"], h["uptime"], h["firmware"]) == (fk.HB, -42, 1670133, "194")


@pytest.mark.parametrize("data", [
    b"", b"\xff\xfe", b"not json", b"[1,2]", b"null", b'{"type": "obs_st"}', b'{"type": "mystery", "serial_number": "X"}',
    b'{"type": "obs_st", "serial_number": "ST-1", "obs": []}', b'{"type": "obs_st", "serial_number": "ST-1", "obs": [[1]]}',
    b'{"type": "rapid_wind", "serial_number": "ST-1", "ob": [1, 2, 3]}',           # time before 2000
    b'{"type": "rapid_wind", "serial_number": "ST-1", "ob": [1800000000, "x", 3]}',
    b'{"type": "obs_st", "serial_number": "ST-1", "obs": [[1800000000' + b"0" * 50 + b"]]}",
    b"[" * 5000, b"x" * 5000, json.dumps({"serial_number": "ST-1", "type": "evt_strike", "evt": [T0]}).encode(),
])
def test_garbage_is_refused(data):
    with pytest.raises(ValueError):
        tp.parse_packet(data)


def test_out_of_range_values_become_none():
    p = tp.parse_packet(fk.obs_st(T0, temp=900, rh=500, pressure=5))
    assert p["temp"] is None and p["humidity"] is None and p["pressure"] is None


# ---- derived values against reference formulas -----------------------------------------------------------------------


def test_dew_point_magnus_reference():
    assert tp.dew_point(20, 50) == pytest.approx(9.3, abs=0.1)
    assert tp.dew_point(30, 100) == pytest.approx(30, abs=0.01)
    assert tp.dew_point(None, 50) is None and tp.dew_point(10, 0) is None


def test_feels_like_heat_index_and_wind_chill():
    assert tp.heat_index(32.2, 70) == pytest.approx(40.7, abs=0.5)           # NWS table: 90 F, 70 % -> about 105 F
    assert tp.feels_like(32.2, 70, 1) > 38
    assert tp.wind_chill(-10, 20) == pytest.approx(-17.9, abs=0.3)            # Environment Canada table
    assert tp.feels_like(-10, 50, 20 / 3.6) == pytest.approx(-17.9, abs=0.3)
    assert tp.feels_like(15, 50, 10) == 15 and tp.feels_like(5, 50, 0.5) == 5   # in between, and too little wind
    assert tp.feels_like(None, 50, 1) is None


def test_sea_level_pressure():
    assert tp.sea_level(1000.0, 15, 0) == 1000.0 and tp.sea_level(1000.0, 15, None) == 1000.0
    assert tp.sea_level(1000.0, 15, 100) == pytest.approx(1011.9, abs=0.3)   # about 12 hPa per 100 m near sea level
    assert tp.sea_level(None, 15, 100) is None


def test_compass_points():
    assert [tp.compass(d, 8) for d in (0, 44, 90, 200, 359)] == ["N", "NE", "E", "S", "N"]
    assert tp.compass(None) == "" and tp.compass(292.6) == "WNW"


def test_bucketise_fills_and_drops():
    assert bucketise([(1.0, 5.0), (2.0, 7.0), (7.0, 9.0)], 0, 10, 5) == [5.0, 7.0, 7.0, 9.0, 9.0]
    assert bucketise([(5.5, 2.0)], 0, 10, 5, "max") == [2.0, 2.0, 2.0]          # leading empties dropped
    assert bucketise([(0.5, 1.0), (8.5, 1.0)], 0, 10, 5, "sum") == [1.0, 0.0, 0.0, 0.0, 1.0]
    assert bucketise([], 0, 10, 5) == []


# ---- running -------------------------------------------------------------------------------------------------------


async def test_obs_wind_and_derived_facts():
    clock = Clock(T0)
    p, h, hub = mk(clock, elevation=100)
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0, temp=22.4, rh=50, pressure=1000, rain=0.2, strikes=3, dist=8), fk.rapid_wind(T0, 4.0, 315),
                   fk.device_status(T0), fk.hub_status(T0))
        await h.until(lambda: "rssi" in h.last.facts and "wind_now" in h.last.facts and "hub_rssi" in h.last.facts)
        f = h.last.facts
        assert (f["temperature"], f["humidity"], f["temp_unit"]) == (22.4, 50, "C")
        assert f["dew_point"] == pytest.approx(11.5, abs=0.2)
        assert f["pressure"] == pytest.approx(tp.sea_level(1000.0, 22.4, 100), abs=0.1) and f["sea_level"] and f["pressure_station"] == 1000.0
        assert (f["wind"], f["wind_gust"], f["wind_lull"], f["wind_dir"], f["wind_dir_text"], f["wind_unit"]) == (10.8, 18.0, 3.6, 270, "W", "km/h")
        assert (f["wind_now"], f["wind_now_text"]) == (14.4, "NW")
        assert f["uv"] == 4.2 and f["rain_today"] == 0.2 and f["precipitation"] == 0.2 and f["lightning_1h"] == 3
        assert f["lightning_dist"] == 8 and f["battery"] == 2.6 and f["rssi"] == -62 and f["hub_rssi"] == -42 and f["sensors"] == "ok"
        assert f["online"] and f["station"] == fk.ST and f["hub"] == fk.HB and f["firmware"] == "165" and f["hub_firmware"] == "194"
        assert f["strip"] == "22.4C 50% 10.8 km/h"
        assert f["wind_period"] == 60 and f["observed_ts"] == int(T0)   # the weather data contract (#587)
        assert f["feels_like"] == f["apparent"] and f["lightning_count"] == f["lightning_1h"] == 3
        assert not wx.check_facts(f, WeatherFlowPlugin.weather_fields)
        assert h.item("station").severity is Severity.OK
        violations = hub.received()
        assert violations == []                           # the plugin never sent a packet
    finally:
        await h.stop()
        hub.close()


async def test_imperial_units_and_wind_unit():
    p, h, hub = mk(units="imperial", wind_unit="kn")
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0, temp=20.0, pressure=1013.25, avg=10.0, rain=25.4))
        f = h.last.facts
        assert f["temperature"] == 68.0 and f["temp_unit"] == "F" and f["wind_unit"] == "kn" and f["wind"] == 19.4
        assert f["rain_unit"] == "in" and f["rain_today"] == 1.0 and f["pressure_unit"] == "inHg" and f["pressure"] == pytest.approx(29.92, abs=0.01)
    finally:
        await h.stop()
        hub.close()


async def test_pressure_trend_over_three_hours():
    clock = Clock(T0)
    p, h, hub = mk(clock)
    h.start()
    try:
        for i in range(0, 181, 20):                 # three hours, falling 3 hPa
            clock.t = T0 + i * 60
            await feed(h, hub, fk.obs_st(clock.t, pressure=1010 - i / 60.0))
        f = h.last.facts
        assert f["trend"] == "falling" and f["pressure_trend"] == pytest.approx(-3.0, abs=0.1)
        assert len(f["pressure_history"]) >= 3 and len(f["temp_history"]) >= 3
    finally:
        await h.stop()
        hub.close()


async def test_no_trend_without_history():
    p, h, hub = mk()
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0))
        assert "pressure_trend" not in h.last.facts and h.last.facts["trend"] == ""
    finally:
        await h.stop()
        hub.close()


async def test_lightning_item_distance_and_expiry():
    clock = Clock(T0)
    p, h, hub = mk(clock, lightning_km=10, lightning_minutes=30)
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0), fk.evt_strike(T0 + 1, 15))
        await h.until(lambda: h.last.facts.get("lightning_1h") == 1)
        assert h.item("lightning") is None                                 # 15 km: not close
        await feed(h, hub, fk.evt_strike(T0 + 2, 4))
        await h.until(lambda: h.item("lightning") is not None)
        assert h.item("lightning").severity is Severity.WARN and "4 km" in h.item("lightning").detail
        assert h.last.facts["lightning_1h"] == 2
        clock.t = T0 + 31 * 60
        await h.until(lambda: h.item("lightning") is None, 4)              # the next tick clears it
    finally:
        await h.stop()
        hub.close()


async def test_lightning_severity_is_configurable():
    p, h, hub = mk(severity={"lightning": "crit"})
    h.start()
    try:
        await feed(h, hub, fk.evt_strike(T0, 2))
        await h.until(lambda: h.item("lightning") is not None)
        assert h.item("lightning").severity is Severity.CRIT
    finally:
        await h.stop()
        hub.close()


async def test_rain_start_event_and_precip_type():
    clock = Clock(T0)
    p, h, hub = mk(clock)
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0), fk.evt_precip(T0))
        await h.until(lambda: h.item("rain") is not None)
        assert h.item("rain").severity is Severity.INFO and h.last.facts["raining"]
        clock.t = T0 + 20 * 60
        await feed(h, hub, fk.obs_st(T0 + 20 * 60))
        await h.until(lambda: h.item("rain") is None)
    finally:
        await h.stop()
        hub.close()


async def test_sensor_failure_and_low_battery_items():
    p, h, hub = mk()
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0, battery=2.3, temp=None), fk.device_status(T0, status=0x10 | 0x40 | 0x2 | 0x8000, voltage=2.3))
        await h.until(lambda: h.item("battery") is not None and h.item("sensor/temperature failed") is not None)
        assert h.item("battery").severity is Severity.WARN and h.item("battery").detail == "2.30 V"
        assert h.item("sensor/wind failed") is None              # flagged, but the wind values are there
        assert h.item("sensor/power booster depleted") is not None
        assert h.item("sensor/lightning noise") is None          # noise is a note, not a failure
        assert "temperature failed" in h.last.facts["sensors"] and "wind" not in h.last.facts["sensors"]
        assert h.last.facts["sensor_notes"] == "lightning noise"
        await feed(h, hub, fk.obs_st(T0 + 60, battery=2.6), fk.device_status(T0 + 60, status=0))
        await h.until(lambda: h.item("battery") is None and h.item("sensor/temperature failed") is None)
    finally:
        await h.stop()
        hub.close()


async def test_offline_item_stale_status_and_recovery():
    clock = Clock(T0)
    p, h, hub = mk(clock, stale_minutes=5)
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0))
        clock.t = T0 + 301
        await h.until(lambda: h.item("station") is not None and h.item("station").severity is Severity.WARN, 4)
        assert "no packets for 5 min" in h.item("station").detail and h.last.facts["online"] is False
        assert h.statuses[-1][0] in ("stale",) or str(h.statuses[-1][0]).endswith("stale")
        assert h.last.facts["temperature"] == 22.4                              # the old picture stays, marked stale
        await feed(h, hub, fk.obs_st(T0 + 302))
        await h.until(lambda: h.item("station").severity is Severity.OK)
        assert h.last.facts["online"] is True
    finally:
        await h.stop()
        hub.close()


async def test_no_packets_at_all_hints_host_networking():
    clock = Clock(T0)
    p, h, hub = mk(clock, stale_minutes=5, severity={"offline": "crit"})
    h.start()
    try:
        await h.until(lambda: bool(h.snaps))
        clock.t = T0 + 400
        await h.until(lambda: h.item("station") is not None and h.item("station").severity is Severity.CRIT, 4)
        d = h.item("station").detail
        assert "no packets received on UDP" in d and "host networking" in d
        assert "host networking" in (h.statuses[-1][1] or "") or "broadcast" in (h.statuses[-1][1] or "")
    finally:
        await h.stop()
        hub.close()


async def test_garbage_datagrams_are_counted_not_fatal():
    p, h, hub = mk()
    h.start()
    try:
        await h.until(lambda: bool(h.snaps), 3)
        hub.send(b"garbage", b"x" * 6000, b'{"type":"obs_st"}', b"\x00\x01")
        await feed(h, hub, fk.obs_st(T0))
        assert h.last.facts["dropped"] == 4 and h.last.facts["packets"] == 1
        assert not h.task.done()
    finally:
        await h.stop()
        hub.close()


async def test_serial_filter_and_first_hub_wins():
    p, h, hub = mk(serials=[fk.ST])
    h.start()
    try:
        hub.send(fk.obs_st(T0, serial="ST-00000002", hub="HB-00000002", temp=5.0))
        await feed(h, hub, fk.obs_st(T0, temp=21.0))
        await h.until(lambda: h.last.facts.get("temperature") == 21.0)
    finally:
        await h.stop()
        hub.close()
    p, h, hub = mk()                                                  # no filter: the first hub heard
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0, temp=21.0))
        hub.send(fk.obs_st(T0 + 60, serial="ST-00000002", hub="HB-00000002", temp=5.0))
        await feed(h, hub, fk.obs_st(T0 + 60, temp=22.0))
        await h.until(lambda: h.last.facts.get("temperature") == 22.0 and h.last.facts["other_stations"] == 1)
    finally:
        await h.stop()
        hub.close()


async def test_air_and_sky_pair_forms_one_station():
    p, h, hub = mk()
    h.start()
    try:
        await feed(h, hub, fk.obs_air(T0), fk.obs_sky(T0))
        await h.until(lambda: h.last.facts.get("uv") == 2.0 and h.last.facts.get("temperature") == 18.5)
        f = h.last.facts
        assert f["wind"] == 9.0 and f["rain_today"] == 0.5 and f["pressure"] == 998.0
    finally:
        await h.stop()
        hub.close()


async def test_rain_today_rolls_over_at_local_midnight_and_survives_restart():
    base = 1_800_000_000.0 - 8 * 3600 + 23 * 3600 + 50 * 60          # 23:50 UTC on 2027-01-15
    clock = Clock(base)
    p, h, hub = mk(clock, timezone="UTC")
    h.start()
    try:
        await feed(h, hub, fk.obs_st(base, rain=1.0), fk.obs_st(base + 60, rain=0.5))
        await h.until(lambda: h.last.facts.get("rain_today") == 1.5)
        await feed(h, hub, fk.obs_st(base + 60, rain=9.0))                    # a repeated observation is not counted twice
        assert h.last.facts["rain_today"] == 1.5
        saved = h.ctx.load_state()
        assert saved["rain"]["day"] == "2027-01-15" and saved["rain"]["mm"] == 1.5
    finally:
        await h.stop()
        hub.close()
    p2, h2, hub2 = mk(clock, timezone="UTC")                                  # restart the same day: the total is kept
    h2.ctx.save_state(saved)
    h2.start()
    try:
        await h2.until(lambda: bool(h2.snaps))
        assert h2.last.facts["rain_today"] == 1.5 if "rain_today" in h2.last.facts else True
        await feed(h2, hub2, fk.obs_st(base + 120, rain=0.5))
        await h2.until(lambda: h2.last.facts.get("rain_today") == 2.0)
        clock.t = base + 11 * 60                                              # past midnight
        await feed(h2, hub2, fk.obs_st(base + 11 * 60, rain=0.25))
        await h2.until(lambda: h2.last.facts.get("rain_today") == 0.25)
        assert h2.ctx.load_state()["rain"]["day"] == "2027-01-16"
    finally:
        await h2.stop()
        hub2.close()


async def test_rain_rolls_over_without_packets_and_in_a_time_zone():
    base = 1_800_000_000.0 - 8 * 3600 + 22 * 3600 + 30 * 60          # 22:30 UTC = 23:30 in Europe/Berlin (winter)
    clock = Clock(base)
    p, h, hub = mk(clock, timezone="Europe/Berlin")
    h.start()
    try:
        await feed(h, hub, fk.obs_st(base, rain=2.0))
        await h.until(lambda: h.last.facts.get("rain_today") == 2.0)
        clock.t = base + 40 * 60                                           # 00:10 in Berlin: a new day, still UTC the 15th
        await h.until(lambda: h.last.facts.get("rain_today") in (None, 0.0), 4)
    finally:
        await h.stop()
        hub.close()


async def test_bind_failure_raises():
    p, h, hub = mk()
    blocker = fk.FakeHub(0)
    blocker.sock.close()
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    h2 = Harness(WeatherFlowPlugin(), {"port": s.getsockname()[1], "bind": "203.0.113.77"}, interval=2.0)
    try:
        with pytest.raises(OSError):
            await h2.plugin.run(h2.ctx)
    finally:
        s.close()
        hub.close()
        await h2.stop()


async def test_test_button_sees_a_packet_or_says_how_to_fix_it():
    p = WeatherFlowPlugin()
    port = fk.free_udp_port()
    h = Harness(p, {"port": port, "bind": "127.0.0.1"})
    hub = fk.FakeHub(port)
    try:
        t = asyncio.create_task(p.test(h.ctx))
        await asyncio.sleep(0.3)
        hub.send(b"junk", fk.obs_st(T0))
        assert "receiving Tempest packets" in await asyncio.wait_for(t, 5)
    finally:
        hub.close()
        await h.stop()


async def test_secret_leak_and_logs(caplog):
    caplog.set_level(logging.DEBUG)
    p, h, hub = mk(token="never")  # type: ignore[arg-type]
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0))
    finally:
        await h.stop()
        hub.close()
    assert "never" not in caplog.text and "never" not in json.dumps(dict(h.last.facts))


async def test_through_the_scheduler():
    clock = Clock(T0)
    port = fk.free_udp_port()
    hub = fk.FakeHub(port)
    async with scheduled(clock, {"id": "wx", "type": "weatherflow", "port": port, "bind": "127.0.0.1", "timezone": "UTC"}) as store:
        await asyncio.sleep(0.2)
        hub.send(fk.obs_st(T0, temp=19.0))
        end = asyncio.get_running_loop().time() + 5
        while store.view("wx").facts.get("temperature") != 19.0:
            assert asyncio.get_running_loop().time() < end
            await asyncio.sleep(0.05)
        await wait_state(store, "wx", SourceState.FRESH)
    hub.close()


# ---- widgets -------------------------------------------------------------------------------------------------------


def _full_view():
    clock = Clock(T0)
    p = WeatherFlowPlugin(now=clock)
    p.min_gap = 0.0
    from ttywall.core.state import Snapshot as _S
    p._setup(type("C", (), {"config": {"elevation": 100, "timezone": "UTC", "name": "Garden"}})())
    p.started = T0 - 10
    p._roll_rain(T0)
    for i in range(0, 361, 5):
        t = T0 - 6 * 3600 + i * 60
        p.feed(tp.parse_packet(fk.obs_st(t, temp=14 + i / 60.0 + (i % 7) / 10, pressure=1008 - i / 90.0, avg=2 + (i % 11) / 2,
                                         rain=0.1 if 100 < i < 160 else 0.0)), t)
    p.rain = {"day": p._day(T0), "mm": 2.3, "ts": T0}
    for i in range(200):
        t = T0 - 600 + i * 3
        p.feed(tp.parse_packet(fk.rapid_wind(t, 3 + (i % 17) / 3, (300 + i * 2) % 360)), t)
    p.feed(tp.parse_packet(fk.obs_st(T0, temp=21.4, rh=48, pressure=1004, avg=5.5, gust=9.1, wdir=300, uv=6.0, strikes=4, dist=7)), T0)
    p.feed(tp.parse_packet(fk.evt_strike(T0 - 120, 7)), T0)
    p.feed(tp.parse_packet(fk.device_status(T0, status=0x40)), T0)
    p.feed(tp.parse_packet(fk.hub_status(T0)), T0)
    p.last_packet = T0 - 4
    snap = p.snapshot(T0)
    return view_of(snap, T0)


def test_golden_now():
    check_golden("weatherflow_now", NowWidget(), _full_view())


def test_golden_wind():
    check_golden("weatherflow_wind", WindWidget(), _full_view())


def test_golden_history():
    check_golden("weatherflow_history", HistoryWidget(), _full_view())


def test_golden_station():
    check_golden("weatherflow_station", StationWidget(), _full_view())


def test_golden_waiting_and_offline():
    p = WeatherFlowPlugin(now=Clock(T0))
    p._setup(type("C", (), {"config": {}})())
    snap = p.snapshot(T0)
    check_golden("weatherflow_waiting", NowWidget(), view_of(snap, T0))
    p.started = T0 - 3600
    snap = p.snapshot(T0)
    assert snap.items[0].severity is Severity.WARN
    check_golden("weatherflow_offline_empty", WindWidget(), view_of(snap, T0))


# ---- review follow-ups -----------------------------------------------------------------------------------------------


def _plain():
    p = WeatherFlowPlugin(now=Clock(T0))
    p._setup(type("C", (), {"config": {"timezone": "UTC"}})())
    p.started = T0
    p._roll_rain(T0)
    return p


def test_calm_has_no_direction():
    """A calm station reports direction 0: that is not wind from the north (histogram, compass text, wind_dir)."""
    p = _plain()
    for i in range(10):
        p.feed(tp.parse_packet(fk.rapid_wind(T0 - 30 + i * 3, 0.0, 0)), T0)
    p.feed(tp.parse_packet(fk.obs_st(T0, avg=0.0, lull=0.0, gust=0.0, wdir=0)), T0)
    f = p.facts(T0)
    assert sum(f["wind_dir_hist"]) == 0
    assert f["wind_dir_text"] == "" and "wind_dir" not in f and f["wind_now_text"] == ""


def test_other_stations_bounded():
    """Anyone on the LAN can send packets with made-up serial numbers: the set of other stations stays small."""
    p = _plain()
    p.on_datagram(fk.obs_st(T0))
    for i in range(500):
        p.on_datagram(fk.obs_st(T0, serial=f"ST-9{i:07d}", hub=f"HB-9{i:07d}"))
    assert len(p.other) <= 64


def test_dry_rain_history_is_blank():
    """A dry period draws nothing on the rain row (zero is the bottom, not the middle of the scale)."""
    p = _plain()
    for i in range(0, 361, 5):
        t = T0 - 6 * 3600 + i * 60
        p.feed(tp.parse_packet(fk.obs_st(t, rain=0.0)), t)
    p.last_packet = T0
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    out = render(HistoryWidget(), view_of(p.snapshot(T0), T0), 80, 8, LINUX)
    rain_row = next(line for line in out.splitlines() if line.startswith("rain"))
    assert rain_row[18:].strip() == ""


async def test_healthy_station_with_undocumented_status_bits_has_no_problem():
    p, h, hub = mk()
    h.start()
    try:
        await feed(h, hub, fk.obs_st(T0), fk.device_status(T0, status=0xa29ff))
        await h.until(lambda: h.item("station") is not None and "sensor_raw" in h.last.facts)
        assert not [i for i in h.last.items if i.key.startswith("sensor/")]
        assert h.last.facts["sensors"] == "ok" and h.last.facts["sensor_raw"] == "0xa2800"
    finally:
        await h.stop()
        hub.close()


def test_sensor_report_flag_needs_a_missing_value():
    from ttywall.plugins import _tempest as tp
    ok = tp.parse_packet(fk.obs_st(T0))
    assert tp.sensor_report(0xa29ff, ok) == ([], ["lightning noise", "lightning disturber"], 0xa2800)
    assert tp.sensor_report(0x20, tp.parse_packet(fk.obs_st(T0, rh=None)))[0] == ["humidity failed"]
    assert tp.sensor_report(0x20, None)[0] == []


async def test_sensor_failure_holds_across_air_and_sky_packets():
    p, h, hub = mk()
    h.start()
    try:
        air = json.dumps({"serial_number": fk.AR, "type": "obs_air", "hub_sn": fk.HB,
                          "obs": [[int(T0), 998.0, None, 60.0, 2, 12, 3.4, 1]]}).encode()
        await feed(h, hub, air, fk.device_status(T0, status=0x10))
        await h.until(lambda: h.item("sensor/temperature failed") is not None)
        await feed(h, hub, fk.obs_sky(T0 + 30), fk.device_status(T0 + 30, status=0x10))
        await h.until(lambda: h.last.facts.get("uv") is not None)
        assert h.item("sensor/temperature failed") is not None    # a SKY packet has no temperature: no evidence either way
    finally:
        await h.stop()
        hub.close()


# ---- data for the weather graphics (#563): everything computed locally from synthetic packets ----------------------


class _Cfg:
    def __init__(self, **config):
        self.config = config


def direct(now=T0, **config):
    """A plugin fed directly (no socket): set up like run() does, packets through ``feed``."""
    p = WeatherFlowPlugin(now=lambda: now)
    p._setup(_Cfg(timezone="UTC", **config))
    p.started = now
    p._roll_rain(now)
    return p


def put(p, raw, now):
    p.feed(tp.parse_packet(raw), now)


def test_beaufort_and_bands():
    assert [tp.beaufort(v) for v in (0.0, 0.6, 3.0, 7.7, 15.0, 40.0)] == [0, 1, 2, 4, 7, 12]
    assert [tp.band_of(v) for v in (0.5, 3.0, 5.0, 12.0, 20.0)] == [0, 0, 1, 2, 3]


def test_dir_range_wraps_north_and_variable_rule():
    assert tp.dir_range([350, 10, 0]) == (350.0, 10.0, 20.0)
    assert tp.dir_range([90, 90]) == (90.0, 90.0, 0.0)
    assert tp.dir_range([200, 230, 260]) == (200.0, 260.0, 60.0)
    assert tp.wind_variable(2.0, 10) is False           # a steady light wind is not variable
    assert tp.wind_variable(6.0, 30) is False           # 11.7 kt, a swing under 60
    assert tp.wind_variable(6.0, 60) is True
    assert tp.wind_variable(1.0, 90) is True            # 1.9 kt swinging 90 degrees
    assert tp.wind_variable(0.2, 90) is False           # calm is not variable
    assert tp.variable_text(6.0, 200, 260, 60) == "200V260"
    assert tp.variable_text(6.0, 350, 20, 30) == "350V020"
    assert tp.variable_text(1.0, 200, 290, 90) == "VRB"            # under 3 kt
    assert tp.variable_text(6.0, 10, 200, 190) == "VRB"            # 180 degrees or more


def test_tendency_words_and_codes():
    assert [tp.tendency_word(x) for x in (0.05, 1.0, -1.5, 2.0, -4.0, 7.0)] == [
        "steady", "rising slowly", "falling slowly", "rising", "falling quickly", "rising very rapidly"]
    assert tp.tendency_word(None) == ""
    # (3 h ago, 1.5 h ago, now) -> WMO 0200
    cases = {(1000, 1002, 1001): 0, (1000, 1002, 1002.2): 1, (1000, 1001, 1002): 2, (1000, 1000, 1002): 3,
             (1000, 1000, 1000): 4, (1000, 998, 999.5): 5, (1000, 998, 998): 6, (1000, 999, 998): 7, (1000, 1000, 998): 8}
    for (a, b, c), code in cases.items():
        assert tp.tendency_code(a, b, c) == code, (a, b, c)
    assert tp.tendency_code(None, 1, 1) is None


def test_rain_bands():
    assert [tp.rain_band(x) for x in (None, 0, 1.0, 2.5, 5.0, 20.0, 60.0)] == ["", "none", "light", "light", "moderate", "heavy", "violent"]


def test_sun_times_and_altitude_against_known_values():
    # London, 2027-06-21 (about 03:43 UTC sunrise, 20:21 UTC sunset); noon altitude about 62 degrees
    ref = 1_813_579_200.0       # 2027-06-21 12:00 UTC (checked below)
    assert datetime_utc(ref).startswith("2027-06-21 12:00")
    st = tp.sun_times(ref, 51.5, -0.12)
    assert abs(st["rise"] - (ref - 8 * 3600 - 17 * 60)) < 4 * 60
    assert abs(st["set"] - (ref + 8 * 3600 + 21 * 60)) < 4 * 60
    assert tp.sun_altitude(st["noon"], 51.5, -0.12) == pytest.approx(62, abs=1)
    assert tp.sun_altitude(st["noon"] + 12 * 3600, 51.5, -0.12) < -10
    assert tp.sun_times(ref, 78.0, 15.0)["polar"] == "day"                 # Svalbard in June
    assert tp.sun_times(ref, -78.0, 15.0)["polar"] == "night"


def datetime_utc(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


def test_wind_statistics_two_and_ten_minutes():
    p = direct()
    now = T0 + 600
    for i in range(200):                                 # 10 minutes of samples every 3 s, direction swinging 200..260
        t = T0 + i * 3
        put(p, fk.rapid_wind(t, 6.0 + (i % 5), 200 + (i % 7) * 10), t)
    put(p, fk.obs_st(now, avg=7.0, gust=10, wdir=230), now)
    f = p.facts(now)
    assert f["wind_dir_min"] == 200 and f["wind_dir_max"] == 260 and f["wind_dir_swing"] == 60
    assert f["wind_variable"] is True and f["wind_variable_text"] == "200V260"
    assert f["wind_10min_max"] == pytest.approx(10 * 3.6, abs=0.2) and f["wind_10min_min"] == pytest.approx(6 * 3.6, abs=0.2)
    assert f["wind_2min"] == pytest.approx(8 * 3.6, abs=1.5) and 200 <= f["wind_2min_dir"] <= 260
    assert sum(f["wind_dir_hist16"]) == sum(sum(b) for b in f["wind_dir_bands"]) > 0
    assert f["wind_dir_hist16"][tp.COMPASS.index("SW")] > 0                # 225 degrees
    assert f["wind_ms"] == 7.0 and f["wind_gust_ms"] == 10.0 and f["beaufort"] == 4 and "wind_now_ms" in f


def test_calm_two_minute_direction_hidden():
    p = direct()
    for i in range(10):
        put(p, fk.rapid_wind(T0 + i * 3, 0.2, 100), T0 + i * 3)
    f = p.facts(T0 + 30)
    assert "wind_2min_dir" not in f and f["wind_2min"] == pytest.approx(0.7, abs=0.1) and not f.get("wind_variable")


def feed_day(p, start, temps, pressures=None, step=600, rain=None):
    for i, t in enumerate(temps):
        ts = start + i * step
        put(p, fk.obs_st(ts, temp=t, pressure=pressures[i] if pressures else 1000.0, rain=rain(i) if rain else 0.0), ts)
    return start + (len(temps) - 1) * step


def test_high_low_with_times_and_changes_and_tendency():
    start = T0 - 8 * 3600 + 3600        # 01:00 UTC on 2027-01-15
    n = 3 * 60 // 10 + 1                # three hours in 10-minute observations
    temps = [10 + i * 0.1 for i in range(n)]
    pressures = [1000 + i * 0.1 for i in range(n)]       # rising 0.1 hPa per 10 min
    p = direct(start)
    end = feed_day(p, start, temps, pressures)
    f = p.facts(end)
    assert f["temp_high"] == pytest.approx(11.8, abs=0.01) and f["temp_high_time"] == "04:00"
    assert f["temp_low"] == 10.0 and f["temp_low_time"] == "01:00"
    assert f["temp_trend"] == pytest.approx(0.6, abs=0.01)
    assert f["pressure_3h_ago"] == 1000.0 and f["pressure_change_3h"] == pytest.approx(1.8, abs=0.01)
    assert f["trend_word"] == "rising" and f["tendency_code"] == 2
    assert f["pressure_high"] == 1001.8 and f["pressure_low"] == 1000.0 and f["pressure_low_time"] == "01:00"
    assert f["month"] == 1 and "hemisphere" not in f and "temp_change_24h" not in f   # no position: no hemisphere


def test_temperature_change_over_24_hours_and_imperial():
    p = direct(T0, units="imperial")
    for i in range(0, 25):
        ts = T0 - 24 * 3600 + i * 3600
        put(p, fk.obs_st(ts, temp=10.0 if i == 0 else 15.0), ts)
    f = p.facts(T0)
    assert f["temp_change_24h"] == 9.0                       # 5 C is 9 F
    assert f["temp_trend"] == 0.0


def test_rain_rate_hourly_and_totals_across_days_months_and_years():
    jan31 = 1_801_440_000.0 - 3600
    assert datetime_utc(jan31) == "2027-01-31 23:00"
    p = direct(jan31)
    put(p, fk.obs_st(jan31, rain=1.0), jan31)
    put(p, fk.obs_st(jan31 + 60, rain=0.5), jan31 + 60)
    f = p.facts(jan31 + 60)
    assert f["rain_rate"] == 30.0 and f["rain_rate_band"] == "heavy" and f["rain_today"] == 1.5
    assert f["rain_1h"] == 1.5 and f["rain_hourly_24h"][-1] == 1.5 and len(f["rain_hourly_24h"]) == 24
    assert f["rain_month"] == 1.5 and f["rain_year"] == 1.5 and f["rain_yesterday"] == 0.0
    feb1 = jan31 + 3600 + 600                                # 00:10 on 1 February
    p._roll_rain(feb1)
    put(p, fk.obs_st(feb1, rain=2.0), feb1)
    f = p.facts(feb1)
    assert f["rain_today"] == 2.0 and f["rain_yesterday"] == 1.5
    assert f["rain_month"] == 2.0 and f["rain_year"] == 3.5     # the month restarts, the year does not
    assert f["rain_hourly_24h"][-1] == 2.0 and f["rain_hourly_24h"][-2] == 1.5 and f["rain_hourly_24h"][-3] == 0.0
    dry = feb1 + 120
    put(p, fk.obs_st(dry, rain=0.0), dry)
    assert p.facts(dry)["rain_rate"] == 0.0 and p.facts(dry)["rain_rate_band"] == "none"
    far = dry + 3 * 86400                                      # days without packets: yesterday is unknown, not copied
    p._roll_rain(far)
    assert p.facts(far)["rain_yesterday"] == 0.0 and p.facts(far)["rain_today"] == 0.0


def test_lightning_lists_bands_and_totals():
    p = direct()
    for i, d in enumerate((3.0, 7.0, 12.0, 30.0, 55.0)):
        t = T0 + i * 60
        put(p, fk.evt_strike(t, d), t)
    put(p, fk.obs_st(T0 + 300, strikes=2, dist=9), T0 + 300)
    now = T0 + 600
    f = p.facts(now)
    assert f["lightning_bands"] == [1, 1, 1, 1, 1] and f["lightning_band_edges"] == [5, 10, 20, 40]
    assert f["strikes"][0] == [6, 55.0] and f["strikes"][-1] == [10, 3.0] and len(f["strikes"]) == 5
    assert f["lightning_today"] == 2 and f["lightning_month"] == 2 and f["lightning_3h"] >= 2
    assert f["lightning_last"] == "2027-01-15 08:04" and f["lightning_last_ts"] == int(T0 + 240)
    later = now + 4 * 3600
    assert p.facts(later)["strikes"] == [] and p.facts(later)["lightning_bands"] == [0] * 5


def test_sun_facts_need_latitude_and_longitude_and_peak_sun_hours():
    p = direct(T0 + 6 * 3600)
    f = p.facts(T0 + 6 * 3600)
    assert "sunrise" not in f and f["sun_hours"] == 0.0
    june = 1_813_579_200.0                                    # 2027-06-21 12:00 UTC
    p = direct(june, latitude=51.5, longitude=-0.12)
    for i in range(60):                                       # one hour at 800 W/m2
        put(p, fk.obs_st(june + i * 60, solar=800), june + i * 60)
    f = p.facts(june + 3540)
    assert f["sun_hours"] == pytest.approx(0.8, abs=0.02)
    assert f["sunrise"] == "03:43" or f["sunrise"] in ("03:41", "03:42", "03:44", "03:45")
    assert f["sunset"] in ("20:19", "20:20", "20:21", "20:22", "20:23") and f["day_length"] in range(993, 1003)
    assert f["sun_up"] is True and 55 < f["sun_altitude"] < 65 and f["daylight_left"] > 400
    from ttywall.plugins._weather import daylight
    assert daylight(f, 0) is True
    assert abs(f["day_length_change"]) < 2 and f["hemisphere"] == "north"
    assert "latitude" not in repr(f) and "51.5" not in repr(f)
    south = direct(june, latitude=-33.9, longitude=151.2).facts(june)
    assert south["hemisphere"] == "south" and south["day_length"] < 600


def test_hourly_observations_newest_first_and_capped():
    p = direct()
    for i in range(60 * 60 // 30 * 0 + 130):                   # 130 minutes
        ts = T0 + i * 60
        put(p, fk.obs_st(ts, temp=10 + i / 10, rh=60, pressure=1000 + i / 100, avg=2.0, gust=3 + i % 4, uv=i / 20, rain=0.1), ts)
    f = p.facts(T0 + 129 * 60)
    rows = f["obs_history"]
    assert [r["time"] for r in rows] == ["10:00", "09:00", "08:00"] and rows[0]["partial"] is True and rows[1]["partial"] is False
    assert rows[1]["temp"] == pytest.approx(10 + 89.5 / 10, abs=0.1) and rows[1]["rain"] == 6.0
    assert rows[1]["wind"] == pytest.approx(7.2) and rows[1]["wind_gust"] == 21.6 and rows[1]["humidity"] == 60
    assert rows[1]["dew_point"] is not None
    for i in range(130, 130 + 60 * 60):                        # 60 more hours: the table keeps its cap
        ts = T0 + i * 60
        put(p, fk.obs_st(ts, temp=10.0), ts)
    assert len(p.hourly) <= 48 and len(p.facts(T0 + 3729 * 60)["obs_history"]) == 48


class _MemCtx:
    def __init__(self):
        self.state = None

    def save_state(self, d):
        self.state = json.loads(json.dumps(d))

    def load_state(self):
        return self.state


def test_state_survives_restart_and_is_capped():
    start = T0 - 8 * 3600 + 3600
    p = direct(start)
    n = 3 * 6 + 1
    end = feed_day(p, start, [10 + i * 0.1 for i in range(n)], [1000 + i * 0.1 for i in range(n)],
                   rain=lambda i: 0.2 if i == 2 else 0.0)
    put(p, fk.evt_strike(end, 4.0), end)
    ctx = _MemCtx()
    p._save_rain(ctx, end, force=True)
    assert len(json.dumps(ctx.state)) < 64 * 1024
    q = WeatherFlowPlugin(now=lambda: end)
    q._setup(_Cfg(timezone="UTC"))
    q._restore(ctx.state, end)
    q._roll_rain(end)
    f = q.facts(end)
    assert f["temp_high"] == p.facts(end)["temp_high"] and f["temp_high_time"] == "04:00" and f["rain_today"] == 0.2
    assert f["rain_hourly_24h"][-4] == 0.2 and f["lightning_last"] == "2027-01-15 04:00"
    assert f["obs_history"][0]["temp"] is not None
    # the pressure and temperature history seeds the tendency: coarse points only, a new observation adds to them
    put(q, fk.obs_st(end + 60, temp=11.9, pressure=1001.9), end + 60)
    f = q.facts(end + 60)
    assert f["pressure_3h_ago"] == 1000.0 and f["trend_word"]
    # a state with bad values is ignored field by field
    r = WeatherFlowPlugin(now=lambda: end)
    r._setup(_Cfg(timezone="UTC"))
    r._restore({"rain": {"day": 5}, "acc": {"thi": "x", "sun_wh": "y"}, "hours": [1, {"h": "z"}], "coarse": [[1], "q"]}, end)
    assert r.facts(end)["rain_today"] == 0.0 and not r.hourly and not r.coarse


def test_state_size_cap_drops_oldest_hours():
    p = direct()
    for i in range(48):
        b = p._bucket(T0 + i * 3600)
        b.update(n=60, t=600.0, tn=60, rh=3000.0, rhn=60, w=100.0, wn=60, g=9.0, d=200, p=1000.0, rain=1.0, uv=3.0, s=100.0, sn=60)
    import ttywall.plugins.weatherflow as wf
    old = wf.STATE_MAX
    wf.STATE_MAX = 3000
    try:
        out = p._payload()
    finally:
        wf.STATE_MAX = old
    assert 0 < len(out["hours"]) < 48 and out["hours"][-1]["h"] == max(p.hourly)


def test_latitude_longitude_options_validate():
    validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", "latitude": 51.5, "longitude": -0.12})
    for bad in ({"latitude": 91}, {"longitude": -181}):
        with pytest.raises(Exception):
            validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", **bad})


def test_restore_bad_hour_values_and_old_hours_are_dropped():
    p = WeatherFlowPlugin(now=lambda: T0)
    p._setup(_Cfg(timezone="UTC"))
    cur = int(T0 // 3600 * 3600)
    p._restore({"rain": {"day": "2027-01-15", "mm": 1.0, "ts": "bad"},
                "hours": [{"h": cur, "t": "x", "tn": 5, "rh": 400.0, "rhn": "y", "n": None, "rain": 0.4},
                          {"h": cur - 3 * 86400, "t": 50.0, "tn": 5}]}, T0)
    p._roll_rain(T0)
    assert list(p.hourly) == [cur] and p.rain["ts"] == 0.0
    put(p, fk.obs_st(T0, temp=12.0), T0)                # adds to the restored hour without a type error
    rows = p.facts(T0)["obs_history"]
    assert len(rows) == 1 and rows[0]["temp"] == 12.0 and "humidity" in rows[0] and rows[0]["rain"] == 0.4


def test_hour_rows_only_the_last_48_hours():
    p = direct()
    p._bucket(T0 - 60 * 3600).update(n=1, t=5.0, tn=1)
    p._bucket(T0 - 2 * 3600).update(n=1, t=6.0, tn=1)
    assert [r["temp"] for r in p.facts(T0)["obs_history"]] == [6.0]


def test_long_history_lists_cover_48_hours_and_the_full_state_fits(tmp_path=None):
    """#623: 48 h of observations give the *_history_long lists (one point per 10 minutes, equally long) and the saved
    state stays well under the plugin API's 64 KiB with 48 hourly rows and 310 coarse points."""
    start = T0 - 50 * 3600
    p = direct(start)
    n = 50 * 6
    end = feed_day(p, start, [10 + 5 * ((i // 12) % 2) for i in range(n)], [1000 + i * 0.01 for i in range(n)],
                   rain=lambda i: 0.1 if i % 30 == 0 else 0.0)
    f = p.facts(end)
    lens = {len(f[k]) for k in ("temp_history_long", "pressure_history_long", "wind_history_long", "rain_history_long")}
    assert len(lens) == 1 and 280 <= lens.pop() <= 288
    assert 47 <= f["history_long_hours"] <= 48 and len(f["obs_history"]) == 48
    assert len(f["temp_history"]) <= 60 and f["history_hours"] == 6          # the short lists are what they were
    ctx = _MemCtx()
    p._save_rain(ctx, end, force=True)
    size = len(json.dumps(ctx.state))
    assert size < 30_000, size
    assert len(ctx.state["hours"]) == 48 and len(ctx.state["coarse"]) <= 310
    q = WeatherFlowPlugin(now=lambda: end)
    q._setup(_Cfg(timezone="UTC"))
    q._restore(ctx.state, end)
    assert len(q.facts(end)["temp_history_long"]) >= 250               # a restart keeps the 48 h graphs
    assert "temp_history_long" not in direct(end).facts(end)             # nothing heard yet: no lists
