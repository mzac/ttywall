"""A display's own view of a slideshow (keys on a photo page, #905): step, pause, end; the shared show goes on
untouched and nothing of a view is remembered."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.photofakes import FakePhotos, source  # noqa: E402
from ttywall.core.photos import MAX_BOX_SHOWS, MAX_SHOWS, PhotoHub  # noqa: E402

ARGS = ("album1", "oldest", 30.0)
KEY = ("album1", "oldest", 30.0)
VIEW = (*KEY, "view", "d1")


class Saved:
    def __init__(self):
        self.writes = []

    def photo_shown(self, *a):
        return ""

    def set_photo_shown(self, *a):
        self.writes.append(a)


def make(clock, numbers=range(6)):
    plugin = FakePhotos(numbers)
    saved = Saved()
    return PhotoHub(lambda sid: source(plugin), autorun=False, clock=clock, state=saved), plugin, saved


def number(state):
    return int(state.frame.photo.id.split("-")[1])


async def shown(hub, clock, key=KEY, args=ARGS):
    hub.want(*args)
    await hub.tick(key)
    return hub.want(*args)


async def view(hub, key=VIEW):
    await hub.tick(key)
    return hub.view_state("d1", *ARGS)


@pytest.mark.asyncio
async def test_step_back_and_forth_leaves_the_shared_show_alone(clock):
    hub, _plugin, saved = make(clock)
    shared = await shown(hub, clock)
    clock.advance(31)
    await shown(hub, clock)
    assert number(shared) == 1
    writes = len(saved.writes)
    assert hub.browse("d1", *ARGS) == ""
    state = await view(hub)
    assert number(state) == 1 and state is not shared
    assert hub.step("d1", -1) and number(state) == 0
    assert not hub.step("d1", -1)                           # nothing before the first
    assert hub.step("d1", 1) and number(state) == 1         # what was stepped over comes again
    assert hub.step("d1", 1) and number(state) == 2         # then the next of the slideshow
    await hub.tick(VIEW)
    assert hub.step("d1", 1) and number(state) == 3
    assert number(shared) == 1 and len(saved.writes) == writes
    assert hub.peek(*ARGS) is shared
    hub.end_view("d1")
    assert hub.view_state("d1", *ARGS) is None and not hub.step("d1", 1)
    assert hub.want(*ARGS) is shared


@pytest.mark.asyncio
async def test_a_step_before_the_next_picture_is_there(clock):
    hub, *_ = make(clock)
    await shown(hub, clock)
    hub.browse("d1", *ARGS)
    hub._untake(hub._shows[VIEW])
    state = hub.view_state("d1", *ARGS)
    assert hub.step("d1", 1) and number(state) == 0
    await hub.tick(VIEW)
    await hub.tick(VIEW)
    assert number(state) == 1


@pytest.mark.asyncio
async def test_a_paused_view_holds_and_goes_on_after(clock):
    hub, *_ = make(clock)
    await shown(hub, clock)
    hub.browse("d1", *ARGS)
    state = await view(hub)
    for _ in range(4):
        clock.advance(40)
        hub.view_state("d1", *ARGS, paused=True)
        await hub.tick(VIEW)
    assert number(state) == 0
    hub.view_state("d1", *ARGS)
    await hub.tick(VIEW)
    assert number(state) == 0                               # it gets its full time again
    clock.advance(31)
    hub.view_state("d1", *ARGS)
    await hub.tick(VIEW)
    assert number(state) == 1


@pytest.mark.asyncio
async def test_a_removed_photo_leaves_the_view_and_its_history(clock):
    hub, plugin, _saved = make(clock)
    await shown(hub, clock)
    hub.browse("d1", *ARGS)
    state = await view(hub)
    hub.step("d1", 1)
    await hub.tick(VIEW)
    plugin.listing = plugin.listing[1:]                     # the first one is gone
    await hub.tick(VIEW)
    assert number(state) == 1 and not hub.step("d1", -1)


@pytest.mark.asyncio
async def test_a_view_is_forgotten_with_its_pictures(clock):
    hub, *_ = make(clock)
    await shown(hub, clock)
    assert hub.browse("d1", *ARGS) == ""
    clock.advance(31)
    hub.reap()
    assert hub._shows == {} and hub.held_bytes() == 0 and VIEW not in hub._memory


@pytest.mark.asyncio
async def test_no_view_without_a_picture_or_above_the_limit(clock):
    hub, *_ = make(clock)
    assert hub.browse("d1", *ARGS) == "none"
    await shown(hub, clock)
    for n in range(MAX_SHOWS - 1):
        hub.want("album1", "oldest", 40.0 + n)
    assert hub.browse("d1", *ARGS) == "full"


@pytest.mark.asyncio
async def test_boxes_run_beside_the_page_and_change_one_photo_at_a_time(clock):
    hub, plugin, _saved = make(clock)
    page = await shown(hub, clock)
    row = (*ARGS, 1.0, "row3")
    strip = hub.want(*row)
    await hub.tick(hub.key(*row))
    assert [t.photo.id for t in strip.frame.tiles] == [p.id for p in plugin.listing[:3]]
    assert max(max(i.size) for i in strip.frame.images) <= 960
    first = strip.frame
    clock.advance(31)
    hub.want(*row)
    await hub.tick(hub.key(*row))
    kept = [a.image is b.image for a, b in zip(sorted(first.tiles, key=lambda t: t.slot),
                                               sorted(strip.frame.tiles, key=lambda t: t.slot))]
    assert kept == [False, True, True]
    assert number(page) == 0 and hub.peek(*ARGS) is page


@pytest.mark.asyncio
async def test_one_photo_box_and_limits_of_its_own(clock):
    hub, plugin, _saved = make(clock)
    for n in range(MAX_BOX_SHOWS):
        assert hub.want("album1", "oldest", 30.0 + n, 1.0, "row1").error == ""
    assert hub.want("album1", "oldest", 99.0, 1.0, "row1").error == "too many slideshows"
    assert hub.want(*ARGS).error == ""                      # a page still gets its show
    key = hub.key("album1", "oldest", 30.0, 1.0, "row1")
    state = hub.want("album1", "oldest", 30.0, 1.0, "row1")
    await hub.tick(key)
    assert number(state) == 0
    clock.advance(31)
    hub.want("album1", "oldest", 30.0, 1.0, "row1")
    await hub.tick(key)
    await hub.tick(key)
    assert number(state) == 1 and len(state.frame.tiles) == 1
    plugin.listing = []
    await hub.tick(key)
    assert state.frame is None and state.count == 0


@pytest.mark.asyncio
async def test_back_cancels_a_step_that_still_waits_for_its_picture(clock):
    hub, *_ = make(clock)
    await shown(hub, clock)
    clock.advance(31)
    await shown(hub, clock)
    hub.browse("d1", *ARGS)
    hub._untake(hub._shows[VIEW])
    state = hub.view_state("d1", *ARGS)
    hub.step("d1", 1)
    assert hub.step("d1", -1) and number(state) == 0
    await hub.tick(VIEW)
    await hub.tick(VIEW)
    assert number(state) == 0                               # it does not jump forward by itself


@pytest.mark.asyncio
async def test_the_show_left_behind_is_kept_as_long_as_the_view(clock):
    hub, plugin, _saved = make(clock)
    shared = await shown(hub, clock)
    hub.browse("d1", *ARGS)
    for _ in range(4):
        clock.advance(20)
        hub.view_state("d1", *ARGS, paused=True)
        hub.reap()
    assert shared.frame is not None                         # Esc has a picture at once
    plugin.listing = plugin.listing[1:]
    await hub.tick(VIEW)
    assert shared.frame is None                             # but never a photo removed meanwhile
    clock.advance(31)
    hub.reap()
    hub.reap()
    assert hub._shows == {} and hub.held_bytes() == 0


@pytest.mark.asyncio
async def test_a_page_never_gets_the_reduced_picture_of_a_box(clock):
    hub, plugin, _saved = make(clock)
    from tests.photofakes import picture
    plugin.data[plugin.listing[0].id] = picture(0, (1800, 1200))
    row = (*ARGS, 1.0, "row3")
    strip = hub.want(*row)
    await hub.tick(hub.key(*row))
    assert max(strip.frame.tiles[0].image.size) == 960
    page = await shown(hub, clock)
    assert page.frame.image.size == (1800, 1200)
    assert [p.id for p in strip.frame.photos] == [p.id for p in plugin.listing[:3]]      # each once


@pytest.mark.asyncio
async def test_drawn_is_exactly_the_slideshow_asked_for(clock):
    hub, *_ = make(clock)
    row = (*ARGS, 1.0, "row3")
    strip = hub.want(*row)
    await hub.tick(hub.key(*row))
    assert hub.drawn(*row) is strip
    assert hub.drawn(*ARGS, 1.0, "row1").frame is None      # not the strip's photos in a box for one
