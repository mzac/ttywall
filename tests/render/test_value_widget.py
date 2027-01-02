"""The core ``value`` widget (#158): big numbers from facts and items, thresholds, tiles, missing data."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden, info
from ttywall.core.pageoptions import check_pages, clean_pages
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, SourceState, Store
from ttywall.render import valuewidget as V
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM_ASCII


def mk_store(clock=None, **facts) -> Store:
    s = Store(clock=clock or FakeClock(T0))
    s.register_source("ups", 30, widgets={})
    s.register_source("ha", 30, widgets={})
    s.publish("ups", Snapshot(
        items=(Item("bat", "Battery", Severity.WARN, "78 % charge"), Item("fan", "Fan", Severity.OK, "ok")),
        facts={"load": 42.5, "runtime": 1234, "temp": 71.2, "name": "rack\x1b[31m", "str": "17", **facts}))
    s.publish("ha", Snapshot(facts={"power": 3456.0}))
    s.tick()
    return s


def draw(store, options, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    c = Canvas(g, glyphs=profile.glyphs)
    V.draw_value(c, store, options, store.clock())
    return g, "\n".join(g.text_lines())


def colours(g, chars="█▀▄"):
    """Foreground colours of the cells that show one of ``chars`` (the big digits)."""
    return {g.fg[i] for i in range(g.cols * g.rows) if chr(g.cp[i]) in chars}


@pytest.mark.parametrize("w,h", [(14, 3), (38, 6), (40, 8), (58, 20), (150, 55), (238, 65)])
def test_fits_every_size(w, h):
    g, out = draw(mk_store(), {"source": "ups", "fact": "load", "unit": "%", "label": "Load"}, w, h)
    lines = out.split("\n")
    assert len(lines) == h and all(len(ln) == w for ln in lines)
    assert "%" in out  # the unit is always there
    if h >= 6:
        assert "█" in out and "Load" in out  # big digits and the label
        assert colours(g) == {W.C_WHITE}
    else:
        assert "42.5" in out  # text


def test_bigger_box_bigger_digits():
    s = mk_store()
    _, small = draw(s, {"source": "ups", "fact": "load"}, 30, 8)
    _, big = draw(s, {"source": "ups", "fact": "load"}, 120, 40)
    rows = lambda t: sum(1 for ln in t.split("\n") if ln.strip())
    assert rows(big) > rows(small) >= 3


def test_small_box_falls_back_to_text():
    _, out = draw(mk_store(), {"source": "ups", "fact": "load", "unit": "%", "label": "UPS"}, 30, 2)
    assert "42.5" in out and "%" in out


def test_digits_format_and_compact():
    assert V.format_number(3.14159, 1) == ("3.1", "")
    assert V.format_number(3.0, None) == ("3", "")
    assert V.format_number(3.14159, None) == ("3.14", "")
    assert V.format_number(1234, None, "compact") == ("1.2", "k")
    assert V.format_number(2_500_000, 0, "compact") == ("2", "M")
    assert V.format_number(999_950, None, "compact") == ("1", "M")  # not "1000k"
    assert V.format_number(999.4, None, "compact") == ("999.4", "")
    assert V.format_number(-0.001, 1) == ("0.0", "")  # no "-0"
    assert V.format_number(-0.4, 0) == ("0", "")
    assert V.format_number(-12.5, 1) == ("-12.5", "")


@pytest.mark.parametrize("value,expect", [(10, W.C_GREEN), (50, W.C_AMBER), (90, W.C_RED)])
def test_thresholds_above(value, expect):
    s = mk_store(load=float(value))
    opts = {"source": "ups", "fact": "load", "thresholds": {"warn": 40, "crit": 80}}
    rd = V.read(s, opts, "", s.clock())
    assert rd.fg == expect and not rd.dim
    g, _ = draw(s, opts, 40, 8)
    assert colours(g) == {expect}  # the digits on screen carry the colour


@pytest.mark.parametrize("value,expect", [(90, W.C_GREEN), (30, W.C_AMBER), (5, W.C_RED)])
def test_thresholds_below(value, expect):
    s = mk_store(load=float(value))
    rd = V.read(s, {"source": "ups", "fact": "load",
                    "thresholds": {"warn": 40, "crit": 10, "direction": "below"}}, "", s.clock())
    assert rd.fg == expect


def test_no_thresholds_is_white_and_item_follows_severity():
    s = mk_store()
    assert V.read(s, {"source": "ups", "fact": "load"}, "", s.clock()).fg == W.C_WHITE
    rd = V.read(s, {"source": "ups", "item": "bat"}, "", s.clock())
    assert rd.number == "78" and rd.fg == W.C_AMBER and rd.label == "Battery"
    assert V.read(s, {"source": "ups", "item": "bat", "label": "UPS charge"}, "", s.clock()).label == "UPS charge"


def test_item_without_number_shows_its_text():
    s = mk_store()
    rd = V.read(s, {"source": "ups", "item": "fan"}, "", s.clock())
    assert rd.number == "" and rd.text == "ok" and rd.fg == W.C_GREEN


@pytest.mark.parametrize("spec", [{"source": "ups", "fact": "nope"}, {"source": "ups", "item": "nope"},
                                  {"source": "gone", "fact": "load"}])
def test_missing_data_is_dashes_and_dim(spec):
    s = mk_store()
    rd = V.read(s, spec, "", s.clock())
    assert rd.text == "--" and rd.dim and rd.number == ""
    g, out = draw(s, spec, 40, 8)
    assert "▀" in out and colours(g) == {W.C_DIM}  # big dim dashes
    _, out = draw(s, spec, 30, 2)
    assert "--" in out  # text when there is no room


def test_stale_source_dims_the_value():
    c = FakeClock(T0)
    s = mk_store(c)
    c.advance(10_000)
    s.tick()
    assert s.view("ups").status.state is not SourceState.FRESH
    rd = V.read(s, {"source": "ups", "fact": "load"}, "", s.clock())
    assert rd.dim and rd.number == "42.5"
    g, out = draw(s, {"source": "ups", "fact": "load", "thresholds": {"warn": 10}}, 40, 8)
    assert "█" in out and colours(g) == {W.C_DIM}  # still big, but dim (no threshold colour for an old value)
    g, out = draw(s, {"source": "ups", "fact": "load"}, 30, 2)
    assert "42.5" in out and colours(g, "4") == {W.C_DIM}


def test_untrusted_text_is_sanitised():
    s = mk_store()
    _, out = draw(s, {"source": "ups", "fact": "name", "label": "bad\x1b[2Jlabel"}, 40, 6)
    assert "\x1b" not in out and "rack" in out


def test_numeric_string_fact_is_a_number():
    s = mk_store()
    assert V.read(s, {"source": "ups", "fact": "str"}, "", s.clock()).number == "17"


def test_bar_needs_min_and_max():
    s = mk_store()
    rd = V.read(s, {"source": "ups", "fact": "load", "min": 0, "max": 100}, "", s.clock(), bar=True)
    assert rd.fraction == pytest.approx(0.425)
    assert V.read(s, {"source": "ups", "fact": "load", "min": 0}, "", s.clock(), bar=True).fraction is None
    _, out = draw(s, {"source": "ups", "fact": "load", "min": 0, "max": 100}, 40, 14)
    assert "░" in out or "▒" in out or "█" in out


def test_trend_arrow_after_history():
    c = FakeClock(T0)
    s = mk_store(c)
    opts = {"source": "ups", "fact": "load", "trend": True}
    assert V.read(s, opts, "", c()).trend == 0  # first sample: no history yet
    c.advance(120)
    s.publish("ups", Snapshot(facts={"load": 60.0}, partial=True))
    assert V.read(s, opts, "", c()).trend == 1
    c.advance(120)
    s.publish("ups", Snapshot(facts={"load": 20.0}, partial=True))
    assert V.read(s, opts, "", c()).trend == -1
    assert V.read(s, {**opts, "fact": "temp"}, "", c()).trend == 0  # a value with one sample only
    c.advance(TW := V.TREND_WINDOW + 60)
    assert V.read(s, opts, "", c()).trend == 0  # older samples left the window: steady
    s.publish("ups", Snapshot(facts={"load": 90.0}, partial=True))
    c.advance(120)
    g, out = draw(s, {**opts, "unit": "%"}, 60, 12)
    assert "% ▲" in out  # the arrow beside the unit
    assert TW > 0


def test_trend_from_the_source_history():
    s = mk_store()
    s.publish("ha", Snapshot(facts={"entity/sensor.t/value": 21.0, "entity/sensor.t/spark": [30.0] * 20 + [25.0] * 5 + [21.0],
                                    "entity/sensor.p/value": 5.0, "entity/sensor.p/spark": [1.0, 5.0],
                                    "entity/sensor.q/value": 5.0, "entity/sensor.q/spark": [5.0, 5.0]}))
    s.tick()
    rd = lambda k: V.read(s, {"source": "ha", "fact": f"entity/sensor.{k}/value", "trend": True}, "", s.clock()).trend
    assert rd("t") == -1  # compares with ten samples back (25), at once: no waiting for own samples
    assert rd("p") == 1 and rd("q") == 0
    s.publish("ha", Snapshot(facts={"entity/sensor.t/value": 25.0, "entity/sensor.t/spark": [30.0] * 20 + [25.0] * 11}))
    s.tick()
    assert rd("t") == 0  # the hour-old 30 is outside the window


def test_trend_arrow_in_tiles():
    c = FakeClock(T0)
    s = mk_store(c)
    opts = {"source": "ups", "values": [{"fact": "load", "label": "Load", "unit": "%", "trend": True},
                                         {"fact": "temp", "label": "Temp", "unit": "C"}]}
    draw(s, opts, 80, 24)
    c.advance(120)
    s.publish("ups", Snapshot(facts={"load": 60.0}, partial=True))
    _, out = draw(s, opts, 80, 24)
    assert "█" in out and "% ▲" in out


def test_tiles_share_one_digit_size():
    s = mk_store()
    opts = {"source": "ups", "values": [{"fact": "load", "label": "Load", "unit": "%"},
                                         {"fact": "temp", "label": "Temp", "unit": "C"},
                                         {"fact": "nope", "label": "Gone"},
                                         {"source": "ha", "fact": "power", "label": "Power", "unit": "W"}]}
    g, out = draw(s, opts, 80, 24)
    for word in ("Load", "Temp", "Gone", "Power"):
        assert word in out
    assert colours(g) == {W.C_WHITE, W.C_DIM}  # big digits, and a big dim "--" for the missing one
    heights = []
    for x0 in (0, 40):  # two columns of tiles: the digits of every tile are the same height
        rows = [y for y in range(10) if any(chr(g.cp[y * 80 + x]) in "█▀▄" for x in range(x0, x0 + 39))]
        heights.append(len(rows))
    assert heights[0] == heights[1] > 3


def test_stale_tiles_keep_big_dim_digits():
    c = FakeClock(T0)
    s = mk_store(c)
    c.advance(10_000)
    s.tick()
    g, out = draw(s, {"source": "ups", "values": [{"fact": "load", "label": "Load"},
                                                   {"fact": "temp", "label": "Temp"}]}, 80, 12)
    assert "█" in out and colours(g) == {W.C_DIM}


def test_tiles_small_box_still_lists_values():
    s = mk_store()
    opts = {"source": "ups", "values": [{"fact": "load", "label": "Load"}, {"fact": "temp", "label": "Temp"}]}
    _, out = draw(s, opts, 40, 6)
    assert "42.5" in out and "71.2" in out


def test_ascii_profile_has_no_wide_glyphs():
    _, out = draw(mk_store(), {"source": "ups", "fact": "load", "unit": "%", "label": "Load"}, 40, 12, XTERM_ASCII)
    assert all(ord(ch) < 0x80 for ch in out)


def test_missing_selector_is_a_notice():
    _, out = draw(mk_store(), {"source": "ups"}, 40, 4)
    assert "set item, fact or values" in out


# ---- option checking ---------------------------------------------------------------------------------------


def page(**options):
    return {"p1": {"grid": {"cols": 2, "rows": 2}, "boxes": [{"widget": "value", "at": [0, 0, 2, 2], "options": options}]}}


def test_options_are_checked():
    assert check_pages(page(source="ups", fact="load", unit="%", digits=1), {}) == []
    assert check_pages(page(values=[{"source": "ups", "fact": "a"}]), {}) == []
    assert "digits" in check_pages(page(source="ups", fact="load", digits=9), {})[0]
    assert "unknown option" in check_pages(page(source="ups", fact="load", colour="red"), {})[0]
    assert "direction" in check_pages(page(fact="a", thresholds={"warn": 1, "direction": "up"}), {})[0]
    assert check_pages(page(source="ups"), {})  # nothing to show
    cleaned = clean_pages(page(source="ups", fact="load", digits=9), {})
    assert "digits" not in cleaned["p1"]["boxes"][0]["options"]


def test_holding_page_counts_value_boxes():
    from ttywall.core.dashboards import holding_pages

    class Cfg:
        pages = page(source="ups", item="bat")

    s = mk_store()
    s.publish("ups", Snapshot(items=(Item("bat", "Battery", Severity.CRIT, "5 %"),), partial=True))
    assert holding_pages(s, Cfg, ["p1"]) == ["p1"]


# ---- goldens on a whole page (LOOK at them when regenerating) ------------------------------------------------

BOXES = [
    {"widget": "value", "at": [0, 0, 6, 12], "title": "UPS LOAD", "options": {
        "source": "ups", "fact": "load", "unit": "%", "label": "Load", "min": 0, "max": 100,
        "thresholds": {"warn": 40, "crit": 80}}},
    {"widget": "value", "at": [6, 0, 6, 12], "title": "RACK", "options": {"source": "ups", "values": [
        {"fact": "load", "label": "Load", "unit": "%", "thresholds": {"warn": 40}},
        {"fact": "temp", "label": "Temp", "unit": "C", "digits": 0},
        {"item": "bat", "label": "Battery", "unit": "%", "thresholds": {"warn": 90, "direction": "below"}},
        {"source": "ha", "fact": "power", "label": "Power", "unit": "W", "format": "compact"},
        {"fact": "nope", "label": "Missing"}]}},
]


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (80, 24)])
def test_golden(cols, rows):
    s = mk_store()
    s.pages = {"vals": {"title": "Values", "grid": {"cols": 12, "rows": 12}, "boxes": BOXES}}
    g = render_page(s, "vals", cols, rows, LINUX_BLOCKS, 0,
                    info(page_name="vals", page_count=1, now=s.clock()))
    check_golden(f"value_{cols}x{rows}", g)


def test_an_unknown_item_is_grey_whatever_the_box_thresholds_say():
    """#794: an MQTT topic that went silent keeps its last number in an unknown item while the source is fresh."""
    s = mk_store()
    s.publish("ha", Snapshot(items=(Item("t", "Freezer 1", Severity.UNKNOWN, "-78 C (no message for 20m)"),)))
    opts = {"source": "ha", "item": "t", "thresholds": {"warn": -70, "crit": -60}}
    rd = V.read(s, opts, "", s.clock())
    assert rd.number == "-78" and rd.dim and rd.fg == W.C_DIM
    g, _ = draw(s, opts, 40, 8)
    assert colours(g) == {W.C_DIM}
