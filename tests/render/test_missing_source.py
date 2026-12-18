"""Issue #140: a box whose source does not exist says so (red), the source id is sanitised."""

from __future__ import annotations

import pytest

from ttywall.core.state import Store
from ttywall.render import widgets as W
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX
from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden, info


def mk(widget: str) -> Store:
    s = Store(clock=FakeClock(T0))
    s.pages = {"gone": {"title": "Gone", "grid": {"cols": 1, "rows": 1}, "boxes": [{"widget": widget, "at": [0, 0, 1, 1]}]}}
    s.tick()
    return s


@pytest.mark.parametrize("cols,rows", [(40, 8), (160, 45)])
def test_missing_source_box_golden(cols, rows):
    s = mk("nosuch.thing")
    g = render_page(s, "gone", cols, rows, LINUX, 0, info(page_name="gone", page_count=1, now=s.clock()))
    text = "\n".join(g.text_lines())
    assert "SOURCE DELETED" in text or cols == 40
    assert "does not exist" in text or cols == 40
    check_golden(f"missing_source_{cols}x{rows}", g)


def test_missing_source_text_is_red_and_sanitised():
    s = mk("evil\x1b[31m\x07.thing")
    g = render_page(s, "gone", 160, 45, LINUX, 0, info(page_name="gone", page_count=1, now=s.clock()))
    text = "\n".join(g.text_lines())
    assert "\x1b" not in text and "\x07" not in text
    assert "does not exist" in text
    row = next(y for y, ln in enumerate(g.text_lines()) if "does not exist" in ln)
    x = g.text_lines()[row].index("does")
    assert g.fg[row * g.cols + x] == W.C_RED
