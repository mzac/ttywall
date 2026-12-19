"""The go-to page list drawn in a picture (#273): the rows the keyboard hands to ``set_help``, as pixels. The box is
checked by measuring the picture (no stored image): where it is, that every row fits, that the cursor moves it."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.render.gfx.cameras import CameraScene  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402
from ttywall.render.gfx.studioclock import ClockScene  # noqa: E402

T = 1_800_000_000.0
SIZES = [(1920, 1080), (1280, 720), (800, 480)]


def rows(cursor=2, n=20, more=7):
    """What ``Keyboard.goto_picture`` hands over: a title row, one row per page of the window, a "more" row."""
    out = [("Go to page", "Enter jumps, digits type a number, Esc closes")]
    for i in range(n):
        out.append((f"{'>' if i == cursor else ' '} {i + 1}", f"page-{i + 1}" + ("  (shown)" if i == 0 else "")))
    return out + [("...", f"{more} more")]


def radar(w, h):
    sc = RadarScene(w, h, fmt=None, dither=False, keybar=True)
    sc.update(facts(12), T)
    return sc


def cameras(w, h):
    return CameraScene(w, h, fmt="rgb565")


def clock(w, h):
    return ClockScene(w, h, fmt="rgb565")


@pytest.mark.parametrize("make", [radar, cameras, clock])
@pytest.mark.parametrize("size", SIZES)
def test_the_list_is_a_box_inside_the_picture(make, size):
    sc = make(*size)
    base = sc.render(T + 1.0).convert("RGB")
    sc.set_help(rows())
    shown = sc.render(T + 1.0).convert("RGB")
    box = ImageChops.difference(base, shown).getbbox()
    assert box is not None, "the list changes the picture"
    x0, y0, x1, y1 = box
    assert 0 <= x0 and x1 <= size[0] and 0 <= y0 and y1 <= size[1]
    # centred, with a margin on every side (nothing cut off at the picture's edge)
    assert abs((x0 + x1) / 2 - size[0] / 2) < size[0] * 0.2
    assert abs((y0 + y1) / 2 - size[1] / 2) < size[1] * 0.2
    assert y0 >= 4 and size[1] - y1 >= 4


@pytest.mark.parametrize("make", [radar, cameras, clock])
def test_the_cursor_row_is_drawn_differently_and_the_last_row_is_visible(make):
    sc = make(1280, 720)
    sc.set_help(rows(cursor=2))
    a = sc.render(T + 1.0).convert("RGB")
    sc.set_help(rows(cursor=5))
    b = sc.render(T + 1.0).convert("RGB")
    d = ImageChops.difference(a, b).getbbox()
    assert d is not None, "moving the cursor changes the picture"
    # only the two cursor rows differ: a narrow band of the box, not the whole box
    sc.set_help(rows(cursor=2, more=7))
    c = sc.render(T + 1.0).convert("RGB")
    sc.set_help(rows(cursor=2, more=9))
    e = sc.render(T + 1.0).convert("RGB")
    last = ImageChops.difference(c, e).getbbox()
    assert last is not None, "the last row (more) is inside the box, not clipped away"
    assert last[1] > d[3] - 1, "the last row is below the cursor rows"
