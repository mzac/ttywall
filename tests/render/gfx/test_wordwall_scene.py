"""The word wall scene (#828): every state draws, long words shrink before they are cut, missing letters become the
reading, and only what changed is redrawn."""
from __future__ import annotations

import pytest

from tests.render.gfx import wordwall_data as D
from ttywall.core import pagescenes
from ttywall.render import gfx

pytest.importorskip("PIL")

from ttywall.render.gfx import wordwall as S  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402


def scene(**options):
    return gfx.make_scene("wordwall", 960, 540, fmt="xrgb8888", **options)


def drawn(monkeypatch, name: str) -> list[str]:
    """Every text of one picture."""
    said: list[str] = []
    real = wx.C.text

    def text(self, x, y, s, *a, **kw):
        said.append(s)
        return real(self, x, y, s, *a, **kw)

    monkeypatch.setattr(wx.C, "text", text)
    D.picture(name, 960, 540)
    return said


def test_options_and_the_text_version():
    o = pagescenes.normalise({"scene": "wordwall", "source": "words", "title": " Greek  words "})
    assert o == {"source": "words", "title": "Greek words", "tz": "UTC", "hour_format": "inherit", "alerts": True}
    for bad in ({}, {"source": "words", "hour_format": "13h"}, {"source": "words", "title": "x" * 41}):
        with pytest.raises(ValueError):
            pagescenes.normalise({"scene": "wordwall", **bad})
    assert [b["widget"] for b in pagescenes.text_boxes({"scene": "wordwall", "source": "words"})] == ["words.card"]


def test_glyphs_of_the_bundled_fonts():
    for ok in ("θάλασσα", "Привет", "ačiū Việt ngữ", "Բարև", "გამარჯობა"):
        assert S.shows(ok), ok
    for no in ("海", "안녕", "नमस्ते", "שלום", "مرحبا"):
        assert not S.shows(no), no


@pytest.mark.parametrize("name", ["long", "phrase"])
def test_long_words_shrink_before_they_are_cut(monkeypatch, name):
    said = " ".join(drawn(monkeypatch, name))
    for word in (D.LONG[0][0],) if name == "long" else D.PHRASE[0][0].split():
        assert word in said


def test_a_word_the_fonts_cannot_show(monkeypatch):
    said = drawn(monkeypatch, "cjk")
    assert "umi" in said and not any("海" in s for s in said)
    assert any("cannot show the word" in s for s in said)


def test_the_meaning_is_held_back(monkeypatch):
    said = drawn(monkeypatch, "guess")
    assert "sea" not in said and "The sea is calm today." not in said


def test_the_clock_is_in_the_time_zone_of_the_page(monkeypatch):
    said: list[str] = []
    monkeypatch.setattr(S.P, "header", lambda c, title, clock, *a, **kw: said.append(clock))
    sc = scene(source="words", tz="Asia/Tokyo")
    sc.set_data(D.view())                                   # the source's own zone, for its days, is UTC
    sc.render(D.NOW)
    assert said and said[0].startswith("18:12")


def test_only_what_changed_is_drawn_again():
    sc = scene(source="words")
    sc.set_data(D.view())
    sc.render(D.NOW)
    sc.render(D.NOW + 10)
    assert sc.drawn["card"] == 1 and sc.drawn["sentence"] == 1 and sc.drawn["recent"] == 1 and sc.drawn["bar"] == 2


def test_every_state_draws_without_a_failed_part(caplog):
    for name in ("", "long", "phrase", "cjk", "guess", "sequence", "bare", "stale", "empty", "crit"):
        view, now, alert = D.case(name)
        for size in ((960, 540), (1280, 720)):
            sc = gfx.make_scene("wordwall", *size, fmt="xrgb8888", source="words")
            sc.set_data(view)
            sc.set_alert(*alert)
            sc.render(now)
    sc = scene()
    sc.set_data(None)
    sc.render(D.NOW)
    assert "failed" not in caplog.text
