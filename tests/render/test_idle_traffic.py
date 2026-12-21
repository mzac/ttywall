"""Idle traffic of a display (#656, docs/architecture.md M8 "idle < 100 bytes/s"): what the server sends for one minute
of a page that does not change, with and without a seconds clock, and what a pixel clock's second costs."""
from __future__ import annotations

import pytest

from ttywall.core.state import Store
from ttywall.render.diff import diff
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX

T0 = 1_700_000_000.0


def minute(seconds: bool) -> float:
    st, prev, total = Store(), None, 0
    from ttywall.config import build_config
    cfg = build_config({"pages": {"p": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
                        "displays": {"d": {"pages": ["p"]}}})
    st.pages = cfg.pages
    for i in range(61):
        g = render_page(st, "p", 240, 67, LINUX, 0, HeaderInfo("d", "p", 0, 1, T0 + i, header_seconds=seconds))
        out = diff(prev, g, LINUX)
        prev = g
        total += len(out) if i else 0
    return total / 60


def test_an_unchanged_page_without_a_seconds_clock_sends_almost_nothing():
    assert minute(False) < 5


def test_the_header_seconds_clock_repaints_the_changed_digit_only():
    assert minute(True) < 30


def test_a_pixel_clock_second_costs_one_small_picture():
    pytest.importorskip("PIL")
    from tests.render.gfx.test_clockface import ENV, V
    from ttywall.plugins.clock import ClockWidget
    from ttywall.render.gfx.truecolour import TrueColourEncoder

    w, enc = ClockWidget(), TrueColourEncoder("rgb565")
    enc.key(w.render_pixels(V(T0), ENV, 320, 160, T0))
    total = 0
    for i in range(1, 31):
        msgs = enc.delta(w.render_pixels(V(T0 + i), ENV, 320, 160, T0 + i))
        assert len(msgs) == 1
        total += len(msgs[0])
    assert total / 30 < 400                  # was 385 B/s at level 1; the digits are the floor of a seconds clock
