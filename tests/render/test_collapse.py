"""Box option ``collapse: auto`` (#161): a box with nothing to show is one line, its rows go to the neighbour."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import golden_dump
from ttywall.core.pageoptions import check_pages
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import Box, _reflow, collapsed_label, render_page
from ttywall.render.term import LINUX_BLOCKS

GOLDEN = Path(__file__).resolve().parent.parent / "golden"
T0 = 1_800_000_000.0


class Lines:
    def __init__(self, options):
        pass

    def render(self, view, canvas, profile):
        canvas.text(0, 0, "NOTE BODY", 7)


def mk(bad: bool = False, collapse: str = "auto") -> Store:
    s = Store(clock=FakeClock(T0))
    opt = {"collapse": collapse}
    s.pages = {"p": {"boxes": [
        {"widget": "problems", "at": [0, 0, 6, 6], "options": dict(opt)},
        {"widget": "demo.lines", "at": [0, 6, 6, 6], "title": "BELOW"},
        {"widget": "demo.lines", "at": [6, 0, 6, 12], "title": "SIDE"},
    ]}}
    s.register_source("demo", 30, {"lines": Lines})
    s.publish("demo", Snapshot(items=(Item("a", "a", Severity.WARN if bad else Severity.OK, "x"),)))
    s.tick()
    return s


def info(s) -> HeaderInfo:
    return HeaderInfo(display_id="d", page_name="p", page_index=0, page_count=1, now=s.clock(), timezone="UTC",
                      connected_since=T0)


def test_option_is_checked():
    page = {"p": {"boxes": [{"widget": "problems", "options": {"collapse": "sometimes"}}]}}
    assert check_pages(page, {}) and "off, auto" in check_pages(page, {})[0]
    for ok in ("auto", "off", False):
        assert not check_pages({"p": {"boxes": [{"widget": "problems", "options": {"collapse": ok}}]}}, {})


def test_off_by_default():
    s = mk(collapse="off")
    assert collapsed_label(s, Box("problems", 0, 0, 6, 6)) is None
    assert collapsed_label(s, Box("problems", 0, 0, 6, 6, options={"collapse": "auto"})) == "all clear"


def test_reflow_gives_rows_to_the_box_below_and_above():
    a, b = Box("x", 0, 0, 1, 1), Box("y", 0, 0, 1, 1)
    out = _reflow([(a, 0, 0, 10, 8), (b, 0, 8, 10, 8)], {0})
    assert out[0][1:] == (0, 0, 10, 1) and out[1][1:] == (0, 1, 10, 15)
    out = _reflow([(a, 0, 0, 10, 8), (b, 0, 8, 10, 8)], {1})
    assert out[0][1:] == (0, 0, 10, 15) and out[1][1:] == (0, 15, 10, 1)
    out = _reflow([(a, 0, 0, 10, 8)], {0})  # no neighbour: stays a strip
    assert out[0][1:] == (0, 0, 10, 1)


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_golden_collapsed(cols, rows):
    s = mk()
    g = render_page(s, "p", cols, rows, LINUX_BLOCKS, 0, info(s))
    got = golden_dump(g)
    path = GOLDEN / f"collapse_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        path.write_text(got, encoding="utf-8")
        if not os.environ.get("UPDATE_GOLDEN"):
            pytest.fail("golden created, review and re-run")
        return
    assert got == path.read_text(encoding="utf-8")


def test_expands_when_a_problem_appears_and_neighbour_grows():
    s = mk()
    g = render_page(s, "p", 80, 24, LINUX_BLOCKS, 0, info(s))
    text = "\n".join(g.text_lines())
    assert "all clear" in text and "BELOW" in text and "NOTE BODY" in text
    assert [ln for ln in g.text_lines()[1:3] if "PROBLEMS" in ln and "all clear" in ln]
    s.publish("demo", Snapshot(items=(Item("a", "a", Severity.CRIT, "boom"),)))
    s.tick()
    g2 = render_page(s, "p", 80, 24, LINUX_BLOCKS, 0, info(s))
    assert "1 crit" in "\n".join(g2.text_lines()) and "all clear" not in "\n".join(g2.text_lines())


@pytest.mark.parametrize("cols,rows", [(160, 45), (240, 67)])
def test_reflow_partial_overlap(cols, rows):
    a, b, c = Box("problems", 0, 0, 6, 4), Box("clock", 3, 4, 6, 4), Box("clock", 9, 0, 3, 4)
    gw, gh = cols // 12, rows // 8
    ha = 4 * gh
    rects = [(a, 0, 0, 6 * gw, ha), (b, 3 * gw, ha, 6 * gw, 4 * gh), (c, 9 * gw, 0, 3 * gw, ha)]
    out = _reflow(rects, {0})
    assert out[0][1:] == (0, 0, 6 * gw, 1)
    assert out[1][1:] == (3 * gw, 1, 6 * gw, 4 * gh + ha - 1)    # grows up, B's extra columns rows 1..ha are free
    assert out[2][1:] == rects[2][1:]
    # B would run into another box in its extra columns: stays
    blocker = (Box("clock", 6 * gw, 1, 3 * gw, 2), 6 * gw, 1, 3 * gw, 2)
    out = _reflow([rects[0], rects[1], blocker], {0})
    assert out[1][1:] == rects[1][1:]
    assert out[0][4] == 1


def test_reflow_partial_overlap_above():
    # B above A reaches past A's columns on the right; A collapses, B grows down, the strip goes to the bottom
    a, b = Box("problems", 0, 0, 1, 1), Box("clock", 0, 0, 1, 1)
    out = _reflow([(a, 0, 10, 20, 8), (b, 10, 0, 20, 10)], {0})
    assert out[0][1:] == (0, 17, 20, 1) and out[1][1:] == (10, 0, 20, 17)
    # a box in B's extra columns on the freed rows blocks it; the strip stays at the top
    c = Box("clock", 0, 0, 1, 1)
    out = _reflow([(a, 0, 10, 20, 8), (b, 10, 0, 20, 10), (c, 22, 12, 8, 6)], {0})
    assert out[1][1:] == (10, 0, 20, 10) and out[0][1:] == (0, 10, 20, 1)


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_partial_neighbour_grows_on_a_rendered_page(cols, rows):
    # the example of #261: A collapses, B (below, reaching past A's columns) takes the rows, nothing overlaps
    s = mk()
    s.pages = {"p": {"boxes": [
        {"widget": "problems", "at": [0, 0, 6, 6], "options": {"collapse": "auto"}},
        {"widget": "demo.lines", "at": [3, 6, 6, 6], "title": "BELOW"},
    ]}}
    g = render_page(s, "p", cols, rows, LINUX_BLOCKS, 0, info(s))
    lines = g.text_lines()
    text = "\n".join(lines)
    strip = next(k for k, ln in enumerate(lines) if "all clear" in ln)
    below = next(k for k, ln in enumerate(lines) if "BELOW" in ln)
    assert below == strip + 1 and "NOTE BODY" in text
