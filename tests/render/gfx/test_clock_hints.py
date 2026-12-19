"""The key bar on the studio clock picture (#369): a strip over the bottom edge, nothing else changes."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from ttywall.core import keyboard as K  # noqa: E402
from ttywall.render.gfx.studioclock import ClockScene  # noqa: E402

T = 1_800_000_000.0
HINTS = K.clock_hints("operate", pages=3, goto_key="g")
SIZES = [(1920, 1080), (1280, 720), (800, 480)]


@pytest.mark.parametrize("size", SIZES)
def test_hints_change_only_the_bottom_strip(size):
    sc = ClockScene(*size)
    before = sc.render(T).copy()
    sc.set_hints(HINTS, "PAUSED")
    after = sc.render(T)
    bbox = ImageChops.difference(before, after).getbbox()
    assert bbox is not None
    assert bbox[1] >= size[1] - round(size[1] / 40 * 1.75) - 12, bbox
    sc.set_hints((), "", "")
    assert ImageChops.difference(before, sc.render(T)).getbbox() is None


@pytest.mark.parametrize("size", SIZES)
def test_a_message_replaces_the_keys(size):
    sc = ClockScene(*size)
    sc.set_hints(HINTS, "", "")
    a = sc.render(T).copy()
    sc.set_hints(HINTS, "", "not bound")
    assert ImageChops.difference(a, sc.render(T)).getbbox() is not None
