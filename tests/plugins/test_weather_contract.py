"""The weather data contract (#587): names, aliases, conditions, and the three sources against it."""

from __future__ import annotations

import pytest

from tests.plugins.fakes.weather import FakeWeather
from tests.plugins.harness import Harness
from ttywall.plugins import _weather as wx
from ttywall.plugins.homeassistant import HomeAssistantPlugin
from ttywall.plugins.metno import MetNoPlugin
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
    for cls in (WeatherFlowPlugin, WeatherPlugin, HomeAssistantPlugin, MetNoPlugin):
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
    assert f["is_day"] is True and wx.daylight(f, 0) is True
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
    assert wx.daylight(f, 0) is None                                  # partly cloudy says neither
    for state, day in (("sunny", True), ("clear-night", False)):
        pl._states = {"weather.home": _State(state, attrs)}
        assert wx.daylight(pl._weather_contract("weather.home"), 0) is day
    pl._forecasts["weather.home"]["hourly"] = [{"datetime": "2026-01-02T12:00:00+00:00", "condition": c}
                                               for c in ("sunny", "clear-night", "partlycloudy")]
    rows = pl._weather_contract("weather.home")["hourly"]
    assert [r.get("is_day") for r in rows] == [True, False, None]     # the same for each forecast hour (#922)
    assert not wx.check_facts(f, HomeAssistantPlugin.weather_fields)
    assert pl._weather_contract("") == {}


def test_home_assistant_weather_sensors():
    """#587: sensor entities mapped to contract fields win over the weather entity; units from the sensor."""
    from ttywall.plugins.homeassistant import _State

    pl = HomeAssistantPlugin()
    pl._states = {
        "weather.home": _State("rainy", {"temperature": 12.5, "temperature_unit": "°C", "humidity": 70,
                                         "wind_speed": 20, "wind_speed_unit": "km/h"}),
        "sensor.station_temp": _State("11.0", {"unit_of_measurement": "°C"}),
        "sensor.station_rain_rate": _State("1.2", {"unit_of_measurement": "mm/h"}),
        "sensor.station_rain_today": _State("3.4", {"unit_of_measurement": "mm"}),
        "sensor.station_wind": _State("5", {"unit_of_measurement": "m/s"}),
        "sensor.station_gust": _State("30", {"unit_of_measurement": "mph"}),    # differs from the wind sensor: left out
        "sensor.station_uv": _State("unavailable", {}),
    }
    sensors = {"temperature": "sensor.station_temp", "rain_rate": "sensor.station_rain_rate",
               "rain_today": "sensor.station_rain_today", "wind": "sensor.station_wind",
               "wind_gust": "sensor.station_gust", "uv": "sensor.station_uv", "lightning_dist": "sensor.missing"}
    f = pl._weather_contract("weather.home", sensors)
    assert f["temperature"] == 11.0 and f["temp_unit"] == "C" and f["humidity"] == 70
    assert f["rain_rate"] == 1.2 and f["rain_today"] == 3.4 and f["rain_unit"] == "mm"
    assert f["wind"] == 5.0 and f["wind_unit"] == "m/s" and "wind_gust" not in f and "uv" not in f
    assert f["condition_code"] == "rain"
    assert not wx.check_facts(f, HomeAssistantPlugin.weather_fields)
    # sensors alone, no weather entity
    g = pl._weather_contract("", {"humidity": "sensor.h", "temperature": "sensor.station_temp"})
    assert g == {"temperature": 11.0, "temp_unit": "C"}
    pl._states["sensor.h"] = _State("55", {"unit_of_measurement": "%"})
    assert pl._weather_contract("", {"humidity": "sensor.h"}) == {"humidity": 55.0}
    # a sensor in another unit than the entity drops the entity's values of that group (no conversion in a source)
    pl._states["sensor.f"] = _State("52", {"unit_of_measurement": "°F"})
    h = pl._weather_contract("weather.home", {"dew_point": "sensor.f"})
    assert h["dew_point"] == 52.0 and h["temp_unit"] == "F" and "temperature" not in h


def test_merge_fills_missing_fields_from_fallbacks():
    """#587: a weather page's fallback sources fill the fields its source lacks, only in agreeing units."""
    tempest = {"temperature": 10.0, "temp_unit": "C", "wind": 3.0, "wind_unit": "m/s", "wind_2min": 2.0,
               "apparent": 8.0}
    meteo = {"temperature": 99.0, "temp_unit": "C", "humidity": 60, "cloud_cover": 40, "pressure": 1010.0,
             "pressure_unit": "hPa", "wind_gust": 30.0, "wind_unit": "km/h", "daily": [{"date": "2026-01-02"}],
             "rain_unit": "mm", "other": "x"}
    ha = {"wind_gust": 7.0, "wind_unit": "m/s", "uv": 3}
    m = wx.merge(tempest, meteo, ha)
    assert m["temperature"] == 10.0 and m["feels_like"] == 8.0 == m["apparent"] and m["wind_2min"] == 2.0
    assert m["humidity"] == 60 and m["cloud_cover"] == 40 and m["pressure"] == 1010.0 and m["pressure_unit"] == "hPa"
    assert m["wind_gust"] == 7.0 and m["wind_unit"] == "m/s" and m["uv"] == 3
    assert m["daily"] == [{"date": "2026-01-02"}] and m["rain_unit"] == "mm"
    assert "other" not in m
    assert wx.merge({}, meteo)["temperature"] == 99.0
    # values without a unit in the result: nothing of that group is mixed in
    assert "dew_point" not in wx.merge({"temperature": 5.0}, {"dew_point": 1.0, "temp_unit": "C"})
    assert wx.unit_key("°C") == "c" and wx.unit_key("mm/h") == "mm" and wx.unit_key("km/h") == "km/h"


async def test_open_meteo_pressure_tendency(fake):
    h = Harness(WeatherPlugin(), {"url": fake.url, "nws_url": fake.url}, secrets={"location": "0,0"})
    try:
        f = (await h.plugin.poll(h.ctx)).facts
    finally:
        await h.sessions.close()
    assert f["pressure_tendency"] == 2 and f["pressure_trend"] == 1.5   # synthetic: steady rise 1014.8 -> 1016.3
    assert len(f["hourly"]) == 24 and f["hourly"][0]["time"].endswith("T14:00")  # the past hours are not forecast rows


def test_tendency_from_series():
    assert wx.tendency_from_series(1010, 1012, 1014)[0] in (1, 2, 3)
    assert wx.tendency_from_series(1010.0, 1010.0, 1010.05) == (4, 0.05)
    assert wx.tendency_from_series(None, 1, 2) == (None, None)
    assert wx.tendency_from_series(1010, True, 1012) == (None, None)


def test_open_meteo_tendency_needs_all_hours():
    block = {"time": ["2026-12-17T11:00", "2026-12-17T12:00", "2026-12-17T13:00", "2026-12-17T14:00"],
             "pressure_msl": [1016.0, 1015.0, None, 1013.0]}
    assert WeatherPlugin._tendency(block, "2026-12-17T14:15") == (None, None)       # a null hour: nothing guessed
    block["pressure_msl"][2] = 1014.0
    assert WeatherPlugin._tendency(block, "2026-12-17T14:15") == (7, -3.0)          # steady fall
    assert WeatherPlugin._tendency({"time": block["time"]}, "2026-12-17T14:15") == (None, None)  # no pressure column


async def test_home_assistant_pressure_tendency():
    """#587: a mapped pressure sensor's 3 hour history gives the trend and WMO tendency, in the sensor's unit."""
    from ttywall.plugins.homeassistant import _State

    now = 1_000_000.0
    sensors = {"pressure": "sensor.p"}
    rows = [{"s": "1008.0", "lu": now - 3 * 3600}, {"s": "1009.0", "lu": now - 5400}, {"s": "1011.0", "lu": now - 60}]
    asked = []

    class Conn:
        async def call(self, msg):
            asked.append(msg)
            return {"sensor.p": rows}

    class Ctx:
        config = {"weather_sensors": sensors}

    pl = HomeAssistantPlugin(now=lambda: now)
    pl._states = {"sensor.p": _State("1011.0", {"unit_of_measurement": "hPa"})}
    await pl._prefill_pressure(Ctx(), Conn())
    assert asked[0]["type"] == "history/history_during_period" and asked[0]["entity_ids"] == ["sensor.p"]
    f = pl._weather_contract("", sensors)
    assert f["pressure_trend"] == 3.0 and f["pressure_tendency"] in (1, 2, 3)
    assert not wx.check_facts(f, HomeAssistantPlugin.weather_fields)
    # less than 3 hours of history: blank, not guessed
    del rows[0]
    await pl._prefill_pressure(Ctx(), Conn())
    g = pl._weather_contract("", sensors)
    assert "pressure_trend" not in g and "pressure_tendency" not in g
    # inHg: the thresholds are applied in hPa, the change is given back in inHg
    rows[:] = [{"s": "29.80", "lu": now - 4 * 3600}, {"s": "29.71", "lu": now - 100}]
    pl._states["sensor.p"] = _State("29.71", {"unit_of_measurement": "inHg"})
    await pl._prefill_pressure(Ctx(), Conn())
    h = pl._weather_contract("", sensors)
    assert h["pressure_trend"] == -0.09 and h["pressure_tendency"] in (6, 7, 8)
    # later states extend the history
    pl._pressure_sample("sensor.p", "29.75", now - 10)
    assert pl._pressure["sensor.p"][-1] == (now - 10, 29.75)
    pl._states["sensor.p"] = _State("unavailable", {})
    assert pl._weather_contract("", sensors) == {}


def test_mqtt_weather_mapping():
    """#587: ``weather`` lines of the MQTT source fill the contract; several may read one JSON topic."""
    from ttywall.plugins.mqtt_topic import MqttTopicPlugin, WeatherValues, parse_weather

    clock = [1000.0]
    rules = parse_weather([
        "temperature s/out path=t unit=°C", "humidity s/out path=h", "pressure s/out path=p scale=0.01 unit=hPa",
        "condition_code s/out path=sky", "wind s/wind unit=m/s stale=60", "rain_rate s/rain unit=mm/h"])
    w = WeatherValues(rules, lambda: clock[0])
    w.message("s/out", b'{"t": 12.5, "h": 70, "p": 101300, "sky": 61}', False)
    w.message("s/wind", b"4.2", False)
    w.message("s/rain", b"unavailable", False)
    w.message("other", b"1", False)
    f = w.facts(0)
    assert f["temperature"] == 12.5 and f["temp_unit"] == "C" and f["humidity"] == 70 and f["pressure"] == 1013.0
    assert f["condition_code"] == "rain" and f["condition"] == "Rain" and f["wind"] == 4.2 and f["observed_ts"] == 1000
    assert "rain_rate" not in f and "rain_unit" not in f
    assert not wx.check_facts(f, MqttTopicPlugin.weather_fields)
    clock[0] += 120
    g = w.facts(0)
    assert "wind" not in g and "wind_unit" not in g and g["temperature"] == 12.5
    w.message("s/out", b"", False)   # an empty retained message clears the topic
    assert w.facts(0) == {}
    w.message("s/out", b'{"t": 1, "sky": "partlycloudy"}', True)
    h = w.facts(0)
    assert h["condition_code"] == "partly_cloudy" and "observed_ts" not in h   # a retained value's age is unknown


def test_mqtt_weather_unusable_numbers_stay_blank():
    """Milliseconds as an epoch time or an overflowing scale would break the widgets: blank instead."""
    from ttywall.plugins.mqtt_topic import WeatherValues, parse_weather

    w = WeatherValues(parse_weather(["observed_ts s/t path=ts", "sunrise_ts\ts/t path=rise scale=0.001",
                                     "humidity s/h scale=1e300"]), lambda: 1000.0)
    w.message("s/t", b'{"ts": 1760000000000, "rise": 1760000000000}', True)
    w.message("s/h", b"1e300", True)
    f = w.facts(0)
    assert f == {"sunrise_ts": 1760000000.0}


@pytest.mark.parametrize("lines", [
    ["temperature s/t"], ["temperature s/t unit=K"], ["nonsense s/t"], ["hourly s/t"], ["temperature_history s/t"],
    ["temperature s/+ unit=C"], ["temperature s/t unit=C warn=3"], ["humidity s/t", "humidity s/u"],
    ["temperature s/t unit=C", "dew_point s/d unit=F"], ["humidity"]])
def test_mqtt_weather_bad_lines(lines):
    import jsonschema

    from ttywall.plugins.base import validate_options
    from ttywall.plugins.mqtt_topic import MqttTopicPlugin

    with pytest.raises(jsonschema.ValidationError):
        validate_options(MqttTopicPlugin, {"id": "m", "type": "mqtt_topic", "weather": lines})
