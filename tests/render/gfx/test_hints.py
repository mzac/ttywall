"""The key bar of a graphics radar page (docs/INTERFACES.md 16): a full-width strip at the bottom of the picture, in
a band the scope never uses."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.core import keyboard as K  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402

T = 1_800_000_000.0
HINTS = K.hints_for(K.PAGE, "operate", graphics=True, control=True)
SIZES = [(1920, 1080), (1280, 720), (1024, 768), (800, 480)]


def scene(w, h, **kw):
    kw.setdefault("keybar", True)
    sc = RadarScene(w, h, fmt=None, dither=False, **kw)
    sc.update(facts(12), T)
    return sc


@pytest.mark.parametrize("size", SIZES)
def test_the_bar_changes_only_its_strip_below_the_scope_and_panel(size):
    sc = scene(*size)
    assert sc.bar_h > 0
    before = sc.render(T + 1.0)
    sc.set_hints(HINTS, "PAUSED")
    after = sc.render(T + 1.0)
    bbox = ImageChops.difference(before, after).getbbox()
    assert bbox is not None, "a hint change is a picture change"
    assert bbox[1] >= sc.h - sc.bar_h, bbox          # nothing above the strip
    assert bbox[0] >= sc.m - 2
    sc.set_hints((), "", "")
    assert ImageChops.difference(before, sc.render(T + 1.0)).getbbox() is None


@pytest.mark.parametrize("size", SIZES)
def test_the_scope_is_clear_of_the_strip(size):
    sc = scene(*size)
    assert sc.S + sc.bar_h <= sc.h
    assert sc.layout.S == sc.S


def test_no_bar_without_a_keyboard():
    sc = scene(1920, 1080, keybar=False)
    assert sc.bar_h == 0 and sc.S == 1080
    a = sc.render(T)
    sc.set_hints(HINTS)
    assert ImageChops.difference(a, sc.render(T)).getbbox() is None


def test_the_bar_is_wide_and_lists_the_keys_of_the_owner():
    sc = scene(1920, 1080)
    sc.set_hints(HINTS)
    sc.render(T)
    strip = sc._hint_img[1]
    assert strip is not None and strip.size[0] > 900
    assert [h[1] for h in HINTS][:6] == ["select", "zoom", "pan", "centre", "sweep", "back"]


def test_least_important_hints_yield_on_a_narrow_picture():
    sc = scene(800, 480)
    sc.set_hints(HINTS)
    sc.render(T)
    assert sc._hint_img is not None and sc._hint_img[1] is not None
    wide = scene(1920, 1080)
    wide.set_hints(HINTS)
    wide.render(T)
    assert wide._hint_img[1].size[0] >= sc._hint_img[1].size[0]
    assert sc._hint_img[1].size[0] <= 800


def test_message_replaces_the_hints_and_note_stays():
    sc = scene(1920, 1080)
    sc.set_hints(HINTS, "PAUSED")
    a = sc.render(T)
    sc.set_hints(HINTS, "PAUSED", "text pages only")
    assert ImageChops.difference(a, sc.render(T)).getbbox() is not None
