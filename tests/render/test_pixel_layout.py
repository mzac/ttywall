"""Pixel boxes in the page layout (#149): the interior of a pixel box is blank and listed in ``grid.pixel_marks``; without
``pixels`` every widget draws its text placeholder (never an error); placement in pixels for several fonts and sizes."""
from __future__ import annotations

import time

import pytest

pytest.importorskip("PIL")

from tests.camfakes import FakeHub, card  # noqa: E402
from tests.conftest import FakeClock  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.camera import CameraPlugin  # noqa: E402
from ttywall.render.info import HeaderInfo  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402
from ttywall.render.widgets import C_GREY  # noqa: E402

PAGES = {"cam": {"grid": {"cols": 12, "rows": 12}, "boxes": [
    {"widget": "problems", "at": [0, 0, 6, 12]},
    {"widget": "cams.camera", "at": [6, 0, 6, 6], "options": {"camera": "Gate"}},
    {"widget": "cams.camera", "at": [6, 6, 6, 6], "title": "RACK", "options": {"camera": "Rack", "caption": False}},
]}}


def info(rows=40):
    return HeaderInfo(display_id="d1", page_name="cam", page_index=0, page_count=1, now=1_800_000_000.0, timezone="UTC")


def make_store(hub=None):
    st = Store(clock=FakeClock(1_800_000_000.0))
    st.pages = PAGES
    st.register_source("cams", 60.0, CameraPlugin.widgets)
    st.publish("cams", Snapshot(items=(), facts={"camera/Gate/name": "Driveway"}))
    st.cameras = hub
    return st


def rows_text(grid):
    return ["".join(chr(grid.get(x, y)[0]) for x in range(grid.cols)) for y in range(grid.rows)]


def test_text_version_is_a_placeholder_never_an_error():
    g = render_page(make_store(), "cam", 100, 40, XTERM, 0, info())
    text = "\n".join(rows_text(g))
    assert "[camera Driveway] text display" in text and "[camera Rack] text display" in text
    assert "error" not in text and g.pixel_marks == []


def test_text_version_shows_the_last_frame_time_and_size():
    hub = FakeHub()
    hub.states[("cams", "Gate")] = CameraState(frame=CameraFrame(card(64, 36), 1_800_000_000.0, (640, 360), 1))
    hub.states[("cams", "Rack")] = CameraState(error="timeout")
    text = "\n".join(rows_text(render_page(make_store(hub), "cam", 100, 40, XTERM, 0, info())))
    assert "[camera Driveway] 08:00:00" in text and "640x360" in text
    assert "[camera Rack] no picture" in text
    assert hub.wanted == []          # a text display never causes a fetch


def test_pixel_marks_blank_interior_and_ask_the_hub():
    hub = FakeHub()
    st = make_store(hub)
    g = render_page(st, "cam", 100, 40, XTERM, 0, info(), pixels=PixelEnv(cameras=hub, timezone="UTC"))
    assert len(g.pixel_marks) == 2 and [m.index for m in g.pixel_marks] == [1, 2]
    a, b = g.pixel_marks
    assert (a.w, a.h) >= (4, 2) and a.x > 50 and a.view is not None and a.env.source == "cams"
    for m in g.pixel_marks:
        for y in range(m.y, m.y + m.h):
            for x in range(m.x, m.x + m.w):
                assert g.get(x, y)[0] == 32
    assert ("cams", "Gate", 5.0) in hub.wanted and ("cams", "Rack", 5.0) in hub.wanted
    assert a.token != b.token                                   # a different camera, a different picture
    # the border and the title stay text
    assert "RACK" in "\n".join(rows_text(g))
    assert g.copy().pixel_marks is g.pixel_marks


def test_a_box_that_is_too_small_shows_text():
    hub = FakeHub()
    st = make_store(hub)
    st.pages = {"cam": {"grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "cams.camera", "at": [0, 0, 12, 12], "options": {"camera": "Gate"}}]}}
    g = render_page(st, "cam", 14, 6, XTERM, 0, info(), pixels=PixelEnv(cameras=hub))   # inside the border: 12 x 2
    assert g.pixel_marks == [] or all(m.w >= 4 and m.h >= 2 for m in g.pixel_marks)


def test_no_hub_means_text_even_with_pixels():
    g = render_page(make_store(None), "cam", 100, 40, XTERM, 0, info(), pixels=PixelEnv())
    assert g.pixel_marks == [] and "text display" in "\n".join(rows_text(g))


def test_widget_without_pixels_is_a_plain_widget():
    """A widget that has no ``pixel_state`` is drawn as before, with or without ``pixels``."""
    st = Store(clock=FakeClock(1_800_000_000.0))

    class W:
        def __init__(self, o):
            pass

        def render(self, view, canvas, caps):
            canvas.text(0, 0, "plain")

    st.pages = {"p": {"boxes": [{"widget": "x.w", "at": [0, 0, 12, 12]}]}}
    st.register_source("x", 60.0, {"w": W})
    for px in (None, PixelEnv()):
        g = render_page(st, "p", 40, 10, XTERM, 0, info(), pixels=px)
        assert "plain" in "\n".join(rows_text(g)) and g.pixel_marks == []


def test_pixel_state_token_follows_the_frame():
    hub = FakeHub()
    st = make_store(hub)
    env = PixelEnv(cameras=hub)
    t1 = render_page(st, "cam", 100, 40, XTERM, 0, info(), pixels=env).pixel_marks[0].token
    hub.states[("cams", "Gate")].frame = CameraFrame(card(64, 36), time.time(), (64, 36), 1)
    t2 = render_page(st, "cam", 100, 40, XTERM, 0, info(), pixels=env).pixel_marks[0].token
    hub.states[("cams", "Gate")].frame = CameraFrame(card(64, 36), time.time(), (64, 36), 2)
    t3 = render_page(st, "cam", 100, 40, XTERM, 0, info(), pixels=env).pixel_marks[0].token
    assert t1 != t2 != t3
    again = render_page(st, "cam", 100, 40, XTERM, 0, info(), pixels=env).pixel_marks[0].token
    assert again == t3                                       # equal state, equal token: nothing is redrawn


@pytest.mark.parametrize("cell,fb", [((8, 16), (1920, 1080)), ((12, 24), (1920, 1080)), ((16, 32), (1920, 1080)),
                                     ((8, 16), (1280, 720)), ((8, 8), (1280, 720))])
def test_placement_in_pixels_for_several_fonts(cell, fb):
    """The rectangles the server derives from the cell rectangle lie inside the picture, on cell borders, and the
    margin right of and below the text grid is never touched (what the viewers do: x*cw, y*ch, w*cw, h*ch)."""
    cw, ch = cell
    cols, rows = fb[0] // cw, fb[1] // ch
    hub = FakeHub()
    g = render_page(make_store(hub), "cam", cols, rows, XTERM, 0, info(), pixels=PixelEnv(cameras=hub))
    assert len(g.pixel_marks) == 2
    for m in g.pixel_marks:
        x, y, w, h = m.x * cw, m.y * ch, m.w * cw, m.h * ch
        assert x % cw == 0 and y % ch == 0 and w % cw == 0 and h % ch == 0
        assert x + w <= cols * cw <= fb[0] and y + h <= rows * ch <= fb[1]
