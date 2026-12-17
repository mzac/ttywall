"""Widgets announce their rows to the keyboard layer (17.8): ``canvas.row(y, item_key)``, scroll offset in the shared
``problems`` widget, marks on the grid, and nothing changes for a page nobody is touching."""

from __future__ import annotations

from tests.conftest import FakeClock
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render.cells import Canvas, Grid
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX


def store(n=30):
    s = Store(clock=FakeClock(1_800_000_000.0))
    s.pages = {"p": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}
    s.register_source("nas", 30)
    s.publish("nas", Snapshot(items=tuple(Item(f"vol{i:02d}", f"volume {i:02d} down", Severity.CRIT) for i in range(n))))
    s.tick()
    return s


def info(s):
    return HeaderInfo(display_id="d", page_name="p", page_index=0, page_count=1, now=s.clock(), timezone="UTC")


def test_marks_list_the_rows_drawn_and_every_item_key():
    s = store()
    g = render_page(s, "p", 80, 24, LINUX, 0, info(s))
    (m,) = g.marks
    assert m.widget == "problems" and m.title == "PROBLEMS"
    assert len(m.keys) == 30 and m.first == 0
    assert 0 < len(m.rows) < 30  # only what fits is drawn
    ys = [y for y, *_ in m.rows]
    assert ys == sorted(ys) and len(set(ys)) == len(ys)
    for y, x, w, key in m.rows:
        assert key in m.keys and g.row_text(y)  # the row of that key is on screen


def test_scroll_offset_draws_from_that_row():
    s = store()
    base = render_page(s, "p", 80, 24, LINUX, 0, info(s))
    n = len(base.marks[0].rows)
    g = render_page(s, "p", 80, 24, LINUX, 0, info(s), scroll={0: 5})
    m = g.marks[0]
    assert m.first == 5 and m.rows[0][3] == m.keys[5]
    assert g.text_lines() != base.text_lines()
    assert len(m.rows) == n or len(m.rows) == len(base.marks[0].rows)
    far = render_page(s, "p", 80, 24, LINUX, 0, info(s), scroll={0: 10 ** 6})
    assert far.marks[0].rows  # clamped: never an empty box for a list that has rows


def test_no_scroll_no_difference_for_a_display_without_a_keyboard():
    s = store(5)
    a = render_page(s, "p", 80, 24, LINUX, 0, info(s))
    b = render_page(s, "p", 80, 24, LINUX, 0, info(s), scroll={})
    assert a == b


def test_canvas_row_is_a_noop_without_a_listener_and_bounded():
    c = Canvas(Grid(10, 3))
    c.row(0, "x")  # nothing listening: nothing happens
    c.row(99, "y")
    from ttywall.render.cells import BoxMark

    m = BoxMark(0, "w", "T", "", 0, 0, 10, 3)
    c.marker = m
    c.row(1, "k" * 500)
    c.row(7, "out")  # outside the canvas
    assert [r[3] for r in m.rows] == ["k" * 200] and m.keys == ["k" * 200]
