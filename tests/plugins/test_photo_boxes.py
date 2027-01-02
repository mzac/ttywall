"""The photo boxes of ordinary pages (``<source>.photo``, ``<source>.strip``, #905): text is neutral, pixels come from
the photo hub."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PIL")

from tests.photofakes import FakePhotos, source  # noqa: E402
from ttywall.core.photos import PhotoHub  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.immich import ImmichPlugin  # noqa: E402
from ttywall.render.cells import Canvas, Grid  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402

W, H = 960, 360


def make(clock, name, options=None, numbers=range(8), tz="UTC"):
    store = Store(clock=clock)
    store.register_source("album1", 300.0)
    store.publish("album1", Snapshot())
    plugin = FakePhotos(numbers)
    hub = PhotoHub(lambda sid: source(plugin), autorun=False, clock=clock)
    env = PixelEnv(source="album1", photos=hub, timezone=tz)
    widget = ImmichPlugin.widgets[name](options or {})
    widget.bind(env)
    return widget, store.view("album1"), env, hub, plugin


def text(widget, view, w=50, h=5):
    grid = Grid(w, h)
    widget.render(view, Canvas(grid), XTERM)
    return "".join(chr(c) for c in grid.cp).strip()


async def step(widget, view, env, hub, clock):
    widget.pixel_state(view, env, clock())
    await hub.tick(hub.key(*widget._args(env)))
    return widget.pixel_state(view, env, clock())


@pytest.mark.asyncio
@pytest.mark.parametrize("name,count", [("photo", 1), ("strip", 3)])
async def test_the_box_draws_and_changes(clock, name, count):
    w, view, env, hub, plugin = make(clock, name, {"duration": 10})
    assert text(w, view) == "[photos] 8" and plugin.fetched == []      # text never fetches
    first = await step(w, view, env, hub, clock)
    assert len(plugin.fetched) >= count
    a = w.render_pixels(view, env, W, H, clock())
    assert a.size == (W, H) and a.tobytes() == w.render_pixels(view, env, W, H, clock()).tobytes()
    assert w.render_pixels(view, env, 200, 600, clock()).size == (200, 600)      # a tall box stacks them
    clock.advance(11)
    assert await step(w, view, env, hub, clock) != first
    assert text(w, view).startswith("[photos] ") and "id-" not in text(w, view)


@pytest.mark.asyncio
async def test_the_date_only_in_the_picture_and_when_the_box_allows_it(clock):
    drawn = []
    for options in ({}, {"caption": "date"}):
        w, view, env, hub, _plugin = make(clock, "photo", {**options, "order": "oldest"})
        await step(w, view, env, hub, clock)
        assert text(w, view) == "[photos] 1 of 8"             # text also feeds the mirror and /view
        drawn.append(w.render_pixels(view, env, W, H, clock()).tobytes())
    assert drawn[0] != drawn[1]


@pytest.mark.asyncio
async def test_only_the_surround_is_dithered_for_a_16_bit_framebuffer(clock):
    w, view, env, hub, _plugin = make(clock, "photo")
    await step(w, view, env, hub, clock)
    plain = w.render_pixels(view, env, W, H, clock())
    smooth = w.render_pixels(view, replace(env, fmt="rgb565"), W, H, clock())
    middle = (W // 2 - 50, 20, W // 2 + 50, H - 20)           # a 4:3 photo in a wide box is whole
    assert plain.crop(middle).tobytes() == smooth.crop(middle).tobytes()
    assert plain.crop((0, 0, 100, H)).tobytes() != smooth.crop((0, 0, 100, H)).tobytes()


def test_empty_and_without_a_hub(clock):
    w, view, env, _hub, plugin = make(clock, "strip", numbers=())
    assert text(w, view) == "[photos] none"
    assert w.render_pixels(view, env, 300, 100, clock()).size == (300, 100) and plugin.fetched == []
    assert w.pixel_state(view, PixelEnv(source="album1"), clock()) is None      # no hub: text


def test_the_strip_count_stays_in_range(clock):
    assert [make(clock, "strip", {"count": n})[0].count for n in (1, 4, 99)] == [2, 4, 6]


@pytest.mark.asyncio
async def test_boxes_of_a_page_are_pixel_boxes_and_text_elsewhere(clock):
    from tests.render.test_layout import info
    from ttywall.config import build_config
    from ttywall.render.layout import render_page
    from ttywall.render.term import LINUX_BLOCKS

    _w, _view, _env, hub, plugin = make(clock, "photo")
    store = Store(clock=clock)
    store.photos = hub
    store.register_source("album1", 300.0, ImmichPlugin.widgets)
    store.publish("album1", Snapshot())
    boxes = [{"widget": "album1.photo", "at": [0, 0, 6, 12]},
             {"widget": "album1.strip", "at": [6, 0, 6, 12], "options": {"count": 4, "caption": "date"}}]
    store.pages = build_config({"plugins": [{"id": "album1", "type": "immich", "url": "http://192.0.2.10"}],
                                "pages": {"p": {"boxes": boxes}}}).pages
    out = "\n".join(render_page(store, "p", 120, 34, LINUX_BLOCKS, 0, info(page_name="p")).text_lines())
    assert "[photos] 8" in out and plugin.fetched == []
    env = PixelEnv(photos=hub)
    grid = render_page(store, "p", 120, 34, LINUX_BLOCKS, 0, info(page_name="p"), pixels=env)
    assert len(grid.pixel_marks) == 2 and len(hub._shows) == 2
