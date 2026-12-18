"""Pixel clock (#157) through the viewer registry and the gfx pump, with the camera layer tests' fake session and
hand-ticked pump: a clock box starts a layer, a new second sends one small delta, an unchanged second sends nothing,
the theme's colours reach the picture, a text display and ``pixels: off`` keep the text clock."""
from __future__ import annotations

import struct

import pytest

pytest.importorskip("PIL")

from tests.transport.test_layer import Rig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.state import Snapshot  # noqa: E402
from ttywall.plugins.clock import ClockPlugin, clock_facts  # noqa: E402

T0 = 1_800_000_000.0


def cfg(mode="graphics", options=None, theme=None):
    disp = {"pages": ["text", "clk"], "mode": mode}
    if theme:
        disp["theme"] = theme
    return build_config({
        "plugins": [{"id": "cams", "type": "camera", "cameras": ["Gate = http://cam1.example.net/s.jpg"]},
                    {"id": "clk", "type": "clock"}],
        "pages": {"text": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
                  "clk": {"grid": {"cols": 12, "rows": 12}, "boxes": [
                      {"widget": "problems", "at": [0, 0, 6, 12]},
                      {"widget": "clk.clock", "at": [6, 0, 6, 6], "options": options or {}}]}},
        "displays": {"d1": disp},
    })


@pytest.fixture
def crig(clock, monkeypatch):
    def make(mode="graphics", options=None, theme=None, **kw):
        r = Rig(clock, cfg(mode, options, theme), monkeypatch, **kw)
        r.store.register_source("clk", 60.0, ClockPlugin.widgets)
        r.tick_clock = lambda t: r.store.publish("clk", Snapshot(items=(), facts=clock_facts(t)))
        r.tick_clock(T0)
        return r
    return make


def pictures(r, since=0):
    out = []
    for t, p in r.log[since:]:
        if t == "P":
            seq, flags, enc, nr = struct.unpack_from("<IBBH", p)
            out.append((flags, nr, len(p)))
    return out


async def test_clock_box_starts_a_layer_and_a_second_costs_one_small_delta(crig):
    r = crig()
    r.go("clk")
    assert r.g()["layer"] is True and len(r.g()["boxes"]) == 1
    pump = r.pumps[0]
    assert await pump.tick() is True
    (key,) = pictures(r)
    pump.ack(pump._enc.seq, 1)
    n = len(r.log)
    r.reg.render_pass()                                   # the same second again: nothing
    assert await pump.tick() is False and pictures(r, n) == []
    r.tick_clock(T0 + 1)
    r.reg.render_pass()
    assert await pump.tick() is True
    (delta,) = pictures(r, n)
    assert delta[2] < key[2] / 2                          # only the changed tiles (the seconds), not the whole box
    assert len(r.pumps) == 1                              # no new layer per second
    text = b"".join(p for t, p in r.log[n:] if t == "D").decode(errors="replace")
    assert "1800000001" not in text and ":01" not in text  # the text frame does not draw the clock


async def test_text_display_and_pixels_off_keep_the_text_clock(crig):
    for r in (crig("text"), crig(options={"pixels": "off"})):
        r.go("clk")
        assert r.pumps == [] and "G" not in r.kinds()
        text = b"".join(p for t, p in r.log if t == "D").decode(errors="replace")
        assert "2027-01-15" in text                          # the text clock's date line


async def test_mirror_keeps_the_text_clock(crig):
    r = crig()
    r.reg.want_mirror(r.v)
    r.go("clk")
    assert r.pumps                                           # pixels on the display ...
    grid = r.v.mirror_grid
    assert grid is not None
    text = "\n".join("".join(chr(grid.get(x, y)[0]) for x in range(grid.cols)) for y in range(grid.rows))
    assert "2027-01-15" in text                              # ... and the text clock in the mirror


async def test_theme_colours_reach_the_picture(crig):
    from ttywall.render.themes import BUILTIN

    r = crig(theme="amber")
    r.go("clk")
    pal = BUILTIN["amber"].palette
    want_bg = tuple(int(pal[0].lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    want_fg = tuple(int(pal[15].lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    pump = r.pumps[0]
    x, y, w, h = r.g()["boxes"][0]
    pump.with_scene(lambda sc: None)  # the feeds of the loop are applied by the worker or by the next with_scene
    img = pump.scene.render(r.clock())
    box = img.crop((x, y, x + w, y + h))
    colours = {c for _n, c in box.getcolors(1 << 20)}
    assert want_bg in colours and want_fg in colours          # the amber theme's background and bright text
    assert (255, 255, 255) not in colours or want_fg == (255, 255, 255)
