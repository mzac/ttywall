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
