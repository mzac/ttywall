from __future__ import annotations

import pytest

from ttywall.render.cells import ATTR_BOLD, Canvas, Grid
from ttywall.render.term import ASCII_GLYPHS, LINUX, UNICODE_GLYPHS, XTERM, XTERM_ASCII, profile_for_term


def test_grid_basics():
    g = Grid(5, 3)
    assert g.get(0, 0) == (32, 7, 0, 0)
    g.set(1, 1, "x", 2, 3, True)
    assert g.get(1, 1) == (ord("x"), 2, 3, ATTR_BOLD)
    g.set(99, 99, "x")  # ignored
    with pytest.raises(IndexError):
        g.get(5, 0)


def test_grid_fill_clips_and_copy_eq():
    g = Grid(4, 4)
    g.fill(-2, -2, 4, 4, "#", 1, 2)
    assert g.get(1, 1)[0] == ord("#") and g.get(2, 2)[0] == 32
    g.fill(3, 3, 10, 10, "@")
    assert g.get(3, 3)[0] == ord("@")
    c = g.copy()
    assert c == g
    c.set(0, 0, "z")
    assert c != g and g.get(0, 0)[0] == ord("#")
    assert Grid(2, 2) != Grid(2, 3)
    assert g.text_lines()[0] == "##  "


def test_canvas_text_truncates():
    g = Grid(10, 3)
    c = Canvas(g, 2, 1, 5, 1)
    assert c.text(0, 0, "abcdefgh") == 5
    assert g.row_text(1) == "  abcde   "
    assert c.text(3, 0, "XYZ") == 2
    assert c.text(-1, 0, "QRS") == 2  # Q clipped
    assert c.text(0, 1, "no") == 0  # outside
    assert g.row_text(0) == " " * 10
    assert c.text(0, 0, "ab\ncd", max_w=3) == 3
    assert g.row_text(1)[2:7] == "ab XY"


def test_canvas_clipped_to_grid_and_sub():
    g = Grid(10, 5)
    c = Canvas(g, 8, 3, 10, 10)
    assert (c.w, c.h) == (2, 2)
    s = Canvas(g).sub(2, 1, 100, 100)
    assert (s.x, s.y, s.w, s.h) == (2, 1, 8, 4)
    assert Canvas(g, -3, -3, 5, 5).w == 2


def test_box_styles_and_titles():
    g = Grid(20, 5)
    c = Canvas(g, glyphs=UNICODE_GLYPHS)
    inner = c.box("double", "NODES", "1 warn")
    assert (inner.w, inner.h, inner.x, inner.y) == (18, 3, 1, 1)
    lines = g.text_lines()
    assert lines[0] == "╔═ NODES ═ 1 warn ═╗"
    assert lines[4] == "╚" + "═" * 18 + "╝"
    assert lines[2][0] == "║" and lines[2][-1] == "║"
    g2 = Grid(8, 3)
    Canvas(g2, glyphs=ASCII_GLYPHS).box("dotted")
    assert g2.text_lines()[0] == "+......+"
    g3 = Grid(8, 3)
    Canvas(g3, glyphs=LINUX.glyphs).box("dotted")
    assert g3.text_lines()[1][0] == "¦"


def test_box_title_collision_and_tiny():
    g = Grid(12, 3)
    Canvas(g).box("single", "a very long title", "right")
    row = g.row_text(0)
    assert len(row) == 12 and "right" in row and row[0] == "┌" and row[-1] == "┐"
    g = Grid(10, 3)
    Canvas(g).box("single", "left", "r" * 40)
    assert g.row_text(0)[0] == "┌"
    g = Grid(3, 1)
    c = Canvas(g)
    assert c.box() is c  # too small: no border
    with pytest.raises(ValueError):
        Canvas(Grid(5, 5)).box("wavy")


def test_box_colours_and_hline():
    g = Grid(6, 3)
    c = Canvas(g)
    c.box("single", fg=1, bg=2, bold=True)
    assert g.get(0, 0) == (ord("┌"), 1, 2, ATTR_BOLD)
    c.hline(1, 1, 3, "double", fg=5)
    assert g.get(1, 1)[0] == ord("═") and g.get(1, 1)[1] == 5
    c.vline(2, 0, 3)
    assert g.get(2, 2)[0] == ord("│")


def test_text_ellipsis():
    g = Grid(10, 1)
    Canvas(g).text_ellipsis(0, 0, "abcdefghijkl", 6)
    assert g.row_text(0)[:7] == "abcde… "
    g = Grid(10, 1)
    Canvas(g, glyphs=ASCII_GLYPHS).text_ellipsis(0, 0, "abcdefghijkl", 6)
    assert g.row_text(0)[:6] == "abcde~"


def test_profiles():
    assert profile_for_term("linux") is LINUX
    assert profile_for_term("xterm-256color") is XTERM
    assert profile_for_term("xterm") is XTERM
    assert profile_for_term("screen-256color") is XTERM
    assert profile_for_term("xterm-ascii") is XTERM_ASCII
    assert profile_for_term("dumb") is XTERM_ASCII
    assert profile_for_term(None) is XTERM_ASCII
    assert LINUX.palette is not None and len(LINUX.palette) == 16
    assert XTERM.palette is None and LINUX.colors == 16
    assert len(UNICODE_GLYPHS.shades) == 5 and len(UNICODE_GLYPHS.spark) == 8


def test_kmscon_profile():
    from ttywall.render.term import KMSCON
    from ttywall.render.diff import attach_sequence

    assert profile_for_term("kmscon") is KMSCON
    assert profile_for_term("xterm-256color") is XTERM  # kmscon's own TERM: the client must ask for kmscon
    assert KMSCON.glyphs is UNICODE_GLYPHS and KMSCON.palette is None
    assert b"]4;" not in attach_sequence(KMSCON) and b"]P" not in attach_sequence(KMSCON)
