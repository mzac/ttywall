"""render/raster.py: pixel primitives and the flush into cells."""

from __future__ import annotations

from ttywall.render.cells import Canvas, Grid
from ttywall.render.raster import NONE, PixelCanvas, polar_px
from ttywall.render.term import ASCII_GLYPHS, LINUX_BLOCKS_GLYPHS, LINUX_GLYPHS, UNICODE_GLYPHS


def pc(w=20, h=10, glyphs=LINUX_BLOCKS_GLYPHS):
    return PixelCanvas(w, h, glyphs)


def test_pixel_grid_follows_the_profile():
    a, b = pc(), pc(glyphs=LINUX_GLYPHS)
    assert (a.pw, a.ph, a.yscale) == (20, 20, 1.0)
    assert (b.pw, b.ph, b.yscale) == (20, 10, 0.5)


def test_set_get_clip_and_priority():
    p = pc()
    p.set(-1, 0, 3)
    p.set(0, 99, 3)
    assert p.count() == 0
    p.set(2, 2, 4, pri=1)
    p.set(2, 2, 5, pri=0)  # lower priority never overwrites
    assert p.get(2, 2) == 4
    p.set(2, 2, 6, pri=1)  # equal priority does
    assert p.get(2, 2) == 6 and p.get(3, 3) == NONE and p.get(-5, 0) == NONE


def test_line_endpoints_and_connectivity_in_all_octants():
    p = pc(20, 12)
    for (x1, y1) in ((15, 3), (15, 20), (3, 20), (-0, 20), (19, 0), (17, 9), (2, 1), (1, 19)):
        p.clear()
        p.line(8, 10, x1, y1, 2)
        assert p.get(8, 10) == 2 and p.get(x1, y1) == 2
        n = max(abs(x1 - 8), abs(y1 - 10)) + 1
        assert p.count() == n  # exactly one pixel per major-axis step
    p.clear()
    p.line(4, 4, 4, 4, 1)
    assert p.count() == 1


def test_line_out_of_canvas_is_clipped_not_an_error():
    p = pc()
    p.line(-50, -50, 500, 500, 1)
    assert p.count() > 0
    p.line(0, 0, 10**4, 10**4 // 2, 1)  # long lines terminate


def test_dotted_line():
    p = pc(20, 4)
    p.line(0, 0, 19, 0, 1, every=2)
    assert p.count() == 10


def test_circle_is_symmetric_and_round_on_both_profiles():
    for g in (LINUX_BLOCKS_GLYPHS, LINUX_GLYPHS):
        p = PixelCanvas(41, 21, g)
        cx, cy = 20, p.ph // 2
        p.circle(cx, cy, 15, 1)
        rows = p.to_text()
        # symmetric about both axes

        for y in range(p.ph):
            for x in range(p.pw):
                assert p.get(x, y) == p.get(2 * cx - x, y)
                assert p.get(x, y) == p.get(x, 2 * cy - y)
        # extremes: radius 15 horizontally, 15*yscale vertically
        assert p.get(cx - 15, cy) == 1 and p.get(cx + 15, cy) == 1
        ry = int(round(15 * p.yscale))
        assert p.get(cx, cy - ry) == 1 and p.get(cx, cy + ry) == 1
        assert p.get(cx, cy) == NONE


def test_ellipse_degenerate_radii():
    p = pc()
    p.ellipse(10, 10, 0, 0, 1)
    assert p.count() == 1
    p.clear()
    p.ellipse(10, 10, 5, 0, 1)
    assert p.count() == 11


def test_flush_half_blocks():
    g = Grid(4, 2)
    c = Canvas(g, 0, 0, 4, 2, LINUX_BLOCKS_GLYPHS)
    p = PixelCanvas(4, 2, LINUX_BLOCKS_GLYPHS)
    p.set(0, 0, 2)  # top of cell (0,0)
    p.set(1, 1, 3)  # bottom of cell (1,0)
    p.set(2, 0, 4)
    p.set(2, 1, 5, pri=1)  # both: full block, the higher priority colour
    p.set(3, 3, 6)
    p.flush(c)
    assert g.row_text(0) == "▀▄█ " and g.row_text(1) == "   ▄"
    assert (g.get(0, 0)[1], g.get(1, 0)[1], g.get(2, 0)[1], g.get(3, 1)[1]) == (2, 3, 5, 6)
    assert p.cell_of(3, 3) == (3, 1)


def test_flush_uses_dots_without_half_blocks():
    for glyphs, dot in ((LINUX_GLYPHS, "·"), (ASCII_GLYPHS, ".")):
        g = Grid(3, 2)
        p = PixelCanvas(3, 2, glyphs)
        p.set(1, 1, 7)
        p.flush(Canvas(g, 0, 0, 3, 2, glyphs))
        assert g.row_text(1) == " " + dot + " " and g.row_text(0) == "   "
    assert PixelCanvas(2, 2, UNICODE_GLYPHS).half


def test_disc_cell_and_polar():
    p = pc()
    p.disc_cell(3, 2, 1)
    assert p.get(3, 4) == 1 and p.get(3, 5) == 1 and p.count() == 2
    dx, dy = polar_px(90, 10)
    assert round(dx) == 10 and round(dy) == 0
    dx, dy = polar_px(0, 10, 0.5)
    assert round(dx) == 0 and round(dy, 1) == -5.0
