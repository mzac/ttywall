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
