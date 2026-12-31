"""Walls in the photo hub (#905): collage, polaroids and filmstrip. One thing changes at a time, few photos are handled,
and the pictures stay inside the memory bound."""
from __future__ import annotations

import pytest

from tests.core.test_photos import make, step
from tests.photofakes import FakePhotos, photo, picture
from ttywall.core import photos as P
from ttywall.core import photowall as W

SHAPE = 1.78
WALLS = ["collage", "polaroids", "filmstrip"]


def album(n: int, size=(900, 600), sizes: "dict[int, tuple[int, int]] | None" = None) -> FakePhotos:
    plugin = FakePhotos(range(n))
    plugin.data = {photo(i).id: picture(i, (sizes or {}).get(i, size)) for i in range(max(n, 40))}
    return plugin


def key(wall: str, order: str = "chronological"):
    return ("album1", order, 30.0, SHAPE, wall)


def num(p) -> int:
    return int(p.id[3:7])


async def later(hub, clock, k):
    """One duration later, with somebody still looking."""
    clock.t += 1
    hub.want(*k)
    clock.t += 29
    return await step(hub, clock, k)


@pytest.mark.asyncio
async def test_polaroids_replace_the_oldest_print_one_at_a_time():
    hub, clock = make(album(10))
    st = await step(hub, clock, key("polaroids"))
    assert [(t.slot, num(t.photo)) for t in st.frame.tiles] == [(0, 0), (1, 1), (2, 2), (3, 3)]
    for new, slot in ((4, 0), (5, 1), (6, 2), (7, 3), (8, 0)):
        before = {t.slot: t for t in st.frame.tiles}
        st = await later(hub, clock, key("polaroids"))
        after = {t.slot: t for t in st.frame.tiles}
        assert [s for s in after if after[s].photo != before[s].photo] == [slot] and num(after[slot].photo) == new
        assert all(after[s].image is before[s].image for s in after if s != slot)


@pytest.mark.asyncio
async def test_a_collage_changes_one_tile_and_keeps_the_places():
    hub, clock = make(album(20))
    st = await step(hub, clock, key("collage"))
    assert len(st.frame.tiles) == 5
    changed = []
    for _ in range(8):
        before = st.frame.tiles
        st = await later(hub, clock, key("collage"))
        after = st.frame.tiles
        assert [t.box for t in after] == [t.box for t in before]
        diff = [i for i in range(5) if after[i].photo != before[i].photo]
        assert len(diff) == 1
        changed += diff
    assert sorted(changed[:5]) == [0, 1, 2, 3, 4]                  # the oldest first, each in turn
    assert len({num(t.photo) for t in st.frame.tiles}) == 5


@pytest.mark.asyncio
async def test_a_collage_of_mixed_shapes_never_cuts_more_than_needed_for_long():
    sizes = {i: ((600, 900) if i % 3 == 0 else (900, 600)) for i in range(40)}
    hub, clock = make(album(30, sizes=sizes))
    st = await step(hub, clock, key("collage", "shuffle"))
    moved = 0
    for _ in range(40):
        before = st.frame.tiles
        st = await later(hub, clock, key("collage", "shuffle"))
        tiles = st.frame.tiles
        assert 3 <= len(tiles) <= 5 and len({t.photo.id for t in tiles}) == len(tiles)
        for t in tiles:
            assert W.lost_by_filling(*t.image.size, *W.box_shape(t.box, SHAPE)) <= 0.19 or len(tiles) == 3
        moved += [t.box for t in tiles] != [t.box for t in before]
    assert moved < 20                                                  # most steps change one tile only


@pytest.mark.asyncio
@pytest.mark.parametrize("shapes", ["wwww", "uuuu", "uuuww", "wwwwu", "uwuw", "sssss"])
async def test_a_small_album_shows_every_photo_in_a_collage_sooner_or_later(shapes):
    kinds = {"w": (900, 600), "u": (600, 900), "s": (800, 800)}
    hub, clock = make(album(len(shapes), sizes={i: kinds[c] for i, c in enumerate(shapes)}))
    k = key("collage", "shuffle")
    st = await step(hub, clock, k)
    seen = set()
    for _ in range(20):
        seen |= {num(t.photo) for t in st.frame.tiles}
        assert len(st.frame.tiles) >= min(3, len(shapes))
        st = await later(hub, clock, k)
    assert seen == set(range(len(shapes)))


@pytest.mark.asyncio
async def test_a_filmstrip_moves_the_next_photo_up():
    plugin = album(12)
    hub, clock = make(plugin)
    st = await step(hub, clock, key("filmstrip"))
    assert num(st.frame.photo) == 0 and [num(t.photo) for t in st.frame.tiles] == [1, 2, 3, 4, 5]
    assert max(st.frame.tiles[0].image.size) <= W.TILE_SIDE["filmstrip"] < max(st.frame.image.size)
    for n in range(1, 14):
        st = await later(hub, clock, key("filmstrip"))
        assert num(st.frame.photo) == n % 12 and st.position == n % 12 + 1
        assert [num(t.photo) for t in st.frame.tiles] == [(n + i) % 12 for i in range(1, 6)]


@pytest.mark.asyncio
@pytest.mark.parametrize("wall", WALLS)
async def test_shuffle_on_a_wall_shows_every_photo_once_a_round(wall):
    hub, clock = make(album(13))
    k = key(wall, "shuffle")
    st = await step(hub, clock, k)
    seen = [num(st.frame.photo)] if wall == "filmstrip" else [num(t.photo) for t in st.frame.tiles]
    while len(seen) < 39:
        had = {num(t.photo) for t in st.frame.tiles}
        st = await later(hub, clock, k)
        if wall == "filmstrip":
            seen.append(num(st.frame.photo))
        else:
            seen += [n for n in (num(t.photo) for t in st.frame.tiles) if n not in had]
    for start in (0, 13):
        assert len(set(seen[start:start + 13])) >= (13 if wall == "filmstrip" else 12), seen


@pytest.mark.asyncio
@pytest.mark.parametrize("wall", WALLS)
@pytest.mark.parametrize("n", [0, 1, 2, 3, 6])
async def test_few_photos(wall, n):
    plugin = album(n)
    hub, clock = make(plugin)
    k = key(wall)
    st = await step(hub, clock, k)
    if not n:
        assert st.frame is None and st.count == 0 and not plugin.fetched
        return
    shown = []
    for _ in range(8):
        f = st.frame
        ids = [p.id for p in f.photos]
        assert len(ids) == len(set(ids)) == min(n, 6 if wall == "filmstrip" else W.PLACES[wall])
        shown.append((num(f.photo), tuple(num(p) for p in f.photos)))
        st = await later(hub, clock, k)
    if wall == "filmstrip" and n > 1:
        assert [big for big, _ in shown[:n]] == list(range(n))          # the large one goes round
    elif n <= W.PLACES[wall]:
        assert len({f for _b, f in shown}) == 1                          # everything is on: nothing changes
        assert len(plugin.fetched) == n


@pytest.mark.asyncio
@pytest.mark.parametrize("wall", WALLS)
async def test_a_new_photo_is_shown_next_and_marked_once(wall):
    plugin = album(12)
    hub, clock = make(plugin)
    k = key(wall)
    st = await step(hub, clock, k)
    plugin.listing = [*plugin.listing, photo(30)]
    await step(hub, clock, k, 1)
    st = await step(hub, clock, k, 4)
    clock.t += 25
    st = await step(hub, clock, k)

    def new(f):
        return [num(f.photo)] if wall == "filmstrip" and f.new else [num(t.photo) for t in f.tiles if t.new]

    assert new(st.frame) == [30] and st.count == 13
    st = await later(hub, clock, k)
    assert new(st.frame) == []


@pytest.mark.asyncio
async def test_a_new_photo_in_a_small_album_loses_its_mark_after_a_while():
    plugin = album(2)
    hub, clock = make(plugin)
    k = key("polaroids")
    await step(hub, clock, k)
    plugin.listing = [*plugin.listing, photo(30)]
    st = await step(hub, clock, k, 1)
    st = await later(hub, clock, k)
    assert [t.new for t in st.frame.tiles] == [False, False, True] and [t.slot for t in st.frame.tiles] == [0, 1, 2]
    st = await later(hub, clock, k)
    st = await later(hub, clock, k)
    assert [t.new for t in st.frame.tiles] == [False, False, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("wall", WALLS)
async def test_a_removed_photo_goes_at_once(wall):
    plugin = album(8)
    hub, clock = make(plugin)
    k = key(wall)
    st = await step(hub, clock, k)
    gone = st.frame.photos[1].id
    plugin.listing = [p for p in plugin.listing if p.id != gone]
    st = await step(hub, clock, k, 1)
    assert st.count == 7 and gone not in [p.id for p in st.frame.photos]
    assert all(gone not in [p.id for p in f.photos] for f in hub._frames(hub._shows[k]))
    plugin.listing = []
    st = await step(hub, clock, k, 1)
    assert st.frame is None and st.count == 0 and hub.held_bytes() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("wall", ["collage", "polaroids"])
async def test_panoramas_get_no_tile_and_an_album_of_them_is_shown_whole(wall):
    sizes = {1: (1440, 400), 3: (1440, 400)}
    hub, clock = make(album(6, size=(900, 600), sizes=sizes))
    st = await step(hub, clock, key(wall))
    for _ in range(6):
        assert not {num(p) for p in st.frame.photos} & {1, 3}
        st = await later(hub, clock, key(wall))
    hub, clock = make(album(3, size=(1440, 400)))
    st = await step(hub, clock, key(wall))
    assert st.frame.tiles == () and num(st.frame.photo) == 0
    assert num((await later(hub, clock, key(wall))).frame.photo) == 1


@pytest.mark.asyncio
async def test_a_panorama_is_small_in_the_strip_and_never_large():
    hub, clock = make(album(8, sizes={2: (1440, 400)}))
    st = await step(hub, clock, key("filmstrip"))
    assert 2 in [num(t.photo) for t in st.frame.tiles]
    for _ in range(16):
        st = await later(hub, clock, key("filmstrip"))
        assert num(st.frame.photo) != 2


@pytest.mark.asyncio
@pytest.mark.parametrize("wall", WALLS)
async def test_a_source_that_is_down_leaves_the_wall(wall):
    plugin = album(20)
    hub, clock = make(plugin)
    k = key(wall)
    st = await step(hub, clock, k)
    plugin.broken = {photo(i).id: ConnectionError("down") for i in range(20)}
    for _ in range(100):
        st = await step(hub, clock, k, 2)
        assert st.frame is not None and st.frame.photos
    assert st.error == "unreachable"
    plugin.broken = {}
    before = st.frame.seq
    for _ in range(100):
        st = await step(hub, clock, k, 2)
    assert st.error == "" and st.frame.seq != before


@pytest.mark.asyncio
async def test_a_stopped_filmstrip_gives_the_strip_back():
    hub, clock = make(album(12))
    k = key("filmstrip")
    await step(hub, clock, k)
    clock.t += 100
    assert hub.reap() == [k] and hub.held_bytes() == 0
    st = await step(hub, clock, k)
    assert [num(p) for p in st.frame.photos] == [1, 2, 3, 4, 5, 6]


@pytest.mark.asyncio
async def test_many_walls_stay_inside_the_memory_bound(monkeypatch):
    tile = 1280 * 1280 * 4
    monkeypatch.setattr(P, "MAX_MEMORY", 9 * tile)
    hub, clock = make(album(12, size=(1920, 1920)))
    keys = [("album1", "shuffle", 30.0, shape, w) for w in ("collage", "polaroids") for shape in (1.78, 0.56)]
    for _ in range(6):
        for k in keys:
            await later(hub, clock, k)
            assert hub.held_bytes() <= P.MAX_MEMORY
    for s in hub._shows.values():
        for f in hub._frames(s):
            assert all(max(t.image.size) <= W.TILE_SIDE[f.wall] for t in f.tiles)
    assert any(s.state.frame is not None and len(s.state.frame.tiles) >= 4 for s in hub._shows.values())


@pytest.mark.asyncio
async def test_a_new_panorama_comes_into_the_strip_at_once():
    plugin = album(12, sizes={30: (1440, 400)})
    hub, clock = make(plugin)
    k = key("filmstrip")
    await step(hub, clock, k)
    plugin.listing = [*plugin.listing, photo(30)]
    await step(hub, clock, k, 1)
    st = await later(hub, clock, k)
    assert num(st.frame.photo) != 30 and num(st.frame.tiles[0].photo) == 30 and len(st.frame.tiles) == 5
    assert max(st.frame.tiles[0].image.size) <= W.TILE_SIDE["filmstrip"]
    larges = []
    for _ in range(12):
        larges.append(num(st.frame.photo))
        st = await later(hub, clock, k)
    assert 30 not in larges and len(set(larges)) == 12              # nobody lost a turn


@pytest.mark.asyncio
async def test_new_photos_that_waited_in_the_strip_are_marked_when_large():
    plugin = album(1)
    hub, clock = make(plugin)
    k = key("filmstrip")
    await step(hub, clock, k)
    plugin.listing = [*plugin.listing, photo(30), photo(31)]
    await step(hub, clock, k, 1)
    marks = {}
    for _ in range(6):
        st = await later(hub, clock, k)
        marks.setdefault(num(st.frame.photo), []).append(st.frame.new)
    assert marks[30] == [True, False] and marks[31] == [True, False] and not any(marks[0])
