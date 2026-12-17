"""Widget fixes from the design review of real pages (synthetic data only)."""

from __future__ import annotations

import pytest

from tests.plugins.harness import T0, render
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins._common import (draw_table, fmt_stamp, non_empty_columns, shorten_labels, spark,
                                     spark_span_floor)
from ttywall.plugins.homeassistant import HomeAssistantPlugin
from ttywall.plugin_api import Canvas, Column
from ttywall.render.cells import Grid
from ttywall.render.term import LINUX, LINUX_BLOCKS

W = HomeAssistantPlugin.widgets


def sview(facts, items=(), now=T0, tz="UTC"):
    return SourceView("ha", tuple(items), facts, SourceStatus(state=SourceState.FRESH, last_ok=now), now, tz)


def ent(f, eid, name, state, *, unit="", cls="", area="", value=None, role="display", spark=None, avail=1):
    p = f"entity/{eid}/"
    f.update({p + "name": name, "state": None})
    f[p + "state"] = state
    f[p + "domain"] = eid.split(".")[0]
    f[p + "role"] = role
    f[p + "area"] = area
    f[p + "avail"] = avail
    f[p + "since"] = T0 - 60
    if unit:
        f[p + "unit"] = unit
    if cls:
        f[p + "class"] = cls
    if value is not None:
        f[p + "value"] = value
    if spark:
        f[p + "spark"] = spark


def num(f, eid, name, v, **kw):
    ent(f, eid, name, str(v), value=float(v), **kw)


# ---- 1. weather times in the configured zone -----------------------------------------------------------------------


def test_weather_times_are_in_the_configured_zone():
    f = {}
    ent(f, "weather.home", "Home", "sunny")
    f.update({"entity/weather.home/temp": 5.0, "entity/weather.home/temp_unit": "C"})
    f["weather/weather.home/hourly/0/dt"] = "2026-12-18T12:00:00+00:00"
    f["weather/weather.home/hourly/0/cond"] = "cloudy"
    f["weather/weather.home/hourly/0/hi"] = 4.0
    f["weather/weather.home/daily/0/dt"] = "2026-12-19T03:00:00+00:00"  # still the 18th in Toronto
    f["weather/weather.home/daily/0/cond"] = "rainy"
    f["weather/weather.home/daily/0/hi"] = 7.0
    out = render(W["weather"]({}), sview(f, tz="America/Toronto"), 60, 12, LINUX)
    assert "07:00" in out and "12:00" not in out  # 12:00 UTC is 07:00 in Toronto (UTC-5)
    assert "Fri 18" in out
    assert "12:00" in render(W["weather"]({}), sview(f, tz="UTC"), 60, 12, LINUX)


# ---- 4, 5, 6. tiles --------------------------------------------------------------------------------------------------


def many(n):
    f = {}
    for i in range(n):
        num(f, f"sensor.st_0001_m{i:02d}", f"ST-0001 Metric {i:02d}", 10 + i, unit="W")
    return f


def test_tiles_say_how_many_do_not_fit():
    out = render(W["tiles"]({"size": "small"}), sview(many(30)), 50, 7, LINUX)
    assert "+" in out and "more" in out


def test_tiles_drop_the_common_prefix_and_take_names():
    assert shorten_labels(["ST-0001 Wind", "ST-0001 Rain", "ST-0001 Lux"]) == ["Wind", "Rain", "Lux"]
    assert shorten_labels(["Wind"]) == ["Wind"]
    assert shorten_labels(["ST-0001 Wind", "ST-0001 Wind"]) == ["ST-0001 Wind", "ST-0001 Wind"]
    f = many(3)
    out = render(W["tiles"]({"names": {"sensor.st_0001_m01": "Roof"}}), sview(f), 70, 4, LINUX)
    assert "Roof" in out and "ST-0001" not in out
    out = render(W["entities"]({"names": {"sensor.st_0001_m01": "Roof"}, "group": "none"}), sview(f), 70, 6, LINUX)
    assert "Roof" in out and "ST-0001" not in out


def test_tiles_fill_the_box_and_draw_big_values():
    f = {}
    num(f, "sensor.t1", "Outdoor", 21.4, unit="°C")
    num(f, "sensor.t2", "Indoor", 19.8, unit="°C", spark=[19, 19.5, 20, 19.8, 19.9, 20.1])
    out = render(W["tiles"]({}), sview(f), 80, 12, LINUX_BLOCKS)
    rows = out.splitlines()
    assert any("▀" in r or "█" in r for r in rows[:12])  # big digits
    assert "21.4" not in out  # the number is drawn, not printed
    # two tiles share the 80 columns: the second starts at 40, not at 22
    assert rows[0].index("Indoor") == 40
    small = render(W["tiles"]({"size": "small"}), sview(f), 80, 12, LINUX_BLOCKS)
    assert small.splitlines()[1].startswith("21.4 °C")  # label, value, history: three rows, no big digits
    big = render(W["tiles"]({"size": "big"}), sview(f), 80, 3, LINUX_BLOCKS)
    assert "21.4 °C" in big  # too small for big digits: the text form


def test_tiles_pick_the_grid_with_the_biggest_tiles_and_one_digit_size():
    """192x54 (a Pi with a 10x20 font), nine tiles: 3 x 3 big tiles, not 8 narrow columns with the bottom empty;
    every tile's digits have the same height."""
    f = {}
    for i in range(9):
        num(f, f"sensor.m{i}", f"Load{i} metric", [3.4, 101.5, 7, 12.25, 0, 55, 9.9, 18, 1][i], unit="W")
    out = render(W["tiles"]({}), sview(f), 192, 54, LINUX_BLOCKS).split("--- fg")[0].splitlines()
    heads = [(y, ln.count("metric")) for y, ln in enumerate(out) if "metric" in ln]
    assert [n for _, n in heads] == [3, 3, 3]  # three rows of three tiles
    assert heads[-1][0] >= 30  # the rows spread over the box
    first = [ln for ln in out[1:heads[1][0]] if "█" in ln or "▀" in ln or "▄" in ln]
    second = [ln for ln in out[heads[1][0] + 1:heads[2][0]] if "█" in ln or "▀" in ln or "▄" in ln]
    assert len(first) >= 8 and len(first) == len(second)  # big, and the same size in every row


# ---- 7. sparklines ---------------------------------------------------------------------------------------------------


def line_of(values, w=20, **kw):
    g = Grid(w, 1)
    spark(Canvas(g, 0, 0, w, 1, LINUX_BLOCKS.glyphs), 0, 0, w, values, **kw)
    return g.text_lines()[0]


def test_flat_series_stay_flat_and_short_ones_are_hidden():
    assert len(set(line_of([0.0, 0.4, 0.1, 0.8, 0.2, 0.5, 0.0, 0.9], unit="W").strip())) <= 2  # noise under the floor
    low = line_of([0.0, 0.4, 0.1, 0.8, 0.2, 0.5, 0.0, 0.9], unit="W")
    assert "█" not in low  # not a full-height zigzag
    real = line_of([0, 50, 100, 20, 80, 10, 90, 30], unit="W")
    assert "█" in real and "▁" in real
    assert line_of([1, 5, 2], unit="W").strip() == ""  # three points are not a history
    right = line_of([1, 2, 3, 4, 5, 6, 7, 8], w=20, min_span=1)
    assert right.startswith(" " * 12) and right.rstrip() == right  # right-aligned
    assert spark_span_floor([100.0, 101.0], "") == pytest.approx(5.05)
    assert spark_span_floor([0.0, 1.0], "W", min_span=0.1) == 0.1


# ---- 8. climate --------------------------------------------------------------------------------------------------------


def test_climate_ignores_disks_and_outside_and_hides_empty_columns():
    f = {}
    num(f, "sensor.living_temp", "Living room temperature", 21.5, unit="°C", cls="temperature", area="Living room")
    num(f, "sensor.nas_disk_1_temperature", "NAS disk 1 temperature", 41, unit="°C", cls="temperature", area="Office")
    num(f, "sensor.garden_temp", "Garden temperature", 3, unit="°C", cls="temperature", area="Outside")
    out = render(W["climate"]({}), sview(f), 60, 8, LINUX)
    assert "Living room" in out and "21.5" in out
    assert "Office" not in out and "Outside" not in out and "41" not in out
    assert "HUM" not in out and "SET" not in out and "ACTION" not in out  # nothing to show: no column
    out = render(W["climate"]({"exclude_areas": []}), sview(f), 60, 8, LINUX)
    assert "Outside" in out
    out = render(W["climate"]({"exclude_areas": ["living room"]}), sview(f), 60, 8, LINUX)
    assert "Living room" not in out


def test_climate_prefers_climate_entities():
    f = {}
    ent(f, "climate.hall", "Hall", "heat", area="Hall")
    f.update({"entity/climate.hall/cur_temp": 20.0, "entity/climate.hall/setpoint": 21.0})
    num(f, "sensor.hall_temp", "Hall temp", 25.0, unit="°C", cls="temperature", area="Hall")
    out = render(W["climate"]({}), sview(f), 60, 8, LINUX)
    assert "20.0" in out and "25.0" not in out


# ---- 10. empty table columns ---------------------------------------------------------------------------------------------


def test_tables_hide_columns_that_are_empty_in_every_row():
    cols = (Column("NAME", 4, 9), Column("TYPE", 4, 5), Column("ALT", 3, 6, "r"))
    rows = [("a", "-", "10"), ("b", "--", "20")]
    assert non_empty_columns(cols, rows) == [0, 2]
    g = Grid(30, 4)
    draw_table(Canvas(g, 0, 0, 30, 4, LINUX.glyphs), cols, rows)
    assert "TYPE" not in g.text_lines()[0] and "ALT" in g.text_lines()[0]
    g = Grid(30, 4)
    draw_table(Canvas(g, 0, 0, 30, 4, LINUX.glyphs), cols, rows, hide_empty=False)
    assert "TYPE" in g.text_lines()[0]
    assert non_empty_columns(cols, []) == [0, 1, 2]  # no rows: the header stays


# ---- 11. entities keep the configured order ---------------------------------------------------------------------------------


def test_entities_keep_the_configured_order():
    f = {}
    num(f, "sensor.a", "Alpha", 1)
    num(f, "sensor.b", "Bravo", 2)
    num(f, "sensor.c", "Charlie", 3)
    out = render(W["entities"]({"entities": ["sensor.c", "sensor.a", "sensor.b"]}), sview(f), 60, 6, LINUX)
    assert out.index("Charlie") < out.index("Alpha") < out.index("Bravo")
    out = render(W["entities"]({}), sview(f), 60, 6, LINUX)
    assert out.index("Alpha") < out.index("Bravo") < out.index("Charlie")


def test_entities_say_how_many_more():
    out = render(W["entities"]({"group": "none"}), sview(many(30)), 70, 6, LINUX)
    assert "+" in out and "more" in out


# ---- 13. energy with power only -----------------------------------------------------------------------------------------------


def test_energy_with_only_power_is_big_with_history():
    f = {"energy/power": 412.0, "energy/power_unit": "W",
         "energy/power_spark": [300.0, 350.0, 500.0, 420.0, 380.0, 612.0, 400.0, 412.0]}
    out = render(W["energy"]({}), sview(f), 40, 10, LINUX_BLOCKS)
    assert "recent peak 612 W" in out and ("█" in out or "▀" in out)
    assert "Power now" in out
    one = render(W["energy"]({}), sview(f), 30, 2, LINUX)  # too small: still readable
    assert "412" in one
    both = render(W["energy"]({}), sview({**f, "energy/today": 5.0, "energy/today_unit": "kWh"}), 40, 10, LINUX)
    assert "Energy today" in both


# ---- 14. timestamps ------------------------------------------------------------------------------------------------------------


def test_timestamp_entities_are_shown_as_local_time():
    now = 1_800_000_000.0  # 2027-01-15 08:00:00 UTC
    assert fmt_stamp("2027-01-15T11:30:00+00:00", now, "UTC") == "in 3h"
    assert fmt_stamp("2027-01-15T07:55:00+00:00", now, "UTC") == "5 min ago"
    assert fmt_stamp("2027-01-15T22:30:00+00:00", now, "America/Toronto") == "17:30"  # later today, local
    assert fmt_stamp("2027-01-16T12:31:00+00:00", now, "America/Toronto") == "Jan 16 07:31"
    assert fmt_stamp("not a time", now, "UTC") == "not a time"
    f = {}
    ent(f, "sensor.sun_next_rising", "Next rising", "2027-01-16T12:31:00+00:00", cls="timestamp")
    out = render(W["entities"]({"group": "none"}), sview(f, now=now, tz="America/Toronto"), 50, 4, LINUX)
    assert "Jan 16 07:31" in out and "2027-01-16T12" not in out
