"""The museum page (#816) from synthetic data: the two layouts, its states, the caption that belongs to the picture on
the screen, and a picture that is scaled once."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.render.gfx import museum_data as D  # noqa: E402
from tests.render.gfx.test_picture_scene import words  # noqa: E402
from ttywall.core.pagescenes import normalise, text_boxes  # noqa: E402
from ttywall.core.photos import PictureState  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugins.base import Photo  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx.museum import place  # noqa: E402


def scene(view, pictures, size=(1920, 1080), **options):
    sc = gfx.make_scene("museum", *size, fmt="xrgb8888", source="museum", **options)
    sc.set_data(view)
    sc.set_pictures(pictures)
    return sc


def test_options_and_text_version():
    o = normalise({"scene": "museum", "source": "art"})
    assert o["fit"] == "fit" and o["alerts"] is True
    assert [b["widget"] for b in text_boxes({"scene": "museum", "source": "art"})] == ["art.label"]
    for bad in ({}, {"source": "a", "fit": "contain"}, {"source": "a", "hour_format": "13h"}):
        with pytest.raises(ValueError):
            normalise({"scene": "museum", **bad})


def test_the_picture_is_never_cropped_and_stays_clear_of_the_words():
    assert place(1320, 880, "fit") == (True, 300, 38, 1320, 880)
    assert place(690, 920, "fit") == (False, 300, 62, 690, 920)
    for iw, ih in ((3000, 1000), (1300, 1000), (1200, 1000), (1000, 1000), (300, 1000), (100, 90)):
        wide, x, y, w, h = place(iw, ih, "fit")
        assert w / h == pytest.approx(iw / ih)
        assert x - 26 >= 0 and y - 26 >= 0 and y + h + 26 <= (945 if wide else 1010)
        assert x + w + 26 <= (1920 if wide else 1094)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1920)])
@pytest.mark.parametrize("upright", [False, True])
def test_the_page(monkeypatch, size, upright):
    seen = words(monkeypatch)
    sc = scene(D.view(upright), D.pictures(upright), size)
    img = sc.render(D.NOW)
    text = " | ".join(seen)
    title = "Composition" if upright else "Evening over the Mill Pond"
    assert title in text and ("Ilse Korvanen" if upright else "Edmond Vauclair") in text
    assert "14:27" in seen and "all well" in seen and "next picture at 15:00" in text
    assert "Picture and data: Example Museum of Art, Open Access (CC0)" in text and "NO ALARMS" not in text.upper()
    assert img.size == size
    sc.render(D.NOW + 61)
    assert sc.scalings == 1                              # a new minute scales nothing again


def test_the_picture_is_on_the_page():
    img = scene(D.view(), D.pictures()).render(D.NOW)
    want = D.painting().resize((1320, 880), Image.Resampling.LANCZOS, reducing_gap=3.0)
    assert img.getpixel((960, 478)) == want.getpixel((660, 440))


def test_open_problems_replace_all_well(monkeypatch):
    seen = words(monkeypatch)
    sc = scene(D.view(), D.pictures())
    sc.set_alert(1, 2, unknown=0)
    sc.render(D.NOW)
    assert "all well" not in seen and "1 CRITICAL" in seen and "2 WARNING" in seen


def test_a_new_problem_takes_all_well_away_at_once(monkeypatch):
    sc = scene(D.view(), D.pictures())
    sc.render(D.NOW)
    seen = words(monkeypatch)
    sc.set_alert(1, 0)
    sc.set_data(D.view())                                # as at every pass; the minute is still the same
    sc.render(D.NOW + 1)
    assert "1 CRITICAL" in seen and "all well" not in seen and sc.scalings == 1


def test_the_words_below_a_work_make_room_for_the_pills(monkeypatch):
    seen = words(monkeypatch)
    sc = scene(D.view(state=SourceState.FAILED), D.pictures())
    sc.set_alert(3, 2, unknown=1)
    sc.render(D.NOW)
    about = next(s for s in seen if s.startswith("Edmond Vauclair"))
    assert about.endswith("…") and "3 CRITICAL" in seen and "Evening over the Mill Pond" in seen


def test_a_failed_source_keeps_the_picture_and_says_since_when(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view(state=SourceState.FAILED), D.pictures()).render(D.NOW)
    text = " | ".join(seen)
    assert "Evening over the Mill Pond" in text and "not updated since 14:02" in seen and "next picture" not in text


@pytest.mark.parametrize("view,pictures,words_", [
    (None, None, "Source not found"),
    (D.view(state=SourceState.FAILED), D.pictures(image=False), "The picture cannot be read"),
    (D.view(), D.pictures(image=False, error="http"), "The picture cannot be read"),
    (D.view(), PictureState(True), "Waiting for a work")])
def test_no_picture(monkeypatch, view, pictures, words_):
    seen = words(monkeypatch)
    scene(view, pictures).render(D.NOW)
    assert words_ in seen and "Edmond Vauclair" not in " | ".join(seen)


def test_the_caption_belongs_to_the_picture_on_the_screen(monkeypatch):
    """The source is already at the next work while its picture is fetched: the old one keeps its own words."""
    sc = scene(D.view(), D.pictures())
    sc.render(D.NOW)
    seen = words(monkeypatch)
    sc.set_data(D.view(work="w2", title="The Next Work", artist="Somebody Else"))
    sc.render(D.NOW + 1)
    sc.render(D.NOW + 61)
    text = " | ".join(seen)
    assert "Evening over the Mill Pond" in text and "The Next Work" not in text
    seen.clear()
    new = Photo("w2")
    sc.set_pictures(PictureState(True, new, new, D.painting(True)))
    sc.render(D.NOW + 62)
    assert "The Next Work" in " | ".join(seen)


def test_too_small():
    assert scene(D.view(), D.pictures(), (320, 200)).render(D.NOW).size == (320, 200)
