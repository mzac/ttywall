"""The cards and field lists behind the weather page form (#587, core/weatherpanels.py)."""
from ttywall.core.weatherpanels import OBS_HISTORY, PANELS, source_fields
from ttywall.plugins import _weather as wx
from ttywall.plugins.homeassistant import HomeAssistantPlugin
from ttywall.render.gfx import wxdash, wxpro


def test_every_card_of_both_styles_is_listed():
    for style, mod in (("dashboard", wxdash), ("pro", wxpro)):
        assert sorted(p[0] for p in PANELS[style]) == sorted(["header", *[c[0] for c in mod.CARDS]])
        for _key, _name, fields in PANELS[style]:
            assert all(f in wx.FIELDS or f == OBS_HISTORY for f in fields)


def test_a_sources_options_narrow_what_it_declares():
    declared = {"temperature", "humidity", "hourly", "daily", "condition", "pressure", "pressure_trend"}
    assert "daily" not in source_fields("weatherflow", declared, {})
    assert "daily" in source_fields("weatherflow", declared, {"mode": "both"})
    assert source_fields("homeassistant", declared, {}) == []
    assert source_fields("homeassistant", declared, {"weather_sensors": {"pressure": "sensor.p"}}) == ["pressure", "pressure_trend"]
    entity = source_fields("homeassistant", HomeAssistantPlugin.weather_fields, {"weather_entity": "weather.home"})
    assert "daily" in entity and "wind_gust" in entity
    assert not {"lightning_count", "rain_today", "solar", "pressure_trend"} & set(entity)     # only a mapped sensor gives these
    both = {"weather_entity": "weather.home", "weather_sensors": {"rain_today": "sensor.r", "solar": ""}}
    assert set(source_fields("homeassistant", HomeAssistantPlugin.weather_fields, both)) == {*entity, "rain_today"}
    assert source_fields("mqtt_topic", declared, {"weather": ["humidity a/b"]}) == ["humidity"]
    assert source_fields("mqtt_topic", declared, {}) == []
    assert source_fields("rtl433", declared, {"devices": ["x model=A"]}) == []
    assert "humidity" in source_fields("rtl433", declared, {"devices": ["x model=A weather"]})
    assert "humidity" in source_fields("rtl433", declared, {"devices": ["x model=A weather=true"]})
    assert source_fields("rtl433", declared, {"devices": ["x model=A weather=no"]}) == []
    assert OBS_HISTORY in source_fields("weather", declared, {}, {"obs_table": None})
