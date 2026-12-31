"""weather plugin against the fake Open-Meteo / NWS (synthetic data, coordinates 0,0)."""

from __future__ import annotations

import asyncio
import json

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.weather import FakeWeather, alert
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.render.term import LINUX_BLOCKS
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Item, Severity, Snapshot
from ttywall.plugins._common import private_url
from ttywall.plugins.base import validate_options
from ttywall.plugins.weather import WeatherPlugin, compass, describe, forecast_items


@pytest.fixture
async def wx():
    f = FakeWeather()
    await f.start()
    yield f
    await f.stop()


LOC = "0,0"


async def poll(wx: FakeWeather, location: str | None = LOC, **config):
    cfg = {"url": wx.url, "nws_url": wx.url, "name": "Null Island", **config}
    h = Harness(WeatherPlugin(), cfg, secrets={"location": location} if location is not None else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(WeatherPlugin.config_schema)
    validate_options(WeatherPlugin, {"id": "w", "type": "weather", "units": "imperial", "location_env": "WX_LOC",
                                     "alerts": "nws", "days": 5, "interval": "10m"})
    for bad in ({"id": "w", "type": "weather", "latitude": 0, "longitude": 0},  # the place is a secret, not an option
                {"id": "w", "type": "weather", "units": "kelvin"}, {"id": "w", "type": "weather", "days": 0},
                {"id": "w", "type": "weather", "key": "x"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(WeatherPlugin, bad)
    assert WeatherPlugin.api == 1 and set(WeatherPlugin.secrets) == {"location", "api_key", "alert_area"}


async def test_a_customer_key_is_sent_to_open_meteo_only(wx, monkeypatch):
    """#785: the commercial key. With the default URL it goes to the customer host; a server of your own keeps its URL."""
    import ttywall.plugins._openmeteo as om
    monkeypatch.setitem(om.HOSTS, "customer_forecast", wx.url)
    h = Harness(WeatherPlugin(), {"nws_url": wx.url, "alerts": "nws"}, secrets={"location": LOC, "api_key": "ZZ-KEY"})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    sent = {p.split("?")[0]: p for _, p in wx.requests}
    assert "apikey=ZZ-KEY" in sent["/v1/forecast"] and "apikey" not in sent["/alerts/active"]
    assert "ZZ-KEY" not in str(dict(snap.facts)) + str(snap.items)
    own = Harness(WeatherPlugin(), {"url": "http://mirror.example.com"}, secrets={"api_key": "ZZ-KEY"})
    assert own.plugin._open_meteo(own.ctx, "forecast", "url", "https://api.open-meteo.com") == (
        "http://mirror.example.com", {"apikey": "ZZ-KEY"})
    await own.sessions.close()


async def test_a_key_refused_for_air_quality_only_keeps_the_weather(wx, monkeypatch):
    plugin = WeatherPlugin()
    get = plugin._get

    async def refuse_air(ctx, what, *args):
        if what == "Open-Meteo air quality":
            raise AuthError(f"{what} rejected the API key")
        return await get(ctx, what, *args)

    monkeypatch.setattr(plugin, "_get", refuse_air)
    h = Harness(plugin, {"url": wx.url, "air_quality": True}, secrets={"location": LOC})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert "temperature" in snap.facts and "API key" in snap.facts["air_error"]


async def test_metric_facts_and_request(wx):
    snap = await poll(wx)
    f = snap.facts
    assert (f["credit"], f["licence"], f["credit_required"]) == ("Open-Meteo.com", "CC BY 4.0", True)     # #805
    assert (f["temperature"], f["apparent"], f["humidity"], f["wind"], f["wind_gust"]) == (21.4, 20.1, 63.0, 14.4, 31.0)
    assert (f["temp_unit"], f["wind_unit"], f["rain_unit"], f["condition"]) == ("C", "km/h", "mm", "Partly cloudy")
    assert (f["high"], f["low"], f["place"]) == (22.0, 12.0, "Null Island")
    assert len(f["hourly"]) == 24 and f["hourly"][0]["time"].endswith("T14:00") and len(f["daily"]) == 7
    assert [r["is_day"] for r in f["hourly"][:7]] == [True] * 6 + [False]         # 14:00 to 20:00, each hour its own (#922)
    assert f["strip"] == "21C Partly cloudy"
    assert [(i.key, i.severity) for i in snap.items] == [("current", Severity.OK)]
    assert wx.violations == [] and all(m == "GET" for m, _ in wx.requests) and len(wx.requests) == 1
    q = wx.requests[0][1]
    assert "latitude=0.0000" in q and "temperature_unit=celsius" in q and "timezone=auto" in q
    assert "ttywall" in wx.user_agents[0] and "@" not in wx.user_agents[0]


def test_rain_in_inches_keeps_two_decimals():
    body = {"current": {"time": "2026-12-17T14:00", "temperature_2m": 50, "precipitation": 0.04},
            "hourly": {"time": []},
            "daily": {"time": ["2026-12-17"], "weather_code": [61], "temperature_2m_max": [52], "temperature_2m_min": [40],
                      "precipitation_sum": [0.043], "precipitation_probability_max": [80]}}
    for units, amount in (("imperial", 0.04), ("metric", 0.0)):
        f = WeatherPlugin()._facts(body, units, "mph", 24, 7, "Null Island")
        assert (f["precipitation"], f["rain_today"], f["daily"][0]["rain"]) == (amount,) * 3
    f = WeatherPlugin()._facts(body, "imperial", "mph", 24, 7, "Null Island")
    view = view_of(Snapshot(items=(Item("current", "now"),), facts=f))
    assert "rain 0.04 in  today 0.04 in  80% chance" in render(WeatherPlugin.widgets["current"]({}), view, 60, 8, LINUX_BLOCKS)


async def test_imperial_units_and_options(wx):
    snap = await poll(wx, units="imperial", wind_unit="kn", days=3, hours=6, timezone="Etc/UTC", name="")
    f = snap.facts
    assert (f["temp_unit"], f["wind_unit"], f["rain_unit"]) == ("F", "kn", "in")
    assert len(f["daily"]) == 3 and len(f["hourly"]) == 6 and f["place"] == "Weather"
    q = wx.requests[0][1]
    assert "temperature_unit=fahrenheit" in q and "wind_speed_unit=kn" in q and "precipitation_unit=inch" in q
    assert "timezone=Etc%2FUTC" in q or "timezone=Etc/UTC" in q


async def test_no_alerts_requested_by_default(wx):
    await poll(wx)
    assert not any(p.startswith("/alerts") for _, p in wx.requests)


async def test_nws_alerts_appear_and_clear(wx):
    wx.alerts = [alert(1, "Severe"), alert(2, "Extreme"), alert(3, "Minor"), alert(4, "Severe", status="Test")]
    snap = await poll(wx, alerts="nws")
    alerts = [i for i in snap.items if i.key.startswith("alert/")]
    assert sorted(i.severity for i in alerts) == [Severity.INFO, Severity.WARN, Severity.CRIT]
    assert snap.facts["alerts"] == 3 and all(i.since for i in alerts)
    nws = [p for _, p in wx.requests if p.startswith("/alerts")][0]
    assert "point=0.0000%2C0.0000" in nws or "point=0.0000,0.0000" in nws
    mapped = await poll(wx, alerts="nws", alert_severity={"minor": "ok", "severe": "crit"})
    assert sorted(i.severity for i in mapped.items if i.key.startswith("alert/")) == [Severity.CRIT, Severity.CRIT]
    wx.alerts = []
    cleared = await poll(wx, alerts="nws")
    assert [i.key for i in cleared.items] == ["current"] and cleared.facts["alerts"] == 0
    assert wx.violations == []


async def test_nws_failure_keeps_the_weather_and_flags_alerts(wx):
    wx.nws_status = 503
    snap = await poll(wx, alerts="nws")
    keys = {i.key: i for i in snap.items}
    assert keys["current"].severity is Severity.OK and keys["alerts"].severity is Severity.UNKNOWN
    assert "503" in snap.facts["alerts_error"]
    wx.nws_status, wx.nws_raw = None, "{}"
    assert (await poll(wx, alerts="nws")).items[-1].severity is Severity.UNKNOWN


async def test_unreachable_and_bad_answers_raise(wx):
    wx.status_override = 400
    with pytest.raises(ConnectionError, match="400.*Latitude"):
        await poll(wx)
    wx.reason = "Cannot use latitude 0.0000 here"  # an echoed coordinate never reaches the error text
    with pytest.raises(ConnectionError) as e:
        await poll(wx)
    assert "0.0000" not in str(e.value) and "latitude" in str(e.value)
    wx.status_override = 429
    with pytest.raises(ConnectionError, match="429"):
        await poll(wx)
    wx.status_override = None
    for raw in ("<html>x</html>", "[]", "{}", '{"current": {"time": "t"}}', '{"current": {"time": "2026-12-17T14:00", "temperature_2m": "hot"}}',
                '{"current": {"time": "2026-12-17T14:00", "temperature_2m": 1}}'):
        wx.raw = raw
        with pytest.raises(ValueError):
            await poll(wx)


async def test_scheduler_failed_when_unreachable(wx):
    url = wx.url
    await wx.stop()
    cfg = {"id": "wx", "type": "weather", "url": url, "location_env": "TTYWALL_TEST_WX_LOC"}
    async with scheduled(Clock(), cfg, {"TTYWALL_TEST_WX_LOC": LOC}) as store:
        await wait_state(store, "wx", SourceState.FAILED)
        assert not store.view("wx").items
        assert "Cannot connect" in (store.view("wx").status.last_error or "")


async def test_read_only_and_test_method(wx):
    wx.alerts = [alert(1)]
    h = Harness(WeatherPlugin(), {"url": wx.url, "nws_url": wx.url, "alerts": "nws"}, secrets={"location": LOC})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Weather: 21C Partly cloudy, 1 alerts"
    finally:
        await h.sessions.close()
    assert wx.violations == [] and {m for m, _ in wx.requests} == {"GET"}


def test_codes_and_compass():
    assert describe(95)[1] == "TSTM" and describe(None)[0] == "Unknown" and describe(1234)[1] == "?"
    assert [compass(d) for d in (0, 45, 90, 315, 359, None)] == ["N", "NE", "E", "NW", "N", ""]
    assert all(c.isascii() for v in __import__("ttywall.plugins.weather", fromlist=["_CODES"])._CODES.values() for c in v[1])


async def test_widget_golden_frames(wx):
    wx.alerts = [alert(1, "Severe")]
    view = view_of(await poll(wx, alerts="nws"))
    for name in ("current", "hourly", "daily", "problems"):
        check_golden(f"weather_{name}", WeatherPlugin.widgets[name]({}), view, SIZES + (("160x45", 160, 45, (LINUX_BLOCKS,)),))


async def test_widgets_survive_tiny_empty_and_stale_views(wx):
    from ttywall.render.term import LINUX

    snap = await poll(wx, alerts="nws")
    wx.nws_status = 500
    err = await poll(wx, alerts="nws")
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), view_of(err),
                 view_of(snap, state=SourceState.STALE, age=300)):
        for w in WeatherPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (160, 45), (240, 67)):
                render(w({"step": 1}), view, *size, LINUX)


async def test_location_secret_never_leaks(wx, caplog):
    """The place is the secret: it reaches Open-Meteo/NWS as coordinates and nothing else (facts, items, logs,
    widgets, test text, error texts)."""
    import logging

    from ttywall.render.term import LINUX

    caplog.set_level(logging.DEBUG)
    loc = "12.3456,-65.4321"  # the marker: a synthetic place
    wx.alerts = [alert(1)]
    snap = await poll(wx, location=loc, alerts="nws", name="")
    assert any("12.3456" in q for _, q in wx.requests)
    view = view_of(snap)
    screens = "".join(str(render(w({}), view, 160, 45, LINUX)) for w in WeatherPlugin.widgets.values())
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + screens
    blob += "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access"))  # the fake's
    for part in ("12.3", "65.4", "12.35", "65.43"):
        assert part not in blob
    assert all("authorization" not in q.lower() for _, q in wx.requests)


@pytest.mark.parametrize("path", ["/v1/forecast", "/v1/air-quality", "/alerts/active"])
async def test_redirect_loop_does_not_leak_the_place(wx, path):
    wx.redirect = {path}

    async def run():
        return await poll(wx, location="12.3456,65.4321", air_url=wx.url, air_quality=True, alerts="nws")

    if path == "/v1/forecast":
        with pytest.raises(ConnectionError) as e:
            await run()
        text = str(e.value)
    else:  # the weather is still good; the failure is reported as text
        snap = await run()
        text = snap.facts["air_error" if path == "/v1/air-quality" else "alerts_error"]
    assert "TooManyRedirects" in text
    assert "12.3" not in text and "65.4" not in text


async def test_connection_timeout_does_not_quote_the_url(monkeypatch):
    """aiohttp's connect timeout names the whole URL; the helper keeps only the error type."""

    async def never(self, *args, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(aiohttp.TCPConnector, "_create_connection", never)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20, connect=0.05)) as s:
        with pytest.raises(ConnectionError) as e, private_url("Open-Meteo"):
            await s.get("http://192.0.2.1/v1/forecast", params={"latitude": "12.3456"})
    assert type(e.value) is ConnectionError
    assert str(e.value) == "Open-Meteo request failed (ConnectionTimeoutError)"


async def test_location_missing_or_bad_fails_without_quoting_it(wx):
    """No login exists, so nothing is ever AuthError (auth_failed): a missing or bad location fails the source."""
    with pytest.raises(ValueError, match="not set") as e:
        await poll(wx, location=None)
    assert not isinstance(e.value, AuthError)
    for bad in ("12.5;7", "95,7", "12.5,nan", "x"):
        with pytest.raises(ValueError) as e:
            await poll(wx, location=bad)
        assert "12.5" not in str(e.value) and "95" not in str(e.value)
    assert wx.requests == []


async def test_air_quality_is_off_by_default_and_reads_pollen(wx):
    snap = await poll(wx, air_url=wx.url)
    assert "aqi" not in snap.facts and not wx.air_queries
    snap = await poll(wx, air_url=wx.url, air_quality=True)
    f = snap.facts
    assert (f["aqi"], f["aqi_scale"], f["pm2_5"], f["pm10"], f["ozone"], f["no2"], f["so2"]) == (34.0, "eu", 9.4, 18.2, 71.0, 12.5, 3.1)
    assert (f["pollen_tree"], f["pollen_grass"]) == (16.0, 55.0) and "pollen_weed" not in f
    assert wx.air_queries[0]["current"].startswith("european_aqi,") and set(wx.air_queries[0]) == {"latitude", "longitude", "current"}
    us = await poll(wx, air_url=wx.url, air_quality=True, aqi_scale="us")
    assert (us.facts["aqi"], us.facts["aqi_scale"]) == (61.0, "us")


async def test_air_quality_failure_keeps_the_weather(wx):
    wx.air_status = 503
    snap = await poll(wx, air_url=wx.url, air_quality=True)
    assert snap.facts["temperature"] == 21.4 and "503" in snap.facts["air_error"] and "aqi" not in snap.facts
    wx.air_status, wx.air_current = None, {"european_aqi": "x"}
    snap = await poll(wx, air_url=wx.url, air_quality=True)
    assert "aqi" not in snap.facts and snap.facts["temperature"] == 21.4


async def test_location_as_grid_square(wx):
    snap = await poll(wx, location="JJ00aa")
    assert snap.items or snap.facts


async def test_forecast_thresholds_are_opt_in_items(wx):
    snap = await poll(wx)
    assert [i.key for i in snap.items] == ["current"]
    snap = await poll(wx, warn_temp_above=20, crit_temp_above=40, warn_temp_below=-10, warn_wind=20, crit_wind=24,
                      warn_gust=100, warn_rain=1.0)
    k = {i.key: i for i in snap.items if i.key.startswith("forecast/")}
    assert {key: i.severity for key, i in k.items()} == {
        "forecast/heat": Severity.WARN, "forecast/cold": Severity.OK, "forecast/wind": Severity.CRIT,
        "forecast/gust": Severity.OK, "forecast/rain": Severity.WARN}
    assert k["forecast/heat"].detail.endswith("(next 24 h)") and " C at " in k["forecast/heat"].detail
    assert k["forecast/rain"].detail == f"{sum(h.get('rain', 0) for h in snap.facts['hourly']):.1f} mm (next 24 h)"
    assert all(i.labels["kind"] == "forecast" for i in k.values()) and "alerts" not in snap.facts


def test_forecast_window_and_missing_values():
    facts = {"temp_unit": "C", "hourly": [{"time": "2026-12-17T14:00", "temp": 1.0}, {"time": "2026-12-17T15:00", "temp": -5.0}]}
    [item] = forecast_items({"warn_temp_below": 0}, facts)
    assert item.severity is Severity.WARN and item.detail == "-5.0 C at 15:00 (next 2 h)"
    [item] = forecast_items({"warn_temp_below": 0, "warn_hours": 1}, facts)
    assert item.severity is Severity.OK
    rain = {"rain_unit": "mm", "hourly": [{"time": "2026-12-17T14:00", "rain": 0.1}] * 10}
    [item] = forecast_items({"warn_rain": 1.0}, rain)
    assert item.severity is Severity.WARN and item.detail == "1.0 mm (next 10 h)"
    [item] = forecast_items({"warn_gust": 50}, facts)
    assert item.severity is Severity.UNKNOWN


async def test_nws_event_filter(wx):
    wx.alerts = [alert(1), alert(2), alert(3)]
    keys = lambda snap: sorted(i.title for i in snap.items if i.key.startswith("alert/"))  # noqa: E731
    assert len(keys(await poll(wx, alerts="nws"))) == 3
    assert keys(await poll(wx, alerts="nws", nws_events=["synthetic warning 1", "*3"])) == [
        "Synthetic Warning 1", "Synthetic Warning 3"]
    assert keys(await poll(wx, alerts="nws", nws_events=["synthetic*"], nws_events_ignore=["*2"])) == [
        "Synthetic Warning 1", "Synthetic Warning 3"]
    assert keys(await poll(wx, alerts="nws", nws_events=["Tornado Warning"])) == []
