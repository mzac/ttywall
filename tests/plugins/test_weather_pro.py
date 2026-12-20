"""Issue #568: the professional weather panels (meteogram, station plot, METAR-style line, observation table, wind
limits, wind components): text versions as golden frames, pixel pictures drawn at several sizes, the wind limit in the
problem model (levels, hold), blanking when stale."""

from __future__ import annotations

import dataclasses

import pytest

from tests.plugins.harness import check_golden, view_of
from tests.plugins.test_weatherflow import T0, _full_view, mk
from ttywall.core.state import SourceState
from ttywall.plugin_api import PixelEnv, Severity
from ttywall.plugins import _tempest as tp
from ttywall.plugins import _weather_pro as wp
from ttywall.plugins.weatherflow import WeatherFlowPlugin
from tests.plugins.fakes import tempest as fk

ENV = PixelEnv(source="wf", timezone="UTC", fg=(220, 224, 230), bg=(14, 18, 26), accent=(0, 200, 200))
OPTS = {"wind_components": {"axis": 240, "label": "RWY 24", "cross_limit": 15}}


def _view(**facts):
    v = _full_view()
    f = dict(v.facts) | {"history_hours": 24, "wind_limit_level": 1, "wind_limit_label": "10-min max gust",
                         "wind_limit_value": 38.0, "wind_limit_warn": 30.0, "wind_limit_alarm": 50.0,
                         "wind_limit_since": "07:40", "wind_unit": "km/h"} | facts
    return dataclasses.replace(v, facts=f)


def _w(name):
    return wp.PRO_WIDGETS[name](OPTS.get(name))


@pytest.mark.parametrize("name", sorted(wp.PRO_WIDGETS))
def test_golden_text(name):
    check_golden(f"weatherflow_{name}", _w(name), _view())


@pytest.mark.parametrize("name", sorted(wp.PRO_WIDGETS))
@pytest.mark.parametrize("size", [(1, 1), (40, 12), (300, 120), (960, 300)])
def test_pixels_any_size(name, size):
    img = _w(name).render_pixels(_view(), ENV, *size, T0)
    assert img.size == size and img.mode == "RGB"


@pytest.mark.parametrize("name", sorted(wp.PRO_WIDGETS))
def test_pixel_token_changes_with_data(name):
    w = _w(name)
    a = w.pixel_state(_view(), ENV, T0)
    assert a is not None and a == w.pixel_state(_view(), ENV, T0)
    assert w.pixel_state(_view(wind_2min=3.0, temperature=1.0, wind_limit_level=2, wind_limit_warn=10.0), ENV, T0) != a
    assert wp.PRO_WIDGETS[name]({"pixels": "off"}).pixel_state(_view(), ENV, T0) is None


@pytest.mark.parametrize("name", sorted(wp.PRO_WIDGETS))
def test_stale_values_blank(name):
    v = view_of(type("S", (), {"items": (), "facts": _view().facts})(), T0, age=3000, state=SourceState.STALE)
    w = _w(name)
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    text = render(w, v, 100, 30, LINUX)
    assert "---" in text
    assert "1015.7" not in text.split("--- fg")[0] or name == "obs_table"   # the newest value is blanked
    assert w.render_pixels(v, ENV, 300, 100, T0).size == (300, 100)


def test_waiting_without_facts():
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    v = view_of(type("S", (), {"items": (), "facts": {}})(), T0)
    for name in wp.PRO_WIDGETS:
        assert render(_w(name), v, 60, 8, LINUX).strip()


def test_metar_line():
    t = wp.metar_text(_view(), "UTC")
    assert t.startswith("OBS GARD 150800Z ")
    assert " 29811KT" in t or "KT" in t
    assert " 21/10 Q1016" in t and "RMK 57021" in t        # tendency code 7, -2.1 hPa
    f = {"place": "Calm Cove", "wind_unit": "km/h", "wind_2min": 0.5, "wind_unit": "km/h", "temperature": -3.4, "dew_point": -5.0,
         "pressure": 1002.6, "pressure_unit": "hPa", "temp_unit": "C", "observed_ts": T0, "online": True}
    v = dataclasses.replace(_view(), facts=f)
    t = wp.metar_text(v, "UTC")
    assert "00000KT" in t and "M03/M05" in t and "Q1003" in t
    f.update(wind_2min=20.0, wind_2min_dir=230.0, wind_10min_max=40.0, wind_variable=True, wind_variable_text="200V260")
    t = wp.metar_text(dataclasses.replace(_view(), facts=f), "UTC")
    assert "23011G22KT 200V260" in t              # 20 km/h = 10.8 kt, gust 21.6 kt, 10+ kt above the mean
    assert wp.metar_text(dataclasses.replace(_view(), facts={}), "UTC") == "OBS ---"


def test_station_plot_data():
    d = wp.plot_data(_view(), "UTC")
    assert d["slp"] == "157" and d["code"] == 7 and d["chg"] == "-21" and d["ww"] in (None, "ts", "rain", "hail")
    assert d["wind_kn"] == pytest.approx(20.7 / 1.852)
    d = wp.plot_data(_view(lightning_1h=3, lightning_count=3, lightning_age=4), "UTC")
    assert d["ww"] == "ts"


def test_obs_rows_levels():
    header, rows = wp.obs_rows(_view(wind_limit_warn=17.0, wind_limit_alarm=50.0), 4)
    assert len(rows) == 4 and header[0] == "TIME"
    assert all(r[1][1] == 1 for r in rows)          # hourly gust 18 >= warn 17


def test_components_maths():
    f = {"wind_2min": 20.0, "wind_2min_dir": 330.0, "wind_10min_max": 30.0, "wind_unit": "km/h", "online": True}
    v = dataclasses.replace(_view(), facts=f)
    d = wp.components(v, {"axis": 240.0, "cross_limit": 18})
    # from 330 to axis 240: 90 degrees, a pure crosswind from the right
    assert d["rows"][0]["mean"][0] == "HEAD 0" and d["rows"][1]["mean"][0] == "R 20" and d["rows"][1]["gust"][1] == 1
    f["wind_2min_dir"] = 60.0                        # exactly opposite of the axis: a tailwind
    d = wp.components(dataclasses.replace(_view(), facts=f), {"axis": 240.0, "tail_limit": 10})
    assert d["rows"][0]["mean"] == ("TAIL 20", 1)


# ---- the wind limit in the problem model -----------------------------------------------------------------------------


def _limited(**limit):
    cfg = {"timezone": "UTC", "name": "Garden", "history_hours": 24, "wind_limit": {"statistic": "gust_10m", **limit}}
    p = WeatherFlowPlugin(now=lambda: T0)
    p._setup(type("C", (), {"config": cfg})())
    p.started = T0 - 10
    return p


def _gust(p, now, kmh):
    """Feed rapid wind so that the 10-min maximum is ``kmh`` (km/h)."""
    for i in range(5):
        t = now - 12 + i * 3
        p.feed(tp.parse_packet(fk.rapid_wind(t, kmh / 3.6 if i == 2 else 2.0, 270)), t)


def test_wind_limit_schema_and_levels():
    from ttywall.plugins.base import validate_options
    validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", "wind_limit": {"statistic": "mean_2m", "warn": 20, "alarm": 30, "hold": 5}})
    for bad in ({"statistic": "x"}, {"warn": -1}, {"hold": 999}, {"foo": 1}):
        with pytest.raises(Exception):
            validate_options(WeatherFlowPlugin, {"id": "w", "type": "weatherflow", "wind_limit": bad})
    p = _limited(warn=30, alarm=50)
    now = T0
    p.rapid.clear()
    _gust(p, now, 10)
    s = p.snapshot(now)
    assert s.facts["wind_limit_level"] == 0 and next(i for i in s.items if i.key == "wind_limit").severity == Severity.OK
    p.rapid.clear()
    _gust(p, now + 20, 35)
    s = p.snapshot(now + 20)
    it = next(i for i in s.items if i.key == "wind_limit")
    assert s.facts["wind_limit_level"] == 1 and it.severity == Severity.WARN and "10-min max gust" in it.detail and ">= 30" in it.detail
    p.rapid.clear()
    _gust(p, now + 40, 60)
    s = p.snapshot(now + 40)
    assert s.facts["wind_limit_level"] == 2 and next(i for i in s.items if i.key == "wind_limit").severity == Severity.CRIT
    assert s.facts["wind_limit_since"]
    # no hold: falls at once
    p.rapid.clear()
    _gust(p, now + 700, 10)
    assert p.snapshot(now + 700).facts["wind_limit_level"] == 0


def test_wind_limit_hold():
    p = _limited(warn=30, alarm=50, hold=10)
    p.rapid.clear()
    _gust(p, T0, 60)
    assert p.snapshot(T0).facts["wind_limit_level"] == 2
    p.rapid.clear()
    _gust(p, T0 + 700, 5)       # the 10-min window is quiet now
    assert p.snapshot(T0 + 700).facts["wind_limit_level"] == 2          # below, but not for 10 minutes yet
    p.rapid.clear()
    _gust(p, T0 + 700 + 660, 5)
    assert p.snapshot(T0 + 700 + 660).facts["wind_limit_level"] == 0


def test_no_limit_no_facts_no_item():
    p = WeatherFlowPlugin(now=lambda: T0)
    p._setup(type("C", (), {"config": {"timezone": "UTC"}})())
    s = p.snapshot(T0)
    assert "wind_limit_level" not in s.facts and not any(i.key == "wind_limit" for i in s.items)


def test_wind_limit_value_gone_keeps_the_problem():
    """The statistic disappears (no rapid wind for 10 minutes) while a level is up: the item stays, no crash."""
    p = _limited(warn=30, alarm=50, hold=10)
    p.rapid.clear()
    _gust(p, T0, 60)
    assert p.snapshot(T0).facts["wind_limit_level"] == 2
    p.rapid.clear()
    s = p.snapshot(T0 + 30)
    it = next(i for i in s.items if i.key == "wind_limit")
    assert it.severity == Severity.CRIT and "---" in it.detail


# ---- other weather sources: only the weather data contract (#587) ----------------------------------------------------

CONTRACT = {"temperature": 12.3, "dew_point": 8.1, "humidity": 76, "pressure": 1008.4, "pressure_unit": "hPa",
            "temp_unit": "C", "wind": 18.0, "wind_gust": 40.0, "wind_dir": 200, "wind_unit": "km/h", "observed_ts": T0 - 60}


def _contract_view(**facts):
    return view_of(type("S", (), {"items": (), "facts": CONTRACT | facts})(), T0)


def _plugin_classes():
    from ttywall.plugins import homeassistant, rtl433, weather
    return {"weather": weather.WeatherPlugin, "homeassistant": homeassistant.HomeAssistantPlugin, "rtl433": rtl433.Rtl433Plugin}


@pytest.mark.parametrize("plugin", ["weather", "homeassistant", "rtl433"])
def test_other_weather_sources_get_the_panels_they_can_feed(plugin):
    cls = _plugin_classes()[plugin]
    got = {k for k, v in cls.widgets.items() if v in wp.PRO_WIDGETS.values()}
    assert got == {"station_plot", "metar_line", "wind_components"}      # no history, no wind limit: no other panels
    facts = {k: v for k, v in CONTRACT.items() if k in cls.weather_fields or k.endswith("_unit") or k == "observed_ts"}
    v = view_of(type("S", (), {"items": (), "facts": facts})(), T0)
    if plugin == "homeassistant":
        return                     # tests/plugins/test_homeassistant.py makes the golden frames of every HA widget
    for name in sorted(got):
        check_golden(f"{plugin}_{name}", cls.widgets[name](OPTS.get(name)), v)


def test_contract_only_wind_and_messages():
    v = _contract_view()
    t = wp.metar_text(v, "UTC")
    assert "20010G22KT " in t and " 12/08 Q1008" in t                # contract mean and gust, 9.7 kt and 21.6 kt
    d = wp.components(v, {"axis": 200})
    assert d["title"].endswith("wind from mean") and d["rows"][0]["mean"][0] == "HEAD 18" and d["cols"] == ["mean", "gust"]
    d = wp.components(_contract_view(wind_period=600), {"axis": 200})
    assert d["title"].endswith("wind from 10-min mean")
    assert wp.plot_data(v, "UTC")["key"][1].startswith("barb kt (mean)")
    # direction unknown and not calm: blank, never CALM
    d = wp.components(_contract_view(wind_dir=None), {"axis": 200})
    assert not d["live"] and not d["rows"] and not d["calm"]
    assert wp.components(_contract_view(wind=0.5, wind_dir=None), {"axis": 200})["calm"]
    # an unknown wind unit is not taken as knots
    assert "/////KT" in wp.metar_text(_contract_view(wind_unit="Beaufort"), "UTC")
    # panels without history say so, also on a graphics display (no picture)
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    assert "no history" in render(wp.MeteogramWidget(), v, 60, 8, LINUX)
    assert "no hourly history" in render(wp.ObsTableWidget(), v, 60, 8, LINUX)
    assert wp.MeteogramWidget().pixel_state(v, ENV, T0) is None and wp.ObsTableWidget().pixel_state(v, ENV, T0) is None
    assert wp.WindLimitsWidget().pixel_state(v, ENV, T0) is None
    assert wp.StationPlotWidget().pixel_state(v, ENV, T0) is not None


def test_widgets_for():
    assert set(wp.widgets_for({"temperature"})) == {"station_plot", "metar_line"}
    assert set(wp.widgets_for({"wind"})) == {"station_plot", "metar_line"}
    assert "wind_components" in wp.widgets_for({"wind", "wind_dir"}) and wp.widgets_for(()) == {}
    assert "meteogram" in wp.widgets_for({"temp_history"})
