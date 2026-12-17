"""Key hints on a graphics page (docs/INTERFACES.md 16): drawn at the bottom right outside the scope circle."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.core import keyboard as K  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402

T = 1_800_000_000.0
HINTS = K.hints_for(K.PAGE, "operate", graphics=True)


def scene(w, h):
    sc = RadarScene(w, h, fmt=None, dither=False)
    sc.update(facts(12), T)
    return sc


def scope_box(sc):
    return (sc.ox, 0, sc.ox + sc.S, sc.S)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1024, 768), (800, 480)])
def test_hints_change_the_picture_and_never_touch_the_scope_circle(size):
    sc = scene(*size)
    before = sc.render(T + 1.0)
    sc.set_hints(HINTS, "PAUSED")
    after = sc.render(T + 1.0)
    diff = ImageChops.difference(before, after)
    bbox = diff.getbbox()
    assert bbox is not None, "a hint change is a picture change"
    # nothing inside the scope circle (and its compass margin) differs
    cx, cy, rad = sc.ox + sc.cx, sc.cy, sc.S // 2 - sc.m
    px = diff.load()
    for y in range(bbox[1], bbox[3]):
        for x in range(bbox[0], bbox[2]):
            if px[x, y]:
                assert (x - cx) ** 2 + (y - cy) ** 2 > rad * rad, (x, y)
    sc.set_hints((), "", "")
    assert ImageChops.difference(before, sc.render(T + 1.0)).getbbox() is None


def test_hints_sit_at_the_bottom_right():
    sc = scene(1920, 1080)
    sc.set_hints(HINTS)
    bbox = ImageChops.difference(scene(1920, 1080).render(T), _r(sc)).getbbox()
    assert bbox[0] > sc.w // 2 and bbox[3] >= sc.h - sc.m - 16


def _r(sc):
    return sc.render(T)


def test_least_important_hints_yield_on_a_narrow_picture():
    sc = scene(800, 480)
    sc.set_hints(HINTS)
    sc.render(T)
    assert sc._hint_img is not None and sc._hint_img[1] is not None
    wide = scene(1920, 1080)
    wide.set_hints(HINTS)
    wide.render(T)
    assert wide._hint_img[1].size[0] >= sc._hint_img[1].size[0]


def test_message_replaces_the_hints_and_note_stays():
    sc = scene(1920, 1080)
    sc.set_hints(HINTS, "PAUSED")
    a = sc.render(T)
    sc.set_hints(HINTS, "PAUSED", "text pages only")
    assert ImageChops.difference(a, sc.render(T)).getbbox() is not None
