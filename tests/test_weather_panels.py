"""The cards and field lists behind the weather page form (#587, core/weatherpanels.py)."""
from ttywall.core.weatherpanels import OBS_HISTORY, PANELS, source_fields
from ttywall.plugins import _weather as wx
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
    assert "daily" in source_fields("homeassistant", declared, {"weather_entity": "weather.home"})
    assert source_fields("mqtt_topic", declared, {"weather": ["humidity a/b"]}) == ["humidity"]
    assert source_fields("mqtt_topic", declared, {}) == []
    assert source_fields("rtl433", declared, {"devices": ["x model=A"]}) == []
    assert "humidity" in source_fields("rtl433", declared, {"devices": ["x model=A weather"]})
    assert OBS_HISTORY in source_fields("weather", declared, {}, {"obs_table": None})
