"""Core weather widgets and the history graph (#162): wind, trend, suntimes, forecast, history (synthetic data)."""

from __future__ import annotations

import math
from datetime import date

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden
from ttywall.core.pageoptions import check_pages
from ttywall.core.state import Series, Snapshot, Store
from ttywall.render import weatherwidgets as WW
from ttywall.render.cells import Canvas, Grid
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

HOURS = 24


def mk_store(clock=None, **over) -> Store:
    s = Store(clock=clock or FakeClock(T0))
    s.register_source("wx", 60, widgets={})
    temp = [8 + 6 * math.sin(i / 60 * 2 * math.pi - 2) for i in range(60)]
    facts = {"wind": 14.2, "wind_gust": 19.1, "wind_lull": 9.0, "wind_dir": 225.0, "wind_unit": "km/h",
             "wind_dir_hist": [0, 0, 0, 0, 0, 3, 5, 1], "pressure": 1013.2, "pressure_unit": "hPa", "pressure_trend": 2.1,
             "pressure_history": [1008 + i * 0.1 for i in range(60)], "history_hours": 24, "rain_today": 4.2, "rain_unit": "mm",
             "rain_history": [0.0] * 30 + [0.5] * 10 + [0.0] * 20, "temp_history": temp, "temperature": 10.5, "temp_unit": "C",
             "sunrise": "07:41", "sunset": "16:52",
             "daily": [{"date": f"2027-01-{15 + i}", "high": 8 + i, "low": 2 + i, "rain": 0.0 + i, "pop": 10 * i, "code": 61 if i % 2 else 0}
                       for i in range(7)], **over}
    s.publish("wx", Snapshot(facts=facts))
    s.tick()
    return s


def draw(widget, store, opts, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    WW.draw_weather(widget, Canvas(g, glyphs=profile.glyphs), store, opts, store.clock())
    return g, "\n".join(g.text_lines())


CASES = {
    "wind": {"source": "wx"},
    "trend": {"source": "wx"},
    "suntimes": {"source": "wx"},
    "forecast": {"source": "wx"},
    "history": {"source": "wx", "rows": [{"label": "Temperature", "fact": "temp_history", "unit_fact": "temp_unit", "value": "temperature", "digits": 1},
                                         {"label": "Pressure", "fact": "pressure_history", "unit": "hPa", "digits": 1}]},
}


@pytest.mark.parametrize("widget", CASES)
@pytest.mark.parametrize("w,h", [(40, 6), (38, 5), (60, 12), (120, 20)])
@pytest.mark.parametrize("profile", [LINUX, LINUX_BLOCKS, XTERM], ids=lambda p: p.name)
def test_fits_every_size(widget, w, h, profile):
    _, out = draw(widget, mk_store(), CASES[widget], w, h, profile)
    lines = out.split("\n")
    assert len(lines) == h and all(len(ln) == w for ln in lines)


@pytest.mark.parametrize("w,h", [(1, 1), (5, 2), (12, 3)])
@pytest.mark.parametrize("widget", CASES)
def test_tiny_boxes_do_not_fail(widget, w, h):
    draw(widget, mk_store(), CASES[widget], w, h)
    draw(widget, Store(clock=FakeClock(T0)), CASES[widget], w, h)


@pytest.mark.parametrize("widget", CASES)
@pytest.mark.parametrize("size", [(40, 8), (80, 24)])
def test_golden(widget, size):
    parts = []
    for prof in (LINUX_BLOCKS, XTERM):
        g, _ = draw(widget, mk_store(), CASES[widget], *size, prof)
        parts.append(g)
    check_golden(f"weather_{widget}_{size[0]}x{size[1]}", parts[0])
    check_golden(f"weather_{widget}_{size[0]}x{size[1]}_xterm", parts[1])


def test_wind_units_statistics_and_age():
    _, out = draw("wind", mk_store(), {"source": "wx"}, 60, 11)
    assert "avg 14.2 km/h" in out and "gust 19.1 km/h" in out and "lull 9 km/h" in out.replace("9.0", "9")
    assert "SW 225°" in out and "obs " in out and "Bft 3 Gentle breeze" in out and "10 min" in out


def test_wind_calm_hides_direction_and_gale_is_amber():
    _, out = draw("wind", mk_store(wind=0.0, wind_dir=90.0), {"source": "wx"}, 60, 11)
    assert "CALM" in out and "from E" not in out
    g, _ = draw("wind", mk_store(wind=70.0), {"source": "wx"}, 60, 11)
    assert W_COLOURS & {g.fg[i] for i in range(g.cols * g.rows)}


W_COLOURS = {WW.W.C_AMBER, WW.W.C_RED}


def test_normal_values_have_no_alarm_colour():
    for widget in ("wind", "trend", "history", "forecast", "suntimes"):
        g, _ = draw(widget, mk_store(), CASES[widget], 60, 12)
        assert not W_COLOURS & {g.fg[i] for i in range(g.cols * g.rows) if g.cp[i] != 32}, widget


def test_stale_values_blank_to_dashes():
    clock = FakeClock(T0)
    s = mk_store(clock)
    clock.advance(3000)
    s.tick()
    for widget in ("wind", "trend", "history"):
        _, out = draw(widget, s, CASES[widget], 60, 12)
        assert "---" in out and "STALE" in out, widget
        assert "14.2" not in out and "1013.2" not in out
    _, out = draw("forecast", s, CASES["forecast"], 60, 8)
    assert "---" in out and "STALE" in out and "Rain" not in out


def test_missing_source_says_so():
    s = Store(clock=FakeClock(T0))
    for widget in ("forecast", "suntimes"):
        _, out = draw(widget, s, {"source": "nope"}, 40, 4)
        assert "no " in out


def test_history_min_max_with_times_and_unit():
    _, out = draw("history", mk_store(), CASES["history"], 80, 12)
    assert "max " in out and "min " in out and "@" in out and "hPa" in out and "°" not in out
    assert "now" in out and ":00" in out


def test_history_from_series_in_time_order_with_gap():
    s = Store(clock=FakeClock(T0))
    s.register_source("p", 60, widgets={})
    pts = [(T0 - 3600 * h, 100 + h) for h in range(24, 12, -1)] + [(T0 - 3600 * h, 200 + h) for h in range(3, -1, -1)]
    s.publish("p", Snapshot(series=(Series("power", "W", tuple(pts)),)))
    s.tick()
    g, out = draw("history", s, {"source": "p", "rows": [{"series": "power", "label": "House", "unit": "W", "min": 0, "max": 400}]}, 60, 6)
    assert "House" in out and "W" in out and "---" not in out.split("\n")[0]


def test_nice_range_and_extremes():
    assert WW.nice_range(0.3, 9.1) == (0.0, 10.0)
    assert WW.nice_range(5, 5) == (4, 6)
    assert WW.extremes([]) is None
    assert WW.extremes([(1, 5), (2, 9), (3, 9), (4, 1)]) == ((3, 9), (4, 1))


def test_tendency_bands():
    assert WW.tendency(0.4, "hPa") == "steady"
    assert WW.tendency(2.1, "hPa") == "rising"
    assert WW.tendency(-4.0, "hPa") == "falling rapidly"
    assert WW.tendency(0.1, "inHg") == "rising"  # 3.4 hPa


def test_sun_times_computed_and_facts():
    # London 21 June 2027: rise ~03:43 UTC, set ~20:21 UTC (BST 04:43 / 21:21)
    rise, sset = WW.sun_times(51.5, -0.12, date(2027, 6, 21), "UTC")
    assert abs((rise % 86400) / 60 - (3 * 60 + 43)) < 4 and abs((sset % 86400) / 60 - (20 * 60 + 21)) < 4
    assert WW.sun_times(80.0, 0.0, date(2027, 6, 21), "UTC") == (None, None)  # polar day
    s = Store(clock=FakeClock(T0))
    _, out = draw("suntimes", s, {"latitude": 51.5, "longitude": -0.12}, 40, 4)
    assert "rise" in out and "daylight" in out and "computed" in out
    _, out = draw("suntimes", mk_store(), {"source": "wx"}, 40, 4)
    assert "rise 07:41" in out and "set 16:52" in out and "9 h 11 min" in out


def test_forecast_units_and_columns():
    _, out = draw("forecast", mk_store(), {"source": "wx"}, 40, 7)
    assert out.count("Fri 15") == 1 and "C" in out and "% rain" in out and "mm" in out and "STALE" not in out


def test_options_checked_and_page_accepts_widgets():
    good = {"p": {"boxes": [{"widget": "wind", "x": 0, "y": 0, "w": 1, "h": 1, "options": {"source": "wx"}}]}}
    bad = {"p": {"boxes": [{"widget": "history", "x": 0, "y": 0, "w": 1, "h": 1, "options": {"rows": []}}]}}
    assert not check_pages(good, {})
    assert check_pages(bad, {})


WEATHER_PAGE = {"grid": {"cols": 12, "rows": 12}, "boxes": [
    {"widget": "wind", "at": [0, 0, 4, 6], "options": CASES["wind"]},
    {"widget": "trend", "at": [4, 0, 4, 3], "options": CASES["trend"]},
    {"widget": "suntimes", "at": [8, 0, 4, 3], "options": CASES["suntimes"]},
    {"widget": "forecast", "at": [4, 3, 8, 3], "options": CASES["forecast"]},
    {"widget": "history", "at": [0, 6, 12, 6], "options": CASES["history"]}]}


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (80, 24), (40, 8)])
@pytest.mark.parametrize("profile", [LINUX, XTERM], ids=lambda p: p.name)
def test_weather_page_renders_at_display_sizes(cols, rows, profile):
    from ttywall.render.info import HeaderInfo
    from ttywall.render.layout import render_page

    s = mk_store()
    s.pages = {"wx": WEATHER_PAGE}
    g = render_page(s, "wx", cols, rows, profile, 0, HeaderInfo(display_id="d", page_name="wx", page_index=0, page_count=1,
                                                                now=T0, timezone="UTC", connected_since=T0))
    text = "\n".join(g.text_lines())
    assert "render error" not in text
    if cols >= 160:
        assert "avg 14.2 km/h" in text and "obs 08:00" in text and "Temperature" in text


def test_wind_keeps_numbers_and_age_beside_a_tall_ring():
    _, out = draw("wind", mk_store(), {"source": "wx"}, 40, 20)
    assert "gust 19.1 km/h" in out and "obs 08:00" in out and "@" in out


def test_trend_digits_follow_the_unit_fact():
    s = mk_store(pressure=29.92, pressure_unit="inHg", pressure_trend=0.06,
                 pressure_history=[29.8 + i * 0.002 for i in range(60)])
    _, out = draw("trend", s, {"source": "wx"}, 60, 8)
    assert "29.92 inHg" in out and "+0.06 inHg/3h" in out


def test_trend_hours_default_to_the_history_window():
    _, out = draw("trend", mk_store(history_hours=6, pressure_history=[1008 + i * 0.1 for i in range(36)]), {"source": "wx"}, 60, 8)
    axis = out.split("\n")[-1]
    assert "02:00" in axis or "03:00" in axis   # 6 h ending 08:00: labels from 03:00, not from yesterday
    assert "15:00" not in axis and "21:00" not in axis


def test_history_axis_ends_now_and_old_data_moves_left():
    clock = FakeClock(T0)
    s = Store(clock=clock)
    s.register_source("p", 60, widgets={})
    s.publish("p", Snapshot(facts={"h": [5.0] * 6, "history_hours": 1}))
    s.tick()
    clock.advance(2400)
    g, out = draw("history", s, {"source": "p", "hours": 1, "stale": 3600, "rows": [{"fact": "h", "label": "H", "min": 0, "max": 10}]}, 40, 6)
    graph = out.split("\n")[1:4]
    assert all(not ln[-5:].strip() for ln in graph)      # nothing drawn after the data (and its gap allowance)
    assert any(ln[:10].strip() for ln in "\n".join(graph).split("\n"))


def test_suntimes_from_the_position_while_the_source_is_stale():
    clock = FakeClock(T0)
    s = mk_store(clock, sunrise=None, sunset=None)
    clock.advance(10 * 86400)
    s.tick()
    _, out = draw("suntimes", s, {"source": "wx", "latitude": 51.5, "longitude": -0.12}, 40, 4)
    assert "rise " in out and "computed" in out


def test_forecast_times_with_a_zone_move_to_the_display_zone():
    """Home Assistant forecasts are UTC ISO times (#587): the labels are in the displays' zone; contract codes show."""
    s = mk_store(hourly=[{"time": "2027-01-15T23:00:00+00:00", "temp": 3.0, "code": "rain"},
                         {"time": "2027-01-15T14:00", "temp": 4.0, "code": 0}],
                 daily=[{"date": "2027-01-15T23:00:00+00:00", "high": 5.0, "low": 1.0, "code": "partly_cloudy"}])
    s.timezone = "Asia/Tokyo"
    _, out = draw("forecast", s, {"source": "wx", "mode": "hourly", "step": 1}, 40, 7)
    assert "08:00" in out and "14:00" in out and "Rain" in out and "23:00" not in out
    _, out = draw("forecast", s, {"source": "wx"}, 40, 7)
    assert "Sat 16" in out and "Part cloudy" in out


def test_wind_labels_the_contract_averaging_period():
    _, out = draw("wind", mk_store(wind_period=60), {"source": "wx"}, 60, 11)
    assert "avg 1 min 14.2 km/h" in out
    _, out = draw("wind", mk_store(wind_period=600), {"source": "wx", "average": "mean"}, 60, 11)
    assert "mean 14.2" in out


def _hours(n=48, **drop):
    return [{k: v for k, v in {"time": f"2027-01-15T{i % 24:02d}:00", "temp": i % 9 - 3, "feels": i % 7 - 5, "pop": i * 2, "rain": 0.4,
                               "wind": i % 30}.items() if k not in drop} for i in range(n)]


def test_forecast_chart_rows_and_narrow_labels():
    """Issue #144: one graph per quantity the source gives; in the smallest box the short names stay distinct."""
    s = mk_store(hourly=_hours())
    _, out = draw("forecast", s, {"source": "wx", "mode": "chart"}, 100, 20)
    for word in ("Temperature", "Feels like", "Rain chance", "max 94%", "total 19.2 mm", "max 29 km/h"):
        assert word in out
    _, out = draw("forecast", s, {"source": "wx", "mode": "chart"}, 38, 6)
    assert [ln[:7].strip() for ln in out.splitlines()[:5]] == ["Temp", "Feels", "Rain %", "Rain", "Wind"]
    _, out = draw("forecast", mk_store(hourly=_hours(wind=1, feels=1)), {"source": "wx", "mode": "chart"}, 100, 20)
    assert "Wind" not in out and "Feels" not in out and "Temperature" in out


@pytest.mark.parametrize("hourly", [[], None, "x", [1, "a"], [{"time": 5, "temp": "x", "rain": None}],
                                    [{"temp": 0, "rain": 0, "wind": 0, "pop": 0}], _hours(1)])
def test_forecast_chart_survives_odd_rows_at_every_size(hourly):
    s = mk_store(hourly=hourly)
    for w in (1, 5, 20, 38, 56, 200):
        for h in (1, 2, 3, 6, 11, 40):
            draw("forecast", s, {"source": "wx", "mode": "chart"}, w, h)
