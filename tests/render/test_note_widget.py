"""The core ``note`` widget (#131): static text, alignment, colour, big digits, option checks."""

from __future__ import annotations

import pytest

from ttywall.core.pageoptions import check_pages, clean_pages
from ttywall.render import notewidget as N
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.term import LINUX, LINUX_BLOCKS


def draw(options, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    N.draw_note(Canvas(g, glyphs=profile.glyphs), options)
    return g, g.text_lines()


def test_multi_line_text_and_wrap():
    _, lines = draw({"text": "On call:\n+1 555 0100\nthis line is long enough to wrap"}, 20, 6)
    assert lines[0].startswith("On call:") and lines[1].startswith("+1 555 0100")
    assert lines[2].rstrip() == "this line is long" and lines[3].startswith("enough to wrap")
    assert all(len(ln) == 20 for ln in lines)


@pytest.mark.parametrize("align,expect", [("left", 0), ("center", 7), ("right", 15)])
def test_align(align, expect):
    _, lines = draw({"text": "hello", "align": align}, 20, 3)
    assert lines[0].index("hello") == expect


def test_valign_and_colour_and_bold():
    g, lines = draw({"text": "x", "valign": "middle", "colour": "red", "bold": True}, 5, 5)
    assert lines[2][0] == "x" and g.fg[2 * 5] == W.C_RED and g.attrs[2 * 5]


def test_cut_with_ellipsis_when_too_tall():
    _, lines = draw({"text": "a\nb\nc\nd"}, 10, 2)
    assert lines[0].startswith("a") and lines[1].startswith("b") and LINUX_BLOCKS.glyphs.ellipsis in lines[1]


def test_untrusted_text_is_sanitised():
    g, lines = draw({"text": "ok\x1b[31m red\x07"}, 30, 2)
    assert "\x1b" not in "".join(lines) and "\x07" not in "".join(lines)


def test_big_digits_for_a_number_only():
    g, lines = draw({"text": "555 0100", "big": True, "colour": "green"}, 60, 12)
    assert any(c in "".join(lines) for c in "█▀▄")
    assert {g.fg[i] for i in range(60 * 12) if chr(g.cp[i]) in "█▀▄"} == {W.C_GREEN}
    _, text = draw({"text": "Wi-Fi guest", "big": True}, 60, 12)
    assert "Wi-Fi guest" in text[0]  # letters: normal text


def test_big_digits_too_small_falls_back_to_text():
    _, lines = draw({"text": "12345678901234567890", "big": True}, 12, 6, LINUX)
    assert "".join(lines).strip() and "█" not in "".join(lines)


def test_empty_text_says_so():
    _, lines = draw({"text": "  "}, 20, 2)
    assert "set text" in lines[0]


@pytest.mark.parametrize("w,h", [(1, 1), (3, 2), (12, 3), (40, 8), (238, 65)])
def test_fits_every_size(w, h):
    _, lines = draw({"text": "Line one\nLine two is longer than most", "big": True, "align": "center"}, w, h)
    assert len(lines) == h and all(len(ln) == w for ln in lines)


def page(**opts):
    return {"p1": {"boxes": [{"widget": "note", "at": [0, 0, 4, 4], "options": opts}]}}


def test_options_are_checked():
    assert check_pages(page(text="hi", align="center", colour="amber", big=True), {}) == []
    assert check_pages(page(align="left"), {})  # text is required
    assert "align" in check_pages(page(text="x", align="middle"), {})[0]
    assert "unknown option" in check_pages(page(text="x", size=3), {})[0]
    assert "text" in check_pages(page(text="x" * 2001), {})[0]
    cleaned = clean_pages(page(text="x", align="middle"), {})
    assert "align" not in cleaned["p1"]["boxes"][0]["options"]


def test_note_box_renders_on_a_page():
    from tests.render.test_layout import T0, info
    from ttywall.core.state import Store
    from tests.conftest import FakeClock
    from ttywall.render.layout import render_page

    s = Store(clock=FakeClock(T0))
    s.pages = page(text="Guest Wi-Fi: example-net")
    s.pages["p1"]["grid"] = {"cols": 2, "rows": 2}
    s.pages["p1"]["boxes"][0]["title"] = "WIFI"
    g = render_page(s, "p1", 60, 12, LINUX_BLOCKS, 0, info())
    out = "\n".join(g.text_lines())
    assert "Guest Wi-Fi: example-net" in out and "WIFI" in out


def test_indent_wider_than_the_box_does_not_hang():
    # textwrap loops forever when the indent fills the whole width: the indent is capped at half the box
    for w in range(1, 8):
        _, lines = draw({"text": " " * 20 + "x" * 30 + "\n   indented words here"}, w, 6)
        assert len(lines) == 6 and "x" in "".join(lines)
    _, lines = draw({"text": "  two\n    four"}, 20, 2)
    assert lines[0].startswith("  two") and lines[1].startswith("    four")
