"""The temperature ramp and the shared-scale high/low bars of the text weather widgets (#144)."""

from __future__ import annotations

import pytest

from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.tempramp import draw_range_bars, temp_colour
from ttywall.render.term import LINUX, XTERM_ASCII

PROBLEM = {W.C_DARKRED, W.C_BROWN, W.C_RED, W.C_AMBER}   # crit and warn slots


def test_ramp_never_uses_a_warning_colour_and_follows_the_unit():
    for unit in ("C", "°F"):
        assert not PROBLEM & {temp_colour(float(v), unit) for v in range(-60, 130)}
    assert temp_colour(30.0, "C") == temp_colour(86.0, "°F") != temp_colour(-5.0, "C")
    assert temp_colour(14.0, "C") == W.C_WHITE
    assert temp_colour(None, "C", 7) == 7 and temp_colour(40.0, "", 7) == 7 and temp_colour(40.0, "K", 7) == 7


def _bars(h, ranges, glyphs=LINUX.glyphs, col=10):
    g = Grid(col * len(ranges), h)
    scale = draw_range_bars(Canvas(g, glyphs=glyphs), col, ranges, "C")
    return scale, g.text_lines()


def test_upright_bars_share_one_scale():
    scale, lines = _bars(9, [(0.0, 10.0), (10.0, 20.0), None])
    assert scale == (0.0, 20.0)
    rows = [[i for i, ln in enumerate(lines) if ln[x] == "█"] for x in (0, 10, 20)]
    assert min(rows[1]) == 1 and max(rows[0]) == 8 and min(rows[0]) > min(rows[1]) and not rows[2]


@pytest.mark.parametrize("h", [1, 2, 4])
def test_low_boxes_get_one_row_low_left_high_right(h):
    scale, lines = _bars(h, [(0.0, 10.0), (10.0, 20.0)], XTERM_ASCII.glyphs)
    row = lines[min(1, h - 1)]
    assert scale == (0.0, 20.0) and row.index("#") == 0 and row.rindex("#") == 18 and "." in row[:10]


def test_nothing_to_draw():
    assert _bars(5, [None, None])[0] is None
    assert _bars(5, [(3.0, 3.0)])[0] == (3.0, 3.0)
