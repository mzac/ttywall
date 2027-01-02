"""Display units of the weather boxes on ordinary pages (#587, render/boxunits.py): synthetic data."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0
from ttywall.core.pageoptions import check_pages
from ttywall.core.state import Snapshot, Store
from ttywall.plugins import _weather_pro as WP
from ttywall.plugins.weather import CurrentWidget
from ttywall.plugins.weatherflow import NowWidget
from ttywall.render import boxunits, historypixels, weatherwidgets as WW
from ttywall.render.cells import Canvas, Grid
from ttywall.render.term import LINUX_BLOCKS
from ttywall.render.wxwidgets import WxBox

FACTS = {"place": "node1", "temperature": 20.0, "temp_unit": "C", "feels_like": 19.0, "dew_point": 10.0, "humidity": 50,
         "wind": 36.0, "wind_gust": 54.0, "wind_lull": 18.0, "wind_dir": 225.0, "wind_unit": "km/h", "pressure": 1013.2,
         "pressure_unit": "hPa", "pressure_trend": -2.0, "pressure_history": [1012.0 + i * 0.1 for i in range(24)],
         "temp_history": [10.0 + i for i in range(12)], "rain_today": 25.4, "rain_rate": 2.54, "rain_unit": "mm",
         "lightning_dist": 10.0, "dist_unit": "km", "history_hours": 24}
IMPERIAL = {"units": "imperial"}


def mk_store(**over) -> Store:
    s = Store(clock=FakeClock(T0))
    s.register_source("wx", 60, widgets={})
    s.publish("wx", Snapshot(facts={**FACTS, **over}))
    s.tick()
    return s


def text(draw, w=60, h=12) -> str:
    g = Grid(w, h)
    draw(Canvas(g, glyphs=LINUX_BLOCKS.glyphs))
    return "\n".join(g.text_lines())


def core(widget, options, **over) -> str:
    s = mk_store(**over)
    return text(lambda c: WW.draw_weather(widget, c, s, {"source": "wx", **options}, s.clock()))


def test_without_an_option_nothing_is_touched():
    view = mk_store().view("wx")
    shown, options = boxunits.box("thermometer", view, {"source": "wx", "min": 0, "max": 30}, ("temp",))
    assert shown is view and options == {"source": "wx", "min": 0, "max": 30}
    assert boxunits.chosen({"source": "wx"}) is None


def test_a_source_already_in_the_unit_is_untouched():
    view = mk_store().view("wx")
    assert boxunits.view(view, boxunits.chosen({"units": "metric"})) is view


def test_facts_are_converted_once_with_their_unit_facts():
    f = boxunits.facts({**FACTS, "hourly": [{"time": "x", "temp": 0.0, "wind": 36.0, "rain": 25.4}],
                        "strikes": [[3, 10.0]], "lightning_bands": [1, 0, 0, 0, 0]}, boxunits.chosen(IMPERIAL))
    assert (f["temperature"], f["temp_unit"], f["wind"], f["wind_unit"]) == (68.0, "F", 22.4, "mph")
    assert (f["pressure"], f["pressure_unit"], f["pressure_trend"]) == (29.92, "inHg", -0.059)
    assert (f["rain_today"], f["rain_unit"], f["lightning_dist"], f["dist_unit"]) == (1.0, "in", 6.2, "mi")
    assert f["hourly"] == [{"time": "x", "temp": 32.0, "wind": 22.4, "rain": 1.0}]
    assert f["strikes"] == [[3, 6.2]] and f["lightning_bands"] == [1, 0, 0, 0, 0]
    assert f["lightning_band_edges"] == [3.1, 6.2, 12.4, 24.9]


def test_an_unknown_source_unit_stays():
    f = {"temperature": 5.0, "temp_unit": "?", "wind": 3.0}
    assert boxunits.facts(f, boxunits.chosen(IMPERIAL)) is f


def test_limits_are_converted_with_the_values():
    view = mk_store().view("wx")
    _, options = boxunits.box("thermometer", view, {"source": "wx", "units": "imperial", "min": 0, "max": 30}, ("temp",))
    assert options == {"source": "wx", "min": 32.0, "max": 86.0}
    _, options = boxunits.box("wind_components", view, {"axis": 90, "cross_limit": 36, "wind_unit": "ms"}, ("wind",))
    assert options == {"axis": 90, "cross_limit": 10.0}


def test_core_wind_keeps_its_thresholds_in_the_source_unit():
    g, plain = Grid(60, 8), Grid(60, 8)
    s = mk_store()
    o = {"source": "wx", "thresholds": {"warn": 36, "crit": 50}}
    WW.draw_weather("wind", Canvas(g), s, {**o, "wind_unit": "kn"}, T0)
    WW.draw_weather("wind", Canvas(plain), s, o, T0)
    assert "19.4 kn" in "\n".join(g.text_lines()) and "36.0 km/h" in "\n".join(plain.text_lines())
    assert sorted(set(g.fg)) == sorted(set(plain.fg))          # the same limit is crossed


def test_core_trend_and_history():
    out = core("trend", IMPERIAL)
    assert "29.92 inHg" in out and "-0.06 inHg/3h" in out and "falling" in out
    assert "falling" in core("trend", {"pressure_unit": "mmhg"}) and "mmHg" in core("trend", {"pressure_unit": "mmhg"})
    rows = [{"label": "Temp", "fact": "temp_history", "unit_fact": "temp_unit", "value": "temperature"},
            {"label": "Air", "fact": "pressure_history", "thresholds": {"warn": 1000}}]
    out = core("history", {"rows": rows, "units": "imperial"})
    assert "68 F" in out and "max 69.8" in out and "inHg" in out
    model = historypixels.history_model(mk_store(), rows, {"source": "wx", "units": "imperial"}, T0)
    assert model.rows[0].now_txt == "68 F" and model.rows[1].warn == 29.53


def test_forecast_box():
    daily = [{"date": "2027-01-15", "high": 10.0, "low": 0.0, "rain": 25.4, "pop": 50, "code": "rain"}]
    out = core("forecast", IMPERIAL, daily=daily)
    assert "50/32F" in out and "1.00 in" in out


@pytest.mark.parametrize("widget", [CurrentWidget, NowWidget])
def test_source_widgets(widget):
    view, _ = boxunits.box("x", mk_store().view("wx"), IMPERIAL, widget.unit_quantities)
    out = text(lambda c: widget().render(view, c, LINUX_BLOCKS), 44, 7)
    assert "mph" in out and "68" in out and "km/h" not in out


def test_metar_keeps_its_codes():
    view = mk_store().view("wx")
    assert WP.MetarLineWidget({}).data(view, "UTC") == WP.MetarLineWidget({"units": "imperial", "pressure_unit": "hpa"}).data(view, "UTC")
    line = WP.MetarLineWidget({"wind_unit": "ms", "pressure_unit": "inhg"}).data(view, "UTC")["text"]
    assert "MPS" in line and "A2992" in line and "20/10" in line


def test_mmhg_source_pressure_is_read_as_such():
    assert WP._hpa({"pressure_unit": "mmHg"}, 760.0) == pytest.approx(1013.2, abs=0.1)


def test_options_are_checked_on_write():
    types = {"wx": "weather"}
    page = lambda w, o: {"p": {"boxes": [{"widget": w, "options": o}]}}  # noqa: E731
    for widget, options in (("thermometer", {"source": "wx", "temperature_unit": "f"}), ("wx.current", {"units": "imperial"}),
                            ("wx.meteogram", {"wind_unit": "kn"}), ("history", {"rows": [{}], "units": "metric"})):
        assert check_pages(page(widget, options), types) == []
    for widget, options in (("thermometer", {"source": "wx", "temperature_unit": "k"}), ("wx.current", {"units": "us"}),
                            ("uv_meter", {"source": "wx", "units": "imperial"})):
        assert check_pages(page(widget, options), types)


class Env:
    """The pixel environment a box needs for its token."""

    timezone, source, fg, bg, accent, colours, time_format = "UTC", "", (200, 200, 200), (0, 0, 0), (90, 90, 200), (), "24h"


def test_the_layout_converts_text_and_pixel_boxes():
    from dataclasses import dataclass

    from ttywall.render.layout import Box, _draw_box

    @dataclass(frozen=True)
    class E:
        timezone: str = "UTC"
        source: str = ""
        fg: tuple = (200, 200, 200)
        bg: tuple = (0, 0, 0)
        accent: tuple = (90, 90, 200)

    s = Store(clock=FakeClock(T0))
    s.register_source("wx", 60, widgets={"current": CurrentWidget, "station_plot": WP.PRO_WIDGETS["station_plot"]})
    s.publish("wx", Snapshot(facts=FACTS))
    s.tick()
    for widget, plain, converted in (("thermometer", "20\u00b0C", "68\u00b0F"), ("wx.current", "20C", "68F")):
        for options, expected in (({}, plain), (IMPERIAL, converted)):
            box = Box(widget, 0, 0, 44, 10, "", {"source": "wx", **options} if "." not in widget else dict(options))
            out = text(lambda c: _draw_box(s, c, box, LINUX_BLOCKS, 0), 44, 10)
            assert expected in out.replace(".0", ""), out
    for widget, key in (("thermometer", "temp"), ("wx.station_plot", "t")):
        tokens = []
        for options in ({}, IMPERIAL):
            marks: list = []
            box = Box(widget, 0, 0, 44, 16, "", {"source": "wx", **options} if "." not in widget else dict(options))
            text(lambda c: _draw_box(s, c, box, LINUX_BLOCKS, 0, env=E(), pixels=True, pixel_marks=marks), 44, 16)
            mark = marks[0]
            data = mark.widget.values(mark.view) if key == "temp" else mark.widget.data(mark.view, "UTC")
            tokens.append(data[key])
        assert tokens == ([20.0, 68.0] if key == "temp" else ["20", "68"])


def test_a_history_row_of_another_kind_is_not_converted():
    """``ms`` is a latency, ``MB`` a size and ``m`` a level unless the row reads a weather fact."""
    view = mk_store(ping=12.0, used=300.0, level=1.5, wind_unit="ms", visibility=800.0, dist_unit="m").view("wx")
    units = boxunits.chosen(IMPERIAL)
    for row in ({"value": "ping", "unit": "ms"}, {"value": "used", "unit": "MB"}, {"value": "level", "unit": "m"}):
        _, cur, unit, out = WW.row_data(view, row, 24, T0, units)
        assert (cur, unit, out) == (view.facts[row["value"]], row["unit"], row)
    assert WW.row_data(view, {"value": "wind", "unit": "m/s"}, 24, T0, units)[2] == "mph"
    assert WW.row_data(view, {"value": "wind", "unit_fact": "wind_unit"}, 24, T0, units)[2] == "mph"
    assert WW.row_data(view, {"value": "visibility"}, 24, T0, units)[1:3] == (0.5, "mi")


def test_trend_converts_value_and_change_for_any_spelling_of_the_unit():
    out = core("trend", {"pressure_unit": "inhg"}, pressure_unit="mb")
    assert "29.92 inHg" in out and "-0.06 inHg/3h" in out


def test_default_lightning_rings_follow_the_source_unit():
    f = {"dist_unit": "mi", "lightning_bands": [1, 0, 0, 0, 0]}
    assert boxunits.facts(f, boxunits.chosen({"distance_unit": "km"}))["lightning_band_edges"] == [4.8, 9.7, 19.3, 40.2]


def test_inches_keep_two_decimals():
    """0.04 in is not 0.0 in, and the meteogram's pressure change is in the unit it names."""
    f = boxunits.facts({**FACTS, "rain_today": 1.0, "rain_rate": 1.0}, boxunits.chosen(IMPERIAL))
    view = mk_store(**f).view("wx")
    d = WP.meteo_data(view, "UTC")
    assert d["p_now"] == "29.92" and "-0.06/3h" in d["code_text"]
    assert "0.04 in" in text(lambda c: NowWidget().render(view, c, LINUX_BLOCKS), 44, 9)
    for kind in ("rain_gauge", "today"):
        box = WxBox(kind, {"source": "wx"})
        assert "0.04 in" in text(lambda c: box.render(view, c, LINUX_BLOCKS), 44, 9), kind  # noqa: B023
