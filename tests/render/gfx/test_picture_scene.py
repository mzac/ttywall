"""The picture page (#815) from synthetic data: what it shows, its states, what is scaled and fetched, and the still
pictures of the photo hub."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.plugins.fakes.picture import jpeg  # noqa: E402
from tests.render.gfx import picture_data as D  # noqa: E402
from ttywall.core.pagescenes import normalise, text_boxes  # noqa: E402
from ttywall.core.photos import EARLIER, PhotoHub, PictureState  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugins.base import Photo  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402
from ttywall.render.gfx.picture import night_share, sun_on_disc  # noqa: E402


def words(monkeypatch) -> list[str]:
    seen: list[str] = []

    def wrap(fn):
        def inner(self, x, y, s, *a, **kw):
            seen.append(str(s))
            return fn(self, x, y, s, *a, **kw)
        return inner

    for name in ("text", "mono", "caps"):
        monkeypatch.setattr(wx.C, name, wrap(getattr(wx.C, name)))
    return seen


def scene(view, pictures, size=(1920, 1080), **options):
    sc = gfx.make_scene("picture", *size, fmt="xrgb8888", source="picture", **options)
    sc.set_data(view)
    sc.set_pictures(pictures)
    return sc


def test_options_and_text_version():
    o = normalise({"scene": "picture", "source": "earth", "crop": [10, 10, 50, 50]})
    assert o["fit"] == "fit" and o["layout"] == "auto" and o["crop"] == (10.0, 10.0, 50.0, 50.0)
    assert [b["widget"] for b in text_boxes({"scene": "picture", "source": "earth"})] == ["earth.info"]
    for bad in ({}, {"source": "e", "fit": "contain"}, {"source": "e", "crop": [0, 0, 120, 100]},
                {"source": "e", "layout": "grid"}):
        with pytest.raises(ValueError):
            normalise({"scene": "picture", **bad})


def test_geometry():
    assert night_share((0, 0), (0, 0)) == 0 and night_share((0, 0), (0, 180)) == pytest.approx(1)
    assert night_share((0, 0), (0, 90)) == pytest.approx(0.5)
    assert sun_on_disc(-75.0, (0, -75.0)) == (0, 0)
    assert sun_on_disc(-75.0, (0, 105.0)) is None
    x, y = sun_on_disc(-75.0, (-23.0, -140.0))
    assert -1 < x < 0 and -1 < y < 0


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1920)])
def test_the_earth_page(monkeypatch, size):
    seen = words(monkeypatch)
    scene(D.view(), D.pictures(side=600), size).render(D.NOW)
    text = " | ".join(seen)
    assert "Earth now" in seen and "21:20" in seen and "10 minutes ago" in text and "now" in seen
    assert "NOAA / NESDIS / STAR" in text and "% of it" in text and "NO ALARMS" not in text.upper()


def test_the_epic_page_says_its_date_and_age(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view("epic"), D.pictures("epic", side=600)).render(D.NOW)
    text = " | ".join(seen)
    assert "The Earth" in seen and "20 December 2026" in text and "2 days ago" in text
    assert "8 OF 11 PICTURES" in text.upper() and "CENTRED ON" in text.upper() and "NASA EPIC / DSCOVR" in text


def test_a_picture_of_your_own_has_one_caption_line(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view("custom"), D.pictures("custom", side=600)).render(D.NOW)
    assert seen[0] == "Northfield Harbour Office" and "The harbour at Northfield" in seen[1] and len(seen) == 2
    assert "published 22 Dec 2026" in seen[1]
    seen.clear()                                # beside the panel: its own caption is the heading, not "The Earth"
    scene(D.view("custom"), D.pictures("custom", side=600), layout="earth").render(D.NOW)
    assert "The harbour at Northfield" in seen and "The Earth" not in seen


def test_the_stamp_of_a_file_is_not_called_the_time_it_was_taken(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view(), D.pictures(side=300)).render(D.NOW)
    assert "Picture published" in seen and "Picture taken" not in seen
    seen.clear()
    scene(D.view("epic"), D.pictures("epic", side=300)).render(D.NOW)
    assert "Picture taken" in seen


@pytest.mark.parametrize("view,pictures,expect", [
    (D.view(state=SourceState.FAILED), D.pictures(side=300, error="unreachable"), "not updated since"),
    (D.view(taken=D.NOW - 9000), D.pictures(image=False), "waiting for the picture"),
    (D.view(), D.pictures(image=False, error="http"), "cannot be read"),
    (None, None, "source not found"),
])
def test_states_are_said(monkeypatch, view, pictures, expect):
    seen = words(monkeypatch)
    scene(view, pictures).render(D.NOW)
    assert expect in " | ".join(seen).lower()


def test_scaled_once_per_picture_and_size():
    sc = scene(D.view(), D.pictures(side=600))
    sc.render(D.NOW)
    made = sc.scalings
    assert made == 1 + 8
    sc.render(D.NOW + 60)                   # a new minute: the text changes, no picture is scaled again
    assert sc.scalings == made and sc.builds == 2


# ---------------------------------------------------------------- the hub


class Source:
    small_pictures = True

    def __init__(self, ids=("a",)):
        self.list = [Photo(i, taken=1_800_000_000.0 + n) for n, i in enumerate(ids)]
        self.asked: list[str] = []
        self.fail = False
        self.ctx = type("Ctx", (), {"source_id": "p"})()
        self.token = 1

    @property
    def plugin(self):
        return self

    def photos(self, ctx):
        return self.list

    async def picture(self, ctx, photo_id):
        self.asked.append(photo_id)
        if self.fail:
            raise ConnectionError("down")
        return jpeg(640, 640)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def hub(src, clock):
    return PhotoHub(lambda sid: src if sid == "p" else None, clock=clock, autorun=False)


async def settle():
    for _ in range(100):
        await asyncio.sleep(0.005)


async def test_hub_fetches_once_and_keeps_the_last_good_picture():
    src, clock = Source(), Clock()
    h = hub(src, clock)
    assert h.picture_set("p").image is None
    await settle()
    first = h.picture_set("p")
    assert first.image.size == (640, 640) and first.shown.id == "a" and src.asked == ["a"]
    assert h.picture_set("p").image is first.image and src.asked == ["a"]
    assert h.held_bytes() == 640 * 640 * 4 + 330 * 330 * 4          # and the small copy kept as history
    src.list, src.fail = [Photo("b", taken=1_800_000_600.0)], True
    h.picture_set("p")
    await settle()
    state = h.picture_set("p")
    assert state.image is first.image and state.shown.id == "a" and state.current.id == "b"
    assert state.error == "unreachable" and src.asked == ["a", "b"]
    src.fail, clock.t = False, 10.0
    h.picture_set("p")
    await settle()
    assert h.picture_set("p").shown.id == "b" and h.picture_set("p").error == ""
    await h.close()


async def test_hub_history_and_forgetting():
    src, clock = Source(), Clock()
    h = hub(src, clock)
    for n, hours in enumerate((0, 1, 3, 30)):
        src.list = [Photo(f"x{n}", taken=1_800_000_000.0 + hours * 3600)]
        h.picture_set("p")
        await settle()
        h.picture_set("p")
    state = h.picture_set("p")
    assert state.history and [s.photo.id for s in state.earlier] == ["x3"]     # one hour later: not kept; a day: gone
    assert max(state.earlier[0].image.size) == 330
    clock.t = 100.0
    h.reap()
    assert h.held_bytes() == 0
    assert h.picture_set("p", fetch=False).image is None and len(src.asked) == 4
    await h.close()


async def test_hub_takes_small_copies_of_a_set_and_a_dark_screen_fetches_nothing():
    src = Source([f"p{n}" for n in range(11)])
    h = hub(src, Clock())
    assert h.picture_set("p", fetch=False).image is None
    await settle()
    assert src.asked == []
    h.picture_set("p")
    await settle()
    state = h.picture_set("p")
    assert len(state.earlier) == EARLIER and not state.history and "p0" in [s.photo.id for s in state.earlier]
    assert sorted(src.asked) == sorted(["p0"] + [f"{s.photo.id}#small" for s in state.earlier])
    assert all(max(s.image.size) == 330 for s in state.earlier)
    await h.close()


async def test_hub_many_small_pictures_never_keep_a_current_one_waiting(monkeypatch):
    import ttywall.core.photos as photos

    monkeypatch.setattr(photos, "MAX_STILLS", 3)
    one, two = Source(), Source()
    one.list = [Photo(f"x{n}", taken=1_800_000_000.0 + n) for n in range(6)]
    hub = PhotoHub(lambda sid: {"one": one, "two": two}[sid], autorun=False)
    hub.picture_set("one")
    hub.picture_set("two")
    for _ in range(200):
        if hub.picture_set("two").image is not None:
            break
        await asyncio.sleep(0.005)
    assert hub.picture_set("two").image is not None
    await hub.close()


def test_a_long_credit_is_never_cut(monkeypatch):
    credit = "W" * 60 + " Northfield Harbour Office, CC BY 4.0"
    sc = gfx.make_scene("picture", 1280, 720, fmt="xrgb8888", source="picture", tz="UTC")
    sc.set_data(D.view("custom", credit=credit))
    sc.set_pictures(D.pictures("custom"))
    drawn = words(monkeypatch)
    sc.render(D.NOW)
    assert credit in drawn


def test_the_blurred_surround_is_of_the_cropped_part_only():
    left_red = Image.new("RGB", (400, 400), (250, 0, 0))
    left_red.paste((0, 0, 250), (200, 0, 400, 400))
    photo = Photo("x", taken=D.TAKEN)
    sc = gfx.make_scene("picture", 1280, 720, fmt="xrgb8888", source="picture", tz="UTC", layout="full",
                        background="blur", crop=(50, 0, 50, 100))
    sc.set_data(D.view("custom"))
    sc.set_pictures(PictureState(True, photo, photo, left_red))
    img = sc.render(D.NOW)
    r, _g, b = img.getpixel((20, 300))[:3]
    assert b > 40 and r < 10
