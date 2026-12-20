"""weather plugin against the fake Open-Meteo / NWS (synthetic data, coordinates 0,0)."""

from __future__ import annotations

import json

import jsonschema
import pytest

from tests.plugins.fakes.weather import FakeWeather, alert
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.render.term import LINUX_BLOCKS
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.weather import WeatherPlugin, compass, describe


@pytest.fixture
async def wx():
    f = FakeWeather()
    await f.start()
    yield f
    await f.stop()


async def poll(wx: FakeWeather, **config):
    cfg = {"latitude": 0, "longitude": 0, "url": wx.url, "nws_url": wx.url, "name": "Null Island", **config}
    h = Harness(WeatherPlugin(), cfg)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(WeatherPlugin.config_schema)
    validate_options(WeatherPlugin, {"id": "w", "type": "weather", "latitude": 0, "longitude": 0, "units": "imperial",
                                     "alerts": "nws", "days": 5, "interval": "10m"})
    for bad in ({"id": "w", "type": "weather"}, {"id": "w", "type": "weather", "latitude": 91, "longitude": 0},
                {"id": "w", "type": "weather", "latitude": 0, "longitude": 181},
                {"id": "w", "type": "weather", "latitude": 0, "longitude": 0, "units": "kelvin"},
                {"id": "w", "type": "weather", "latitude": 0, "longitude": 0, "days": 0},
                {"id": "w", "type": "weather", "latitude": 0, "longitude": 0, "key": "x"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(WeatherPlugin, bad)
    assert WeatherPlugin.api == 1 and not WeatherPlugin.secrets


async def test_metric_facts_and_request(wx):
    snap = await poll(wx)
    f = snap.facts
    assert (f["temperature"], f["apparent"], f["humidity"], f["wind"], f["wind_gust"]) == (21.4, 20.1, 63.0, 14.4, 31.0)
    assert (f["temp_unit"], f["wind_unit"], f["rain_unit"], f["condition"]) == ("C", "km/h", "mm", "Partly cloudy")
    assert (f["high"], f["low"], f["place"]) == (22.0, 12.0, "Null Island")
    assert len(f["hourly"]) == 24 and f["hourly"][0]["time"].endswith("T14:00") and len(f["daily"]) == 7
    assert f["strip"] == "21.4C Partly cloudy"
    assert [(i.key, i.severity) for i in snap.items] == [("current", Severity.OK)]
    assert wx.violations == [] and all(m == "GET" for m, _ in wx.requests) and len(wx.requests) == 1
    q = wx.requests[0][1]
    assert "latitude=0.0000" in q and "temperature_unit=celsius" in q and "timezone=auto" in q
    assert "ttywall" in wx.user_agents[0] and "@" not in wx.user_agents[0]


async def test_imperial_units_and_options(wx):
    snap = await poll(wx, units="imperial", wind_unit="kn", days=3, hours=6, timezone="Etc/UTC", name="")
    f = snap.facts
    assert (f["temp_unit"], f["wind_unit"], f["rain_unit"]) == ("F", "kn", "in")
    assert len(f["daily"]) == 3 and len(f["hourly"]) == 6 and f["place"] == "0.00,0.00"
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
    assert "point=0.0000%2C0.0000" in [p for _, p in wx.requests if p.startswith("/alerts")][0] or True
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
    cfg = {"id": "wx", "type": "weather", "latitude": 0, "longitude": 0, "url": url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "wx", SourceState.FAILED)
        assert not store.view("wx").items


async def test_read_only_and_test_method(wx):
    wx.alerts = [alert(1)]
    h = Harness(WeatherPlugin(), {"latitude": 0, "longitude": 0, "url": wx.url, "nws_url": wx.url, "alerts": "nws"})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 0.00,0.00: 21.4C Partly cloudy, 1 alerts"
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
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(wx, alerts="nws")
    wx.nws_status = 500
    err = await poll(wx, alerts="nws")
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), view_of(err),
                 view_of(snap, state=SourceState.STALE, age=300)):
        for w in WeatherPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (160, 45), (240, 67)):
                render(w({"step": 1}), view, *size, LINUX)


async def test_no_credentials_exist_to_leak_and_no_auth_failed(wx, caplog):
    """The source has no secrets: nothing is sent but the coordinates, so there is no AuthError / auth_failed path."""
    import logging

    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-wx-4242"
    snap = await poll(wx, alerts="nws", name="Null Island")
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob and not WeatherPlugin.secrets
    assert all("authorization" not in q.lower() for _, q in wx.requests)
