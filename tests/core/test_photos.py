"""The photo hub (#905): order, new and removed photos, failures, limits and forgetting."""
from __future__ import annotations

import asyncio
import io
import logging
import random
import threading

import pytest
from PIL import Image

from tests.photofakes import FakePhotos, photo, picture, source
from ttywall.core import photos as P
from ttywall.plugins.base import AuthError


class Clock:
    t = 1000.0

    def __call__(self) -> float:
        return self.t


def make(plugin: FakePhotos, **kw):
    clock = Clock()
    hub = P.PhotoHub(lambda sid: source(plugin) if sid == "album1" else None, clock=clock, autorun=False,
                     rnd=random.Random(1), **kw)
    return hub, clock


async def step(hub, clock, key, dt=0.0):
    clock.t += dt
    st = hub.want(*key)
    await hub.tick(key)
    return st


async def shown(hub, clock, key, n):
    """The ids of the next ``n`` slides."""
    out = []
    st = await step(hub, clock, key)
    out.append(st.frame.photo.id)
    for _ in range(n - 1):
        clock.t += 1
        hub.want(*key)
        clock.t += 29                 # the duration is over, and somebody is still looking
        st = await step(hub, clock, key)
        out.append(st.frame.photo.id)
    return out


KEY = ("album1", "shuffle", 30.0)


@pytest.mark.asyncio
async def test_shuffle_shows_every_photo_once_before_a_new_round():
    hub, clock = make(FakePhotos(range(7)))
    ids = await shown(hub, clock, KEY, 21)
    for start in (0, 7, 14):
        assert len(set(ids[start:start + 7])) == 7
    assert all(a != b for a, b in zip(ids, ids[1:]))


@pytest.mark.asyncio
@pytest.mark.parametrize("order,want", [("newest", [2, 0, 1]), ("oldest", [1, 0, 2]), ("chronological", [0, 1, 2])])
async def test_orders(order, want):
    plugin = FakePhotos(())
    plugin.listing = [photo(0, taken=10, added=200), photo(1, taken=20, added=100), photo(2, taken=30, added=300)]
    hub, clock = make(plugin)
    ids = await shown(hub, clock, ("album1", order, 30.0), 4)
    assert ids == [photo(n).id for n in want] + [photo(want[0]).id]


@pytest.mark.asyncio
async def test_a_new_photo_is_next_once_and_a_removed_one_goes_at_once():
    plugin = FakePhotos(range(5))
    hub, clock = make(plugin)
    key = ("album1", "chronological", 30.0)
    st = await step(hub, clock, key)
    assert st.frame.photo.id == photo(0).id and not st.frame.new and (st.position, st.count) == (1, 5)
    plugin.listing = [*plugin.listing, photo(9)]
    await step(hub, clock, key, 1)
    st = await step(hub, clock, key, 4)
    clock.t += 25
    st = await step(hub, clock, key)
    assert st.frame.photo.id == photo(9).id and st.frame.new and st.count == 6
    later = await shown(hub, clock, key, 1)
    assert later == [photo(9).id]
    clock.t += 1
    hub.want(*key)
    clock.t += 30
    st = await step(hub, clock, key)
    assert st.frame.photo.id == photo(1).id and not st.frame.new         # the order goes on where it was
    plugin.listing = [p for p in plugin.listing if p.id != photo(1).id]
    st = await step(hub, clock, key, 1)
    assert st.frame.photo.id != photo(1).id and st.count == 5
    assert photo(1).id not in [f.photo.id for f in hub._frames(hub._shows[key])]


@pytest.mark.asyncio
async def test_the_next_picture_is_ready_before_it_is_due():
    plugin = FakePhotos(range(3))
    hub, clock = make(plugin)
    await step(hub, clock, KEY)
    assert len(plugin.fetched) == 2 and hub._shows[KEY].next is not None
    for _ in range(20):
        await step(hub, clock, KEY, 1)
    assert len(plugin.fetched) == 2


@pytest.mark.asyncio
async def test_one_photo_is_fetched_once():
    plugin = FakePhotos(range(1))
    hub, clock = make(plugin)
    seqs = []
    for _ in range(100):
        st = await step(hub, clock, KEY, 1)
        seqs.append(st.frame.seq)
    assert len(plugin.fetched) == 1 and set(seqs) == {seqs[0]}


@pytest.mark.asyncio
async def test_a_broken_picture_is_skipped_and_the_log_names_neither_id_nor_message(caplog):
    plugin = FakePhotos(range(4))
    plugin.broken[photo(1).id] = RuntimeError("http://photos.example.com/secret-path")
    plugin.data[photo(2).id] = b"not a picture"
    hub, clock = make(plugin)
    with caplog.at_level(logging.DEBUG):
        ids = await shown(hub, clock, ("album1", "chronological", 30.0), 4)
    assert set(ids) == {photo(0).id, photo(3).id}
    assert "album1" in caplog.text and "secret-path" not in caplog.text and "7f3a" not in caplog.text


@pytest.mark.asyncio
async def test_a_source_that_is_down_keeps_the_pictures_it_has():
    plugin = FakePhotos(range(8))
    hub, clock = make(plugin)
    key = ("album1", "chronological", 30.0)
    before = await shown(hub, clock, key, 3)
    plugin.broken = {p.id: ConnectionError("down") for p in plugin.listing}
    plugin.listing = None                       # a restarted instance that has not listed yet
    seen = []
    for _ in range(300):
        st = await step(hub, clock, key, 2)
        assert st.frame is not None and st.count == 8
        seen.append(st.frame.photo.id)
    assert set(before) <= set(seen) and st.error == "unreachable" and len(set(seen)) <= P.HELD + 2
    plugin.broken = {}
    after = set()
    for _ in range(150):
        st = await step(hub, clock, key, 2)
        after.add(st.frame.photo.id)
    assert st.error == "" and {photo(n).id for n in (3, 4, 5)} <= after       # the order went on, nothing was lost


@pytest.mark.asyncio
async def test_refused_credentials_wait_long():
    plugin = FakePhotos(range(3))
    plugin.broken = {p.id: AuthError("no") for p in plugin.listing}
    hub, clock = make(plugin)
    for _ in range(100):
        st = await step(hub, clock, KEY, 2)
    assert st.frame is None and st.error == "auth" and len(plugin.fetched) == 1


@pytest.mark.asyncio
async def test_nothing_is_fetched_unwanted_and_all_is_forgotten_after_30_s():
    plugin = FakePhotos(range(6))
    hub, clock = make(plugin)
    key = ("album1", "chronological", 30.0)
    st = await step(hub, clock, key)
    clock.t += 20
    await hub.tick(key)                         # nobody asked for 20 s
    assert len(plugin.fetched) == 2 and hub.reap() == []
    clock.t += 11
    assert hub.reap() == [key]
    assert st.frame is None and st.count is None and hub.held_bytes() == 0 and hub._shows == {}
    st = await step(hub, clock, key)
    assert st.frame.photo.id == photo(1).id     # where it was, ids only were kept
    assert hub.peek(*key) is st


@pytest.mark.asyncio
async def test_back_after_a_pause_starts_with_the_photo_that_is_due():
    hub, clock = make(FakePhotos(range(4)))
    key = ("album1", "chronological", 30.0)
    st = await step(hub, clock, key)
    clock.t += 3
    assert hub.want(*key).frame.photo.id == photo(0).id
    clock.t += 28                               # another page of the rotation was shown
    assert hub.want(*key) is st and st.frame.photo.id == photo(1).id


@pytest.mark.asyncio
async def test_a_list_that_fails_is_logged_once(caplog):
    plugin = FakePhotos(range(4))
    plugin.photos = lambda ctx: 1 / 0
    hub, clock = make(plugin)
    for _ in range(5):
        await step(hub, clock, KEY, 1)
    assert caplog.text.count("could not be listed") == 1


@pytest.mark.asyncio
async def test_peek_never_fetches():
    plugin = FakePhotos(range(6))
    hub, _clock = make(plugin)
    assert hub.peek(*KEY).count == 6 and plugin.fetched == [] and hub._shows == {}
    assert hub.peek("gone", "shuffle", 30.0).count is None


@pytest.mark.asyncio
async def test_another_configuration_forgets_the_pictures():
    plugin = FakePhotos(range(3))
    token = ["a"]
    clock = Clock()
    hub = P.PhotoHub(lambda sid: source(plugin, token[0]), clock=clock, autorun=False)
    await step(hub, clock, KEY)
    token[0], plugin.listing = "b", None
    st = await step(hub, clock, KEY)
    assert st.frame is None and st.count is None and hub.held_bytes() == 0


@pytest.mark.asyncio
async def test_memory_stays_below_the_bound(monkeypatch):
    monkeypatch.setattr(P, "MAX_MEMORY", 5 * 640 * 480 * 4)
    hub, clock = make(FakePhotos(range(20)))
    for _ in range(12):
        await shown(hub, clock, KEY, 2)
        await shown(hub, clock, ("album1", "newest", 30.0), 2)
        assert hub.held_bytes() <= P.MAX_MEMORY
    for i in range(P.MAX_SHOWS):
        hub.want("album1", "oldest", 100.0 + i)
    assert hub.want("album1", "oldest", 999.0).error == "too many slideshows" and len(hub._shows) == P.MAX_SHOWS


def test_current_and_next_of_every_show_fit_the_bound():
    assert P.MAX_SHOWS * 2 * P.MAX_SIDE[0] * P.MAX_SIDE[1] * 4 <= P.MAX_MEMORY * 1.02


@pytest.mark.asyncio
async def test_decoding_runs_in_a_worker_thread(monkeypatch):
    threads = []
    real = P.decode
    monkeypatch.setattr(P, "decode", lambda data: threads.append(threading.current_thread()) or real(data))
    hub, clock = make(FakePhotos(range(1)))
    await step(hub, clock, KEY)
    assert threads and threading.main_thread() not in threads


def test_decode_turns_by_exif_limits_and_drops_metadata(monkeypatch):
    exif = Image.Exif()
    exif[0x0112] = 6                            # turn a quarter clockwise
    img = P.decode(picture(1, (3000, 2000), exif=exif))
    assert img.size == (1280, 1920) and img.mode == "RGB" and not img.info
    assert P.decode(picture(1, (100, 80), "PNG")).size == (100, 80)
    assert P.decode(picture(1, (100, 80), "WEBP")).size == (100, 80)
    for bad in (b"", b"GIF89a...", picture(1, (10, 10), "BMP")):
        with pytest.raises(P.DecodeError):
            P.decode(bad)
    monkeypatch.setattr(P, "MAX_BYTES", 100)
    with pytest.raises(P.DecodeError):
        P.decode(picture())
    monkeypatch.setattr(P, "MAX_BYTES", 1 << 24)
    monkeypatch.setattr(P, "MAX_PIXELS", 1000)
    buf = io.BytesIO()
    Image.new("RGB", (100, 100)).save(buf, "PNG")
    with pytest.raises(P.DecodeError, match="pixels"):
        P.decode(buf.getvalue())


@pytest.mark.asyncio
async def test_the_task_and_the_reaper_run_and_close():
    plugin = FakePhotos(range(3))
    frames = []
    hub = P.PhotoHub(lambda sid: source(plugin), linger=0.3, on_frame=lambda: frames.append(1))
    st = hub.want(*KEY)
    for _ in range(100):
        await asyncio.sleep(0.05)
        if st.frame is not None:
            break
    assert st.frame is not None and frames
    for _ in range(100):
        await asyncio.sleep(0.05)
        if not hub._shows:
            break
    assert not hub._shows and st.frame is None
    await hub.close()


class Saved:
    """The two methods of the ``Store`` the hub keeps the shown photos in."""

    def __init__(self) -> None:
        self.data: dict = {}

    def photo_shown(self, source, show):
        return self.data.get((source, show), "")

    def set_photo_shown(self, source, show, shown):
        self.data[source, show] = shown


@pytest.mark.asyncio
async def test_a_restart_finishes_the_round_instead_of_beginning_again():
    saved, plugin = Saved(), FakePhotos(range(7))
    hub, clock = make(plugin, state=saved)
    first = await shown(hub, clock, KEY, 4)
    await hub.close()
    text = saved.data["album1", "shuffle|30.0"]
    assert len(text.split()) == 4 and "id-" not in text        # hashes, never the ids
    hub, clock = make(plugin, state=saved)                     # another process
    rest = await shown(hub, clock, KEY, 3)
    assert sorted(first + rest) == sorted(p.id for p in plugin.listing)
    await hub.close()
    assert len(saved.data["album1", "shuffle|30.0"].split()) == 7
    hub, clock = make(plugin, state=saved)                     # the round was complete: a new one
    again = await shown(hub, clock, KEY, 2)
    assert again[0] != rest[-1] and len(saved.data["album1", "shuffle|30.0"].split()) == 2


@pytest.mark.asyncio
async def test_a_restart_goes_on_in_order_and_ignores_photos_that_are_gone():
    saved, plugin = Saved(), FakePhotos(range(5))
    key = ("album1", "chronological", 30.0)
    hub, clock = make(plugin, state=saved)
    await shown(hub, clock, key, 3)                            # 0 1 2
    await hub.close()
    plugin.listing = [p for p in plugin.listing if p.id != photo(2).id]
    hub, clock = make(plugin, state=saved)
    assert await shown(hub, clock, key, 2) == [photo(3).id, photo(4).id]
    await hub.close()
    saved.data["album1", "chronological|30.0"] = "nothing known here"
    hub, clock = make(plugin, state=saved)
    assert await shown(hub, clock, key, 1) == [photo(0).id]


def test_what_is_kept_is_bounded(monkeypatch):
    monkeypatch.setattr(P, "SHOWN_MAX", 3)
    seq = P.Sequence("shuffle", random.Random(1), "a b c d e")
    assert seq.shown_text() == "c d e"
    seq.mark(["x", "y"])
    assert len(seq.shown) == 3


def test_ids_that_are_not_newly_added_are_not_marked_new():
    seq = P.Sequence("shuffle", random.Random(1))
    seq.update({p.id: p for p in (photo(0), photo(1))}, False)
    seq.take(2)
    seq.update({p.id: p for p in (photo(2), photo(3))}, False)
    picks = [seq.take(2) for _ in range(2)]
    assert sorted(p.id for p in picks) == [photo(2).id, photo(3).id] and not any(p.new for p in picks)


def test_the_store_keeps_them_across_a_restart_and_follows_the_source(tmp_path):
    from ttywall.core.state import Store

    path = str(tmp_path / "state.json")
    now = [1000.0]
    store = Store(path=path, clock=lambda: now[0])
    store.set_photo_shown("album1", "shuffle|30.0", "aa bb")
    assert Store(path=path).photo_shown("album1", "shuffle|30.0") == ""       # not a write for every photo
    now[0] += 301
    store.tick()
    assert Store(path=path).photo_shown("album1", "shuffle|30.0") == "aa bb"
    for n in range(20):
        store.set_photo_shown("album1", f"shuffle|{n}.0", "cc")
    assert len(store.photos_state["album1"]) == Store.PHOTO_SHOWS_MAX
    store.rename_source("album1", "family")
    assert store.photo_shown("family", "shuffle|19.0") == "cc"
    store.remove_source("family")
    store.save()
    assert Store(path=path).photos_state == {}


@pytest.mark.asyncio
async def test_a_new_photo_does_not_move_the_place_an_order_goes_on_from():
    saved, plugin = Saved(), FakePhotos(range(6))
    key = ("album1", "chronological", 30.0)
    hub, clock = make(plugin, state=saved)
    await shown(hub, clock, key, 2)                            # 0 1
    plugin.listing = plugin.listing + [photo(9)]               # the latest of all, shown at once
    clock.t += 1
    hub.want(*key)
    await hub.tick(key)
    clock.t += 29
    assert (await step(hub, clock, key)).frame.photo.id == photo(9).id
    await hub.close()
    hub, clock = make(plugin, state=saved)
    assert await shown(hub, clock, key, 2) == [photo(2).id, photo(3).id]


def test_the_early_partner_of_a_pair_does_not_skip_the_photos_between():
    photos = {photo(n).id: photo(n) for n in range(6)}
    seq = P.Sequence("chronological", random.Random(1))
    seq.update(photos)
    seq.mark([photo(1).id, photo(4).id], photo(1).id)          # 4 shared the screen of 1
    again = P.Sequence("chronological", random.Random(1), seq.shown_text())
    again.update(photos)
    assert again.take(6).id == photo(2).id


@pytest.mark.asyncio
async def test_a_collage_goes_on_after_the_newest_tile_not_the_last_place():
    saved, plugin = Saved(), FakePhotos(range(12))
    key = P.PhotoHub.key("album1", "chronological", 30.0, 1.78, "polaroids")
    args = ("album1", "chronological", 30.0, 1.78, "polaroids")
    hub, clock = make(plugin, state=saved)
    for _ in range(3):
        st = hub.want(*args)
        await hub.tick(key)
        clock.t += 1
        hub.want(*args)
        clock.t += 29
    hub.want(*args)
    await hub.tick(key)
    newest = max(st.frame.tiles, key=lambda t: t.serial).photo.id
    await hub.close()
    seq = P.Sequence("chronological", random.Random(1), saved.data["album1", hub._variant(key)])
    seq.update({p.id: p for p in plugin.listing})
    order = [p.id for p in plugin.listing]
    assert seq.take(12).id == order[order.index(newest) + 1]


@pytest.mark.asyncio
async def test_a_deleted_source_leaves_nothing_behind():
    saved, plugin = Saved(), FakePhotos(range(4))
    hub, clock = make(plugin, state=saved)
    await shown(hub, clock, KEY, 1)
    saved.data.clear()                                         # Store.remove_source
    hub.provider = lambda sid: None
    await shown(hub, clock, KEY, 2)                            # the page still turns to the prepared one
    assert saved.data == {}
