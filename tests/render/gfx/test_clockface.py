"""Pixel clock (#157): the clock widget as a pixel box, both faces, sizes, 12h, text fallback, layer integration."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugin_api import PixelEnv  # noqa: E402
from ttywall.plugins.clock import ClockPlugin, ClockWidget, clock_facts  # noqa: E402
from ttywall.render.gfx.layer import LayerScene  # noqa: E402
from ttywall.render.info import HeaderInfo  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402

T0 = 1_800_000_000.0
ENV = PixelEnv(source="clk", fg=(240, 240, 240), bg=(0, 0, 0), accent=(0, 200, 200))


class V:
    def __init__(self, t=T0, hf="24h"):
        self.facts = clock_facts(t, "UTC", hf)


def test_token_changes_every_second_and_only_then():
    w = ClockWidget()
    a, b, c = (w.pixel_state(V(t), ENV, t) for t in (T0, T0 + 0.4, T0 + 1))
    assert a == b and a != c and hash(a)


def test_token_follows_options_and_colours():
    base = ClockWidget().pixel_state(V(), ENV, T0)
    assert ClockWidget({"style": "analog"}).pixel_state(V(), ENV, T0) != base
    assert ClockWidget({"seconds": False}).pixel_state(V(), ENV, T0) != base
    assert ClockWidget({"hour_format": "12h"}).pixel_state(V(), ENV, T0) != base
    assert ClockWidget().pixel_state(V(), PixelEnv(fg=(1, 2, 3)), T0) != base
    assert ClockWidget({"seconds": False}).pixel_state(V(T0), ENV, T0) == \
        ClockWidget({"seconds": False}).pixel_state(V(T0 + 1), ENV, T0)    # no seconds: a second costs nothing


def test_pixels_off_and_no_facts_give_text():
    assert ClockWidget({"pixels": "off"}).pixel_state(V(), ENV, T0) is None

    class Empty:
        facts: dict = {}
    assert ClockWidget().pixel_state(Empty(), ENV, T0) is None


@pytest.mark.parametrize("opts", [{}, {"style": "analog"}, {"hour_format": "12h"}, {"style": "analog", "hour_format": "12h"},
                                  {"seconds": False, "date": False}])
def test_every_size_renders_exactly_and_something_is_drawn_when_big(opts):
    w = ClockWidget(opts)
    for ww, hh in [(1, 1), (3, 40), (40, 3), (7, 7), (24, 12), (60, 30), (200, 100), (640, 360), (160, 320), (400, 400)]:
        img = w.render_pixels(V(), ENV, ww, hh, T0)
        assert img.size == (ww, hh) and img.mode == "RGB"
    assert w.render_pixels(V(), ENV, 320, 200, T0).getbbox() is not None


def test_digital_colours_follow_the_env_and_differ_per_second():
    w = ClockWidget()
    a = w.render_pixels(V(), ENV, 320, 160, T0)
    b = w.render_pixels(V(T0 + 1), ENV, 320, 160, T0 + 1)
    assert a.tobytes() != b.tobytes()
    red = w.render_pixels(V(), PixelEnv(fg=(250, 0, 0), bg=(0, 0, 20), accent=(250, 0, 0)), 320, 160, T0)
    assert red.getpixel((0, 0)) == (0, 0, 20) and not any(p[1] > 40 for p in red.getdata())


def test_analog_second_hand_moves():
    w = ClockWidget({"style": "analog"})
    assert w.render_pixels(V(), ENV, 300, 300, T0).tobytes() != w.render_pixels(V(T0 + 15), ENV, 300, 300, T0).tobytes()


def test_12h_marker_is_in_the_token():
    pm = ClockWidget({"hour_format": "12h"}).pixel_state(V(T0 + 12 * 3600), ENV, T0)
    am = ClockWidget({"hour_format": "12h"}).pixel_state(V(T0), ENV, T0)
    assert "PM" in pm and "AM" in am


def test_unknown_option_values_fall_back():
    w = ClockWidget({"style": "nonsense", "pixels": "weird"})
    assert w.face == "digital" and w.pixels == "auto" and w.style == "auto"
    assert ClockWidget({"style": "analog"}).style == "auto"       # the text clock treats analog like auto


PAGES = {"p": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "clk.clock", "at": [0, 0, 12, 12]}]}}


def make_store():
    st = Store(clock=FakeClock(T0))
    st.pages = PAGES
    st.register_source("clk", 1.0, ClockPlugin.widgets)
    st.publish("clk", Snapshot(items=(), facts=clock_facts(T0, "UTC")))
    return st


def info():
    return HeaderInfo(display_id="d1", page_name="p", page_index=0, page_count=1, now=T0, timezone="UTC")


def text(g):
    return "\n".join("".join(chr(g.get(x, y)[0]) for x in range(g.cols)) for y in range(g.rows))


def test_layout_text_unchanged_without_pixels_and_marks_with_them():
    st = make_store()
    g = render_page(st, "p", 100, 40, XTERM, 0, info())
    assert g.pixel_marks == [] and "Friday 2027" in text(g)
    g2 = render_page(st, "p", 100, 40, XTERM, 0, info(), pixels=PixelEnv(timezone="UTC"))
    assert len(g2.pixel_marks) == 1 and "Friday 2027" not in text(g2)


def test_layer_scene_redraws_once_per_second():
    st = make_store()
    g = render_page(st, "p", 100, 40, XTERM, 0, info(), pixels=PixelEnv(timezone="UTC"))
    m = g.pixel_marks[0]
    sc = LayerScene(800, 640, boxes=[(80, 32, 320, 200)])
    sc.set([(m.widget, m.view, m.env, m.token)])
    p1 = sc.render(0.0)
    assert sc.render(0.5) is p1 and sc.draws == 1
    st.publish("clk", Snapshot(items=(), facts=clock_facts(T0 + 1, "UTC")))
    g = render_page(st, "p", 100, 40, XTERM, 0, info(), pixels=PixelEnv(timezone="UTC"))
    m = g.pixel_marks[0]
    sc.set([(m.widget, m.view, m.env, m.token)])
    assert sc.render(1.0) is not p1 and sc.draws == 2


def test_analog_without_seconds_has_no_second_hand_and_changes_once_a_minute():
    w = ClockWidget({"style": "analog", "seconds": False})
    assert w.pixel_state(V(T0), ENV, T0) == w.pixel_state(V(T0 + 1), ENV, T0 + 1)
    a = w.render_pixels(V(T0), ENV, 200, 200, T0)
    b = ClockWidget({"style": "analog"}).render_pixels(V(T0), ENV, 200, 200, T0)

    def cyan(img):  # accent-tinted pixels (anti-aliased edges included): the hub, and the second hand when drawn
        return sum(n for n, (r, g, bl) in img.getcolors(1 << 16) if g - r > 40 and bl - r > 40)
    assert 0 < cyan(a) < cyan(b) / 2


def test_options_schema_accepts_the_faces_and_rejects_nonsense():
    import jsonschema

    s = ClockWidget.options_schema
    for ok in ({"style": "analog", "pixels": "off"}, {"style": "digital"}, {"style": "solid", "size": "large"},
               {"hour_format": "12h", "seconds": False, "date": True}):
        jsonschema.validate(ok, s)
    for bad in ({"style": "fancy"}, {"pixels": "on"}, {"colour": "red"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, s)
    assert ClockWidget({"pixels": False}).pixels == "off"      # YAML's unquoted off
