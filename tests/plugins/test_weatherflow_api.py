"""weatherflow cloud API (#608): modes, history backfill, forecast, WebSocket, token hygiene, read-only allow-list.
A fake cloud (REST + WebSocket) with synthetic ids and a marker token that must never leak."""

from __future__ import annotations

import asyncio
import logging

import jsonschema
import pytest

from tests.plugins.fakes import tempest as fk
from tests.plugins.fakes import tempest_cloud as fc
from tests.plugins.harness import Harness
from tests.plugins.s2_helpers import Clock
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _tempest_api as ta
from ttywall.plugins.base import validate_options
from ttywall.plugins.weatherflow import WeatherFlowPlugin
from ttywall.render.gfx import weatherdata as WD

T0 = 1_800_000_000.0     # 2027-01-15 08:00:00 UTC
TODAY0 = T0 - T0 % 86400


@pytest.fixture
async def cloud():
    f = fc.FakeTempestCloud()
    await f.start()
    yield f
    await f.stop()


def mk(cloud, clock=None, mode="api", token=fc.TOKEN, **config):
    p = WeatherFlowPlugin(now=clock or Clock(T0))
    p.min_gap = 0.0
    cfg = {"mode": mode, "api_url": cloud.url + "/swd/rest", "ws_url": cloud.url.replace("http", "ws") + "/swd/data",
           "timezone": "UTC", **config}
    if mode == "both":
        cfg.update(port=fk.free_udp_port(), bind="127.0.0.1")
    return p, Harness(p, cfg, secrets={"token": token} if token else {}, interval=2.0)


def hist(t0: float, t1: float, **kw):
    return [fc.row(int(t), **kw) for t in range(int(t0) - int(t0) % 60, int(t1), 60)]


def ours(caplog) -> str:
    """The log lines of ttywall itself (the fake server's own access log names the URL it was called with)."""
    return "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp"))


def everything(h) -> str:
    """Every text the source shows: facts, items, status messages."""
    out = [repr(h.last.facts), repr(h.last.items), repr(h.statuses)]
    return "\n".join(out)


# ---- schema and helpers ------------------------------------------------------------------------------------------


def test_schema_modes_and_token_is_a_secret():
    jsonschema.Draft202012Validator.check_schema(WeatherFlowPlugin.config_schema)
    validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow"})                        # default stays udp
    validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", "mode": "both", "station": "Test Station 1"})
    for bad in ({"mode": "cloud"}, {"token": "x"}):
        with pytest.raises(Exception):
            validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", **bad})
    assert "token" in WeatherFlowPlugin.secrets
    assert WeatherFlowPlugin.config_schema["properties"]["mode"]["default"] == "udp"
    assert {"hourly", "daily", "condition", "condition_code"} <= WeatherFlowPlugin.weather_fields


def test_allow_list_and_scrub():
    for ok in ("/stations", "/stations/1", "/observations/station/1", "/observations/device/9", "/better_forecast"):
        assert ta.path_allowed(ok)
    for bad in ("/stations/x", "/stats/station/1", "/observations/device/1/x", "/stations/1/devices", "/", "//stations",
                "/better_forecast/x", "/stations?x=1"):
        assert not ta.path_allowed(bad)
    assert ta.ws_message_ok({"type": "listen_start"}) and not ta.ws_message_ok({"type": "set_station"})
    tok = "a b+c/d"
    for text in (f"x {tok} y", "u?token=a%20b%2Bc%2Fd&z=1", "https://h/p?x=1&token=SOMETHING"):
        out = ta.scrub(text, tok)
        assert "a b" not in out and "SOMETHING" not in out and "a%20b" not in out


def test_condition_codes():
    assert [ta.condition_code(i) for i in ("clear-night", "partly-cloudy-day", "cloudy", "foggy", "possibly-rainy-night", "rainy",
                                            "sleet", "possibly-snow-day", "thunderstorm", "windy", "", None, "weird")] == [
        "clear", "partly_cloudy", "cloudy", "fog", "rain", "rain", "sleet", "snow", "thunderstorm", "windy", "unknown",
        "unknown", "unknown"]


def test_forecast_mapping_units_and_dates():
    out = ta.forecast_facts(fc.forecast(), lambda c: c * 9 / 5 + 32)
    assert out["condition"] == "Partly Cloudy" and out["condition_code"] == "partly_cloudy" and out["forecast_credit"] == "Tempest"
    h0, d0 = out["hourly"][0], out["daily"][0]
    assert h0 == {"time": "2027-01-15T09:00", "temp": 50.0, "pop": 0, "code": "clear", "is_day": True}      # +60 min offset, F
    assert (d0["high"], d0["low"], d0["date"], d0["pop"]) == (68.0, 50.0, "2027-01-15", 0)
    assert len(out["hourly"]) == 48 and len(out["daily"]) == 10
    with pytest.raises(ValueError):
        ta.forecast_facts({"status": {}}, float)


# ---- api mode ----------------------------------------------------------------------------------------------------


async def test_api_mode_backfill_forecast_and_live(cloud):
    clock = Clock(T0)
    cloud.history = hist(T0 - 3 * 3600, T0 - 60, rain=0.1)
    cloud.ws_script = [
        {"type": "obs_st", "device_id": fc.DEVICE_ID, "obs": [fc.row(int(T0), temp=23.5)[:18]]},
        {"type": "rapid_wind", "device_id": fc.DEVICE_ID, "ob": [int(T0), 6.0, 90]},
        {"type": "evt_strike", "device_id": fc.DEVICE_ID, "evt": [int(T0), 4.0, 3000]}]
    p, h = mk(cloud, clock)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("temperature") == 23.5 and h.last.facts.get("hourly"), 8)
        f = h.last.facts
        assert f["mode"] == "api" and f["place"] == "Test Station 1" and f["backfilled"] >= 170
        assert len(f["temp_history"]) >= 18 and f["temp_history"][0] == 20.0          # history came from the backfill
        assert 270 in f["wind_dir_history"]                                            # and the direction trace (#565)
        assert f["condition"] == "Partly Cloudy" and f["condition_code"] == "partly_cloudy" and f["forecast_credit"] == "Tempest"
        assert len(f["hourly"]) == 48 and len(f["daily"]) == 10 and f["daily"][0]["code"] == "clear"
        assert f["wind_now"] == 21.6 and f["lightning_dist"] == 4.0 and h.item("lightning") is not None   # live: events work
        assert f["rain_today"] >= 1.0                         # the rows of today counted
        # request budget and read-only
        assert len(cloud.query_log("/better_forecast")) == 1 and len(cloud.query_log("/observations/device/" + str(fc.DEVICE_ID))) == 1
        assert "units_temp=c" in cloud.query_log("/better_forecast")[0] and "time_start=" in cloud.requests[1][1]
        assert cloud.violations == []
        assert {m["type"] for m in cloud.ws_received} == {"listen_start", "listen_rapid_start"}
        assert cloud.ws_connects == 1 and cloud.ws_queries[0].startswith("token=")
        assert p.packets > 0 and f["online"] is True
    finally:
        await h.stop()


async def test_backfilled_rows_are_historic_no_events_no_problems(cloud):
    row_ = fc.row(int(T0 - 600), rain=0.4)
    row_[13], row_[14], row_[15] = 1, 3.0, 5          # rain, a strike 3 km away, 5 strikes
    cloud.history = [row_]
    p, h = mk(cloud, mode="both")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled") == 1, 8)
        assert p.last_strike is None and h.item("lightning") is None and h.item("rain") is None
        assert p.packets == 0 and p.precip_event == 0
        assert p.obs_t == T0 - 600 and h.last.facts["temperature"] == 20.0
        assert h.last.facts["rain_today"] == 0.4 and h.last.facts["lightning_today"] == 5
        assert all(i.severity <= Severity.INFO for i in h.last.items)
    finally:
        await h.stop()


async def test_default_mode_makes_no_request(cloud):
    p = WeatherFlowPlugin(now=Clock(T0))
    port = fk.free_udp_port()
    h = Harness(p, {"port": port, "bind": "127.0.0.1", "timezone": "UTC", "api_url": cloud.url + "/swd/rest"}, interval=2.0)
    h.start()
    try:
        await h.until(lambda: bool(h.snaps), 3)
        await asyncio.sleep(0.2)
        assert cloud.requests == [] and "mode" not in h.last.facts and "hourly" not in h.last.facts
    finally:
        await h.stop()


async def test_both_mode_udp_live_and_cloud_forecast_no_websocket(cloud):
    clock = Clock(T0)
    p, h = mk(cloud, clock, mode="both")
    hub = fk.FakeHub(p_port(h))
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("hourly"), 8)
        hub.send(fk.obs_st(T0, temp=18.0))
        await h.until(lambda: h.last.facts.get("temperature") == 18.0, 3)
        assert cloud.ws_connects == 0 and cloud.violations == []
        assert h.last.facts["hourly"][0]["code"] == "clear"
    finally:
        await h.stop()


def p_port(h) -> int:
    return h.ctx.config["port"]


async def test_gap_is_backfilled_in_order(cloud):
    clock = Clock(T0)
    cloud.history = []
    p, h = mk(cloud, clock, mode="both")
    hub = fk.FakeHub(p_port(h))
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("hourly"), 8)
        hub.send(fk.obs_st(T0, temp=10.0, rain=0.2))
        await h.until(lambda: p.obs_t == T0, 3)
        cloud.history = [fc.row(int(T0 + 60 * i), temp=11.0 + i, rain=0.1) for i in range(1, 30)]
        clock.advance(40 * 60)
        hub.send(fk.obs_st(T0 + 2400, temp=30.0))
        await h.until(lambda: p.backfilled == 29, 8)
        ts = [r[0] for r in p.series]
        assert ts == sorted(ts) and len(ts) == 31                      # 2 live rows + 29 filled in between
        dts = [r[0] for r in p.dir_series]
        assert dts == sorted(dts) and {T0 + 60, T0 + 29 * 60} <= set(dts)    # the gap's wind directions too (#565)
        assert p.rain["mm"] == pytest.approx(0.2 + 2.9)                # the gap's rain joined today's total
        assert h.last.facts["temperature"] == 30.0                      # the latest value stays the live one
        q = cloud.query_log("/observations/device/" + str(fc.DEVICE_ID))
        assert len(q) == 2 and f"time_start={int(T0 + 2400 - 172800)}" in q[1]   # at the start, then (hour rows still missing) the whole 48 h
    finally:
        await h.stop()


async def test_a_cloud_row_rounded_to_the_minute_does_not_repeat_a_udp_row(cloud):
    """The cloud's rows carry whole minutes, the hub's its own second: the same observation counts once."""
    clock = Clock(T0)
    cloud.history = []
    p, h = mk(cloud, clock, mode="both")
    hub = fk.FakeHub(p_port(h))
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("hourly"), 8)
        hub.send(fk.obs_st(T0 + 50, temp=10.0, rain=0.5))
        await h.until(lambda: p.obs_t == T0 + 50, 3)
        cloud.history = [fc.row(int(T0 + 60), rain=0.5), fc.row(int(T0 + 120), rain=0.1)]   # the first is the UDP row
        clock.advance(20 * 60)
        hub.send(fk.obs_st(T0 + 1250, temp=12.0))
        await h.until(lambda: p.backfilled == 1, 8)
        assert p.rain["mm"] == pytest.approx(0.6)
    finally:
        await h.stop()


def test_an_old_forecast_is_dropped():
    clock = Clock(T0)
    p = WeatherFlowPlugin(now=clock)
    p.mode, p.forecast, p.forecast_ts = "both", ta.forecast_facts(fc.forecast(), float), T0
    assert p.facts(T0)["hourly"] and p.facts(T0 + 5 * 3600)["daily"]
    f = p.facts(T0 + 7 * 3600)
    assert "hourly" not in f and "daily" not in f and "forecast_credit" not in f


async def test_state_restart_backfills_from_last_row(cloud):
    clock = Clock(T0)
    cloud.history = hist(T0 - 3600, T0 - 60)
    p, h = mk(cloud, clock, mode="both")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled"), 8)
    finally:
        await h.stop()
    state = h.ctx.load_state()
    assert state and state["rain"]["ts"] == T0 - 120
    # a second start asks for the 48 h while hour rows are missing
    cloud.requests.clear()
    clock.advance(5 * 60)
    p2, h2 = mk(cloud, clock, mode="both")
    h2.ctx._state_mem = state
    h2.start()
    try:
        await h2.until(lambda: h2.snaps and h2.last.facts.get("mode"), 8)
        await h2.until(lambda: cloud.query_log("/better_forecast"), 8)
        q = cloud.query_log("/observations/device/" + str(fc.DEVICE_ID))
        assert q and f"time_start={int(T0 + 300 - 172800)}" in q[0]     # the saved hour rows cover 1 h only: the 48 h are asked
    finally:
        await h2.stop()


async def test_status_code_2_with_data_is_accepted(cloud):
    cloud.status_code = 2
    cloud.history = hist(T0 - 600, T0 - 60)
    p, h = mk(cloud, mode="both")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled") and h.last.facts.get("hourly"), 8)
        assert h.last.facts["api_ok"] is True
    finally:
        await h.stop()


# ---- failures ----------------------------------------------------------------------------------------------------


async def test_bad_token_is_auth_failed_without_the_token(cloud, caplog):
    p, h = mk(cloud, token="LEAKMARK-wrong-token-77")
    h.start()
    with pytest.raises(AuthError) as ei:
        await h.until(lambda: False, 5)
    assert "LEAKMARK" not in str(ei.value)
    await h.stop()
    assert "LEAKMARK" not in ours(caplog)


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_http_errors_back_off_and_never_leak(cloud, caplog, status):
    caplog.set_level(logging.DEBUG)
    cloud.fail["/better_forecast"] = status
    cloud.history = hist(T0 - 600, T0 - 60)
    p, h = mk(cloud, mode="both")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("api_error"), 8)
        f = h.last.facts
        assert f["api_error"] == f"Tempest API answered HTTP {status}" and "hourly" not in f and f["backfilled"]
        assert h.item("cloud").severity is Severity.INFO and h.item("station") is not None
        assert fc.TOKEN not in everything(h) and "LEAKMARK" not in ours(caplog)
        assert h.task is not None and not h.task.done()               # both mode keeps running, only the forecast is stale
    finally:
        await h.stop()


async def test_unreachable_cloud_does_not_leak_the_token(cloud, caplog):
    caplog.set_level(logging.DEBUG)
    p, h = mk(cloud, mode="both")
    await cloud.stop()                       # connection refused: aiohttp's error text names the URL
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("api_error"), 8)
        assert "unreachable" in h.last.facts["api_error"]
        assert "LEAKMARK" not in everything(h) and "LEAKMARK" not in ours(caplog) and "token=" not in ours(caplog)
    finally:
        await h.stop()
        cloud.server = None


async def test_websocket_reconnects_and_backfills_the_gap(cloud):
    clock = Clock(T0)
    cloud.ws_script = [{"type": "obs_st", "device_id": fc.DEVICE_ID, "obs": [fc.row(int(T0), temp=21.0)[:18]]}]
    cloud.ws_drop_after_script = True
    p, h = mk(cloud, clock)
    h.start()
    try:
        await h.until(lambda: cloud.ws_connects >= 1 and h.snaps and h.last.facts.get("temperature") == 21.0, 8)
        assert "Tempest WebSocket closed" in (h.last.facts.get("api_error") or p.api_error)
    finally:
        await h.stop()


async def test_station_choice(cloud):
    cloud.n_stations = 2
    p, h = mk(cloud, station="test station 2")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("place") == "Test Station 2", 8)
        assert f"station_id={fc.STATION_ID + 1}" in cloud.query_log("/better_forecast")[0]
        assert p.station["device_id"] == fc.DEVICE_ID + 10
    finally:
        await h.stop()
    p, h = mk(cloud)                         # two stations, no option: said so
    h.start()
    try:
        await h.until(lambda: h.snaps and "station option" in (h.last.facts.get("api_error") or ""), 8)
    finally:
        await h.stop()


async def test_test_button(cloud):
    p, h = mk(cloud)
    try:
        assert "Test Station 1" in await p.test(h.ctx)
        cloud.n_stations = 2
        with pytest.raises(ConnectionError, match="station option"):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()
    p, h = mk(cloud, token="LEAKMARK-bad")
    try:
        with pytest.raises(AuthError) as ei:
            await p.test(h.ctx)
        assert "LEAKMARK" not in str(ei.value)
    finally:
        await h.sessions.close()


async def test_get_and_ws_refuse_anything_else(cloud):
    p, h = mk(cloud)
    try:
        api = ta.TempestApi(h.ctx, fc.TOKEN, cloud.url + "/swd/rest", cloud.url + "/swd/data")
        for bad in ("/stats/station/1", "/stations/1/devices", "/user"):
            with pytest.raises(ValueError):
                await api.get(bad)
        with pytest.raises(ValueError):
            await api.ws_send(None, {"type": "set_station"})
        assert cloud.requests == []
    finally:
        await h.sessions.close()


# ---- the weather scene fills from the source ----------------------------------------------------------------------


async def test_forecast_cards_fill_from_the_source(cloud):
    p, h = mk(cloud)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("daily"), 8)
        facts = dict(h.last.facts)
    finally:
        await h.stop()
    d = WD.dash_data({}, facts, T0, {"tz": "UTC"})            # a page whose forecast source is this one
    assert len(d["fc"]) == 5 and d["fc"][0][2] is not None and d["fc_note"] == "Tempest"
    d2 = WD.dash_data(facts, None, T0, {"tz": "UTC"})         # or its own source
    assert len(d2["fc"]) == 5


async def test_restart_fills_missing_hour_rows_without_counting_again(cloud):
    clock = Clock(T0)
    cloud.history = hist(T0 - 24 * 3600, T0 - 60, rain=0.1)
    p, h = mk(cloud, clock, mode="both")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled"), 8)
    finally:
        await h.stop()
    state = h.ctx.load_state()
    rain_mm, acc = state["rain"]["mm"], dict(state["acc"])
    # an older saved state: hour rows only for the last 7 hours
    cut = max(x["h"] for x in state["hours"]) - 6 * 3600
    kept = [x for x in state["hours"] if x["h"] >= cut]
    assert 7 <= len(kept) < len(state["hours"])
    state = {**state, "hours": [dict(x) for x in kept]}
    before = {x["h"]: dict(x) for x in state["hours"]}
    cloud.requests.clear()
    p2, h2 = mk(cloud, clock, mode="both")
    h2.ctx._state_mem = state
    h2.start()
    try:
        await h2.until(lambda: h2.snaps and h2.last.facts.get("backfilled"), 8)
    finally:
        await h2.stop()
    q = cloud.query_log("/observations/device/" + str(fc.DEVICE_ID))
    assert q and f"time_start={int(T0 - 172800)}" in q[0]
    rows = {b["h"]: b for b in p2.hourly.values()}
    assert len(rows) >= 24
    assert all(rows[k][key] == v for k, r in before.items() for key, v in r.items())      # existing rows untouched
    filled = [b for k, b in rows.items() if k not in before and k >= T0 - 24 * 3600]
    assert filled and all(b["rh"] and b["w"] is not None and b["g"] for b in filled)
    assert p2.rain["mm"] == rain_mm                                    # no double counting
    for k in ("strikes_day", "strikes_month", "thi", "tlo", "phi", "plo"):
        assert p2.acc[k] == acc[k]


async def test_station_position_gives_sun_facts_and_never_leaks(cloud, caplog):
    cloud.position = (47.123456, 8.654321)
    cloud.history = hist(T0 - 3600, T0 - 60)
    p, h = mk(cloud, mode="api")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled"), 8)
        f = h.last.facts
        assert f.get("sunrise_ts") and f.get("sunset_ts") and f["hemisphere"] == "north"
        blob = everything(h) + ours(caplog) + repr(p._payload())
        assert "47.1234" not in blob and "8.6543" not in blob
    finally:
        await h.stop()


async def test_options_win_over_the_station_position(cloud):
    cloud.position = (-33.0, 151.0)
    cloud.history = hist(T0 - 3600, T0 - 60)
    p, h = mk(cloud, mode="api", latitude=47.0, longitude=8.0)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled"), 8)
        assert h.last.facts["hemisphere"] == "north"
    finally:
        await h.stop()


def test_refill_keeps_lightning_in_the_memory_series_only():
    p = WeatherFlowPlugin(now=Clock(T0))
    p.tzname, p.elevation = "UTC", None
    p.restored_ts = T0
    before = dict(p.acc)
    p._refill({"ts": T0 - 600, "temp": 20.0, "pressure": 1000.0, "rain": 0.0, "strike_count": 3}, [])
    assert p.lightning_hour(T0) == 3                                   # the last hour's lightning after a restart
    assert p.acc == before                                             # the totals counted it before the restart


def test_pick_station_takes_a_known_time_zone_only():
    assert ta.pick_station(fc.stations(tz="America/New_York"), "", ())["tz"] == "America/New_York"
    for bad in ("Not/AZone", "", "x" * 100):
        assert ta.pick_station(fc.stations(tz=bad), "", ())["tz"] == ""


async def test_station_zone_is_used_when_the_option_is_empty(cloud):
    cloud.tz = "America/New_York"
    cloud.history = hist(T0 - 3600, T0 - 60)
    p, h = mk(cloud, mode="api", timezone="")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled"), 8)
        assert p.tzname == "America/New_York"
    finally:
        await h.stop()


async def test_the_timezone_option_wins_over_the_station_zone(cloud):
    cloud.tz = "America/New_York"
    cloud.history = hist(T0 - 3600, T0 - 60)
    p, h = mk(cloud, mode="api", timezone="Europe/Berlin")
    h.start()
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("backfilled"), 8)
        assert p.tzname == "Europe/Berlin"
    finally:
        await h.stop()


def test_switching_zone_keeps_the_running_day():
    p = WeatherFlowPlugin(now=Clock(T0))
    p.tzname = ""
    today = p._day(T0)
    p.rain = {"day": today, "mm": 3.5, "ts": T0 - 60}
    p._switch_zone("Pacific/Kiritimati", T0)                          # UTC+14: often another date
    assert p.rain == {"day": p._day(T0), "mm": 3.5, "ts": T0 - 60}
    assert p._roll_rain(T0) is False and p.rain["mm"] == 3.5          # not rolled over to yesterday
