"""Pairs in the photo hub (#905 step 3): two upright photos in one frame, each photo still once a round."""
from __future__ import annotations

import pytest

from tests.core.test_photos import make, step
from tests.photofakes import FakePhotos, photo, picture

WIDE, UPRIGHT_SCREEN = 1.78, 0.56


def album(shapes: str, hints: bool = False) -> FakePhotos:
    """One photo per letter: ``u`` upright, ``w`` wide."""
    sizes = {"u": (750, 1000), "w": (1000, 667)}
    plugin = FakePhotos(range(len(shapes)))
    plugin.listing = [photo(n, **(dict(width=sizes[c][0], height=sizes[c][1]) if hints else {}))
                      for n, c in enumerate(shapes)]
    plugin.data = {p.id: picture(n, sizes[c]) for n, (p, c) in enumerate(zip(plugin.listing, shapes))}
    return plugin


async def slides(hub, clock, key, n):
    """The photo numbers of the next ``n`` frames."""
    out = []
    st = await step(hub, clock, key)
    out.append(tuple(int(p.id[3:7]) for p in st.frame.photos))
    for _ in range(n - 1):
        clock.t += 1
        hub.want(key[0], key[1], key[2], *key[3:])
        clock.t += 29
        st = await step(hub, clock, key)
        out.append(tuple(int(p.id[3:7]) for p in st.frame.photos))
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["chronological", "oldest"])
async def test_two_upright_photos_share_a_frame_and_the_later_one_has_had_its_turn(order):
    hub, clock = make(album("uwwuwu"))
    key = ("album1", order, 30.0, WIDE)
    assert await slides(hub, clock, key, 5) == [(0, 3), (1,), (2,), (4,), (5,)]     # 4: no partner left ahead


@pytest.mark.asyncio
async def test_the_partner_is_looked_for_only_five_ahead():
    hub, clock = make(album("uwwwwwu"))
    got = await slides(hub, clock, ("album1", "chronological", 30.0, WIDE), 7)
    assert got == [(0,), (1,), (2,), (3,), (4,), (5,), (6,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("hints", [False, True])
async def test_shuffle_with_pairs_shows_every_photo_once_a_round(hints):
    plugin = album("uwuuwuwwuu", hints)
    hub, clock = make(plugin)
    key = ("album1", "shuffle", 30.0, WIDE)
    rounds, seen, pairs = [], [], 0
    for frame in await slides(hub, clock, key, 30):
        pairs += len(frame) == 2
        seen += frame
        if len(seen) >= 10:
            rounds.append(seen)
            seen = []
    assert pairs >= 4 and len(rounds) >= 3
    for r in rounds:
        assert sorted(r) == list(range(10))
    assert len(plugin.fetched) <= sum(len(r) for r in rounds) + 12      # looking ahead fetches nothing twice


@pytest.mark.asyncio
async def test_an_upright_screen_pairs_the_wide_ones_and_has_its_own_slideshow():
    plugin = album("uwwu")
    hub, clock = make(plugin)
    assert (await slides(hub, clock, ("album1", "chronological", 30.0, UPRIGHT_SCREEN), 2)) == [(0,), (1, 2)]
    assert (await slides(hub, clock, ("album1", "chronological", 30.0), 1)) == [(0,)]
    assert len(hub._shows) == 2 and hub.peek("album1", "chronological", 30.0, 1.6).count == 4


@pytest.mark.asyncio
async def test_a_removed_partner_takes_the_pair_off_and_the_other_comes_again():
    plugin = album("uuwww")
    hub, clock = make(plugin)
    key = ("album1", "chronological", 30.0, WIDE)
    assert await slides(hub, clock, key, 1) == [(0, 1)]
    plugin.listing = [p for p in plugin.listing if p.id != photo(1).id]
    st = await step(hub, clock, key, 1)
    assert all(p.id != photo(1).id for p in st.frame.photos) and st.count == 4
    assert all(f.partner_photo is None or f.partner_photo.id != photo(1).id for f in hub._frames(hub._shows[key]))


@pytest.mark.asyncio
async def test_a_stopped_slideshow_gives_the_pair_that_was_not_shown_back():
    plugin = album("wuuw")
    hub, clock = make(plugin)
    key = ("album1", "shuffle", 30.0, WIDE)
    await step(hub, clock, key)
    s = hub._shows[key]
    waiting = len(s.seq.remaining) + len(s.next[0].photos)
    clock.t += 100
    hub.reap()
    seq = hub._memory[key][1]
    assert len(seq.remaining) == waiting and not hub._shows


@pytest.mark.asyncio
async def test_a_partner_does_not_come_again_when_the_photo_after_it_was_given_back():
    hub, clock = make(album("uwuwww"))
    key = ("album1", "chronological", 30.0, WIDE)
    assert await slides(hub, clock, key, 2) == [(0, 2), (1,)]       # 3 is ready, past the partner 2
    clock.t += 100
    hub.reap()                                                     # the page was away: 3 is given back
    assert await slides(hub, clock, key, 3) == [(3,), (4,), (5,)]


@pytest.mark.asyncio
async def test_a_tiny_photo_is_left_out():
    plugin = FakePhotos(range(2))
    plugin.data = {photo(0).id: picture(0, (120, 90))}
    hub, clock = make(plugin)
    st = await step(hub, clock, ("album1", "chronological", 30.0))
    assert st.frame.photo.id == photo(1).id
