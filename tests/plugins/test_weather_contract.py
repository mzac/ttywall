"""The weather data contract (#587): names, aliases, conditions, and the three sources against it."""

from __future__ import annotations

import pytest

from tests.plugins.fakes.weather import FakeWeather
from tests.plugins.harness import Harness
from ttywall.plugins import _weather as wx
from ttywall.plugins.homeassistant import HomeAssistantPlugin
from ttywall.plugins.weather import WeatherPlugin
from ttywall.plugins.weatherflow import WeatherFlowPlugin


def test_alias_fills_both_sides():
    f = wx.alias({"apparent": 3.0, "high": 9.0, "tendency_code": 2})
    assert f["feels_like"] == 3.0 and f["temp_high"] == 9.0 and f["pressure_tendency"] == 2
    assert wx.get({"apparent": 1.5}, "feels_like") == 1.5 and wx.get({}, "feels_like", "x") == "x"
    assert wx.alias({"feels_like": 4.0})["apparent"] == 4.0


def test_conditions_are_a_closed_set():
    assert wx.condition_from_wmo(0) == "clear" and wx.condition_from_wmo(65) == "heavy_rain"
    assert wx.condition_from_wmo(999) == "unknown" and wx.condition_from_wmo(None) == "unknown"
    assert wx.condition_from_ha("partlycloudy") == "partly_cloudy" and wx.condition_from_ha("zzz") == "unknown"
    assert set(wx.CONDITION_LABELS) == set(wx.CONDITIONS)
    assert {*wx._WMO.values(), *wx._HA.values()} <= set(wx.CONDITIONS)


def test_declarations_use_known_fields():
    for cls in (WeatherFlowPlugin, WeatherPlugin, HomeAssistantPlugin):
        assert "weather" in cls.provides
        assert wx.declared_fields(cls) <= set(wx.FIELDS), cls.name
        assert set(LEGACY_NAMES) | set(wx.FIELDS) >= wx.declared_fields(cls)


LEGACY_NAMES = tuple(wx.LEGACY)


def test_check_facts_finds_problems():
    assert wx.check_facts({"temperature": 1, "temp_unit": "C"}, {"temperature"}) == []
    assert wx.check_facts({"temperature": 1}, {"temperature"}) == ["temperature is published without temp_unit"]
    assert wx.check_facts({"uv": 1}, {"temperature"}) == ["uv is published but not in weather_fields"]
    assert wx.check_facts({"condition_code": "x"}, {"condition_code"})


@pytest.fixture
async def fake():
    f = FakeWeather()
    await f.start()
    yield f
    await f.stop()


async def test_open_meteo_fills_the_contract(fake):
    h = Harness(WeatherPlugin(), {"url": fake.url, "nws_url": fake.url, "name": "Null Island"}, secrets={"location": "0,0"})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    f = snap.facts
    assert f["feels_like"] == f["apparent"] and f["temp_high"] == f["high"] and f["temp_low"] == f["low"]
    assert f["condition_code"] in wx.CONDITIONS and f["pressure_unit"] == "hPa"
    assert isinstance(f["observed_ts"], int)
    assert not [p for p in wx.check_facts(f, WeatherPlugin.weather_fields) if "published without" in p]
    assert not [k for k in f if k in wx.FIELDS and k not in WeatherPlugin.weather_fields and f[k] is not None]


def test_home_assistant_weather_entity():
    from ttywall.plugins.homeassistant import _State

    pl = HomeAssistantPlugin()
    attrs = {"temperature": 12.5, "temperature_unit": "°C", "humidity": 70, "pressure": 1012, "pressure_unit": "hPa",
             "wind_speed": 20, "wind_speed_unit": "km/h", "wind_bearing": 270, "visibility": 10, "visibility_unit": "km",
             "dew_point": 7.0}
    st = _State("partlycloudy", attrs)
    pl._states = {"weather.home": st}
    pl._forecasts = {"weather.home": {"daily": [{"datetime": "2026-01-02", "condition": "rainy", "temperature": 9,
                                                 "templow": 3, "precipitation_probability": 60}]}}
    f = pl._weather_contract("weather.home")
    assert f["temperature"] == 12.5 and f["temp_unit"] == "C" and f["wind_unit"] == "km/h" and f["wind_dir"] == 270
    assert f["condition_code"] == "partly_cloudy" and f["temp_high"] == 9
    assert f["daily"][0]["code"] == "rain" and f["daily"][0]["high"] == 9
    assert not wx.check_facts(f, HomeAssistantPlugin.weather_fields)
    assert pl._weather_contract("") == {}
