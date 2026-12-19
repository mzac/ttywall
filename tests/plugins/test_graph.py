"""The core ``graph`` widget (#319), the series in the state store and the theme pixel roles (synthetic data)."""

from __future__ import annotations

import pytest

from tests.plugins.fakes.unifi import synthetic_history
from tests.plugins.harness import LINUX_BLOCKS, XTERM, check_golden
from ttywall.core import pageoptions
from ttywall.core.state import MAX_SERIES_POINTS, Series, Snapshot, SourceState, SourceStatus, SourceView, Store
from ttywall.plugins.base import PixelEnv
from ttywall.plugins.unifi import parse_wan_history
from ttywall.render import themes
from ttywall.render.graphwidget import GraphWidget

NOW = 1_700_000_000.0
SERIES = parse_wan_history({"wan_activity": {"total_activity": {"history": synthetic_history()}}})


def view(series=SERIES, now: float = NOW, facts=None) -> SourceView:
    return SourceView("u", (), {"wan/ip": "203.0.113.7"} if facts is None else facts, SourceStatus(state=SourceState.FRESH, last_ok=now), now, "UTC",
                      {s.name: s for s in series})


def test_golden_frames():
    sizes = (("40x8", 40, 8, (LINUX_BLOCKS, XTERM)), ("80x24", 80, 24, (LINUX_BLOCKS, XTERM)),
             ("160x45", 160, 45, (LINUX_BLOCKS,)), ("240x67", 240, 67, (LINUX_BLOCKS,)))
    check_golden("graph_wan", GraphWidget({}), view(), sizes)


@pytest.mark.parametrize("size", [(1, 1), (12, 3), (40, 8), (41, 7), (60, 12)])
def test_small_boxes_do_not_fail(size):
    from ttywall.render.cells import Canvas, Grid

    g = Grid(*size)
    GraphWidget({}).render(view(), Canvas(g, 0, 0, *size), __import__("tests.plugins.harness", fromlist=["x"]).LINUX_BLOCKS)


def test_no_data_says_so_and_has_no_pixels():
    from ttywall.render.cells import Canvas, Grid

    g = Grid(40, 8)
    w = GraphWidget({})
    from tests.plugins.harness import LINUX_BLOCKS as P

    w.render(view(()), Canvas(g, 0, 0, 40, 8, P.glyphs), P)
    assert "no graph data" in g.text_lines()[0]
    assert w.pixel_state(view(()), PixelEnv(), NOW) is None


def test_pixel_token_changes_with_data_and_minute_only():
    w, env = GraphWidget({}), PixelEnv(timezone="UTC")
    t0 = w.pixel_state(view(), env, NOW)
    assert t0 is not None and t0 == w.pixel_state(view(now=NOW + 30), env, NOW + 30)      # same minute, same data
    assert t0 != w.pixel_state(view(now=NOW + 61), env, NOW + 61)                          # the minute ticked
    longer = tuple(Series(s.name, s.unit, s.points + ((NOW + 300, 1.0),)) for s in SERIES)
    assert t0 != w.pixel_state(view(longer), env, NOW)                                     # new data
    assert t0 != w.pixel_state(view(), PixelEnv(timezone="UTC", colours=(("graph_down", (1, 2, 3)),)), NOW)
    assert GraphWidget({"pixels": "off"}).pixel_state(view(), env, NOW) is None


@pytest.mark.parametrize("size", [(1920, 1080), (480, 270), (800, 600), (1000, 300), (64, 40)])
def test_picture_is_exactly_the_box(size):
    img = GraphWidget({}).render_pixels(view(), PixelEnv(timezone="UTC"), *size, NOW)
    assert img.size == size and img.mode == "RGB"
    assert img.getpixel((2, 2)) is not None


def test_theme_pixel_colours_reach_the_picture():
    w = GraphWidget({"stats": False, "strip": False})
    a = w.render_pixels(view(), PixelEnv(timezone="UTC"), 960, 540, NOW)
    b = w.render_pixels(view(), PixelEnv(timezone="UTC", colours=(("graph_down", (255, 0, 0)),)), 960, 540, NOW)
    assert a.tobytes() != b.tobytes()
    th = themes.theme_from_doc("g", {"palette": ["102030"] * 16, "roles": {"graph_down": 3}})
    assert th.pixel_colours() == (("graph_down", (0x10, 0x20, 0x30)),)
    assert len(th.remap()) == 24
    assert themes.PIXEL_ROLE_DEFAULTS["graph_down"] == (64, 200, 255)


def test_options_are_checked():
    page = lambda o: {"p": {"boxes": [{"widget": "u.graph", "options": o}]}}  # noqa: E731
    types = {"u": "unifi"}
    assert pageoptions.check_pages(page({"hours": 12, "title": "WAN", "down": "wan.rx", "pixels": "off"}), types) == []
    assert pageoptions.check_pages(page({"hours": 0}), types)
    assert pageoptions.check_pages(page({"nope": 1}), types)


def test_series_in_the_store_replace_merge_and_are_bounded():
    s = Store()
    s.publish("u", Snapshot(series=(Series("a", "ms", ((1, 1), (2, 2))), Series("b", "%", ((1, 1),)))))
    assert set(s.view("u").series) == {"a", "b"}
    s.publish("u", Snapshot(series=(Series("a", "ms", ((3, 3),)),), partial=True))
    assert set(s.view("u").series) == {"a", "b"} and s.view("u").series["a"].points == ((3.0, 3.0),)
    s.publish("u", Snapshot(series=(Series("c", "", ()),)))
    assert set(s.view("u").series) == {"c"}
    big = Series("x", "", tuple((i, i) for i in range(MAX_SERIES_POINTS + 50)))
    assert len(big.points) == MAX_SERIES_POINTS and big.points[-1][0] == MAX_SERIES_POINTS + 49
    assert Series("n", "", ((1, float("nan")), (2, "x"), (3, 4))).points == ((3.0, 4.0),)
    s.remove_source("u")
    assert not s.view("u").series


def test_wan_history_parser_tolerates_garbage():
    assert parse_wan_history({}) == () and parse_wan_history({"wan_activity": {"total_activity": {"history": 3}}}) == ()
    assert parse_wan_history({"wan_activity": {"total_activity": {"history": [{"timestamp": 1000, "avg_rx_rate_bps": None}, "x"]}}}) == ()
    ser = parse_wan_history({"wan_activity": {"total_activity": {"history": [
        {"timestamp": 1000, "avg_rx_rate_bps": 5}, {"timestamp": 2000, "avg_rx_rate_bps": None}]}}})
    assert ser[0].points == ((1.0, 5.0),) and ser[2].points == ()      # a missing value is a gap, not a zero


def test_wan_address_in_the_header():
    w = GraphWidget({})
    d = w.data(view(facts={"wan/ip": "203.0.113.7", "wan2/ip": "198.51.100.20\x1b"}))
    assert d.subtitle.startswith("WAN  203.0.113.7  198.51.100.20  ·  last 24 h")
    assert "\x1b" not in d.subtitle
    assert GraphWidget({"ip": ""}).data(view()).subtitle.startswith("WAN  ·  last 24 h")
    assert GraphWidget({}).data(view(facts={})).subtitle.startswith("WAN  ·  ")
    env = PixelEnv(timezone="UTC")
    assert w.pixel_state(view(), env, NOW) != w.pixel_state(view(facts={"wan/ip": "203.0.113.8"}), env, NOW)
    assert GraphWidget({"hours": 12}).data(view()).span == "12 h"


def test_free_text_subtitle():
    assert GraphWidget({"subtitle": "Backup line via node1"}).data(view()).subtitle == "Backup line via node1"
    assert GraphWidget({"subtitle": ""}).data(view()).subtitle.startswith("WAN  203.0.113.7")
    assert GraphWidget({"subtitle": "A\x1bB"}).subtitle == "AB"
    assert len(GraphWidget({"subtitle": "x" * 200}).subtitle) == 80


def test_long_subtitle_stops_before_updated_in_pixels():
    from ttywall.render.gfx import graphpic as G

    d = GraphWidget({"title": "T" * 40, "subtitle": "S" * 80}).data(view())
    plain = GraphWidget({"title": "T" * 40, "subtitle": "S" * 80}).data(view())
    plain.subtitle = ""
    img, ref = G.draw(1920, 1080, d), G.draw(1920, 1080, plain)
    upd = G.ImageDraw.Draw(ref).textlength(d.updated, font=G._font(26))
    box = (int(1920 - 48 - upd - 4), 30, 1920 - 48, 80)  # around "updated HH:MM" on the right of the header
    assert img.crop(box).tobytes() == ref.crop(box).tobytes()


def test_link_name_in_the_subtitle():
    assert GraphWidget({"link": "Backup line"}).data(view()).subtitle.startswith("Backup line  203.0.113.7  ·  last 24 h")
    assert GraphWidget({"link": ""}).data(view()).subtitle.startswith("203.0.113.7  ·  last 24 h")
    assert GraphWidget({"link": "", "ip": ""}).data(view()).subtitle.startswith("last 24 h")
    assert GraphWidget({"link": "Fibre\x1b"}).link == "Fibre"
    env = PixelEnv(timezone="UTC")
    assert GraphWidget({}).pixel_state(view(), env, NOW) != GraphWidget({"link": "X"}).pixel_state(view(), env, NOW)


def _frame(w: int, h: int) -> list[str]:
    from tests.plugins.harness import LINUX_BLOCKS
    from ttywall.render.cells import Canvas, Grid

    g = Grid(w, h)
    GraphWidget({}).render(view(), Canvas(g, 0, 0, w, h, LINUX_BLOCKS.glyphs), LINUX_BLOCKS)
    return g.text_lines()


def test_text_version_has_time_labels_and_loss_ticks():
    lines = _frame(80, 24)
    axis = next(ln for ln in lines if "03:00" in ln)
    assert "00:00" in axis and "21:00" in axis
    strip = lines[-1]
    assert "!" in strip and "! = loss" in strip
    small = _frame(40, 8)                                   # too small for the axis labels: none
    assert not any(":00" in ln for ln in small)


def test_text_strip_covers_the_whole_range():
    from types import SimpleNamespace

    lat = tuple((i * 300.0, 10.0 + (30.0 if i == 5 else 0.0)) for i in range(288))    # 24 h of 5 min points
    loss = ((5 * 300.0, 2.0), (280 * 300.0, 1.0), (100 * 300.0, 0.1))                    # 0.1 % is under the tick limit
    vals, ticks = GraphWidget._strip_columns(SimpleNamespace(latency=lat, loss=loss, step=300.0), 48, 0.5)
    assert len(vals) == 48 and max(vals) == 40.0 and vals[0] == 40.0                     # the early spike is not cut off
    assert ticks == [0, 46]
    vals, ticks = GraphWidget._strip_columns(SimpleNamespace(latency=lat[:10], loss=loss, step=300.0), 48, 0.5)
    assert len(vals) == 10 and ticks == [5]
