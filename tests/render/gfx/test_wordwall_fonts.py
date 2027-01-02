"""Font files of the user for the word wall (#984): which files are read, broken ones, and mixed words drawn run by
run. The font is made by ``tinyfont``: no CJK font in the repository."""
from __future__ import annotations

import logging
import os

import pytest

from tests.render.gfx import tinyfont
from tests.render.gfx import wordwall_data as D

pytest.importorskip("PIL")

from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx import userfonts as U  # noqa: E402
from ttywall.render.gfx import wordwall as S  # noqa: E402

CJK = "海水山日本語안녕。"


@pytest.fixture(autouse=True)
def fonts(tmp_path):
    folder = tmp_path / "fonts"
    folder.mkdir()
    yield folder
    U.configure(())


def load(folder):
    U.configure([folder])
    return U.refresh(wait=True)


def test_without_a_font_file_nothing_changes(fonts):
    assert load(fonts).files == () and not S.shows("海")
    assert load(fonts.parent / "missing").files == ()


def test_a_font_file_gives_the_missing_letters(fonts):
    (fonts / "tiny.ttf").write_bytes(tinyfont.build(CJK))
    (fonts / "readme.txt").write_text("not a font")
    got = load(fonts)
    assert [os.path.basename(f) for f in got.files] == ["tiny.ttf"] and not got.problems
    assert S.shows("海") and S.shows("日本語 (Nihongo)。") and S.shows("안녕")
    assert not S.shows("龍")                                      # this file has no such letter
    assert not S.shows("שלום") and not S.shows("مرحبا")           # right to left stays out


def test_scripts_that_need_shaping_stay_out(fonts):
    (fonts / "tiny.ttf").write_bytes(tinyfont.build("नमते"))
    load(fonts)
    assert U.font_for("न") is None and not S.shows("नमते")


def test_broken_big_and_too_many_files(fonts, monkeypatch, caplog):
    (fonts / "broken.ttf").write_bytes(b"\0\1\0\0 not a font at all")
    (fonts / "cut.otf").write_bytes(tinyfont.build(CJK)[:60])
    (fonts / "huge.ttc").write_bytes(b"x" * 5000)
    for i in range(3):
        (fonts / f"ok{i}.ttf").write_bytes(tinyfont.build(CJK))
    monkeypatch.setattr(U, "MAX_BYTES", 4000)
    monkeypatch.setattr(U, "MAX_FILES", 2)
    with caplog.at_level(logging.WARNING):
        got = load(fonts)
        U.refresh(wait=True)
    assert [os.path.basename(f) for f in got.files] == ["ok0.ttf", "ok1.ttf"]
    why = dict(got.problems)
    assert set(why) == {"broken.ttf", "cut.otf", "huge.ttc", "ok2.ttf"}
    assert "larger" in why["huge.ttc"] and "only 2" in why["ok2.ttf"] and why["broken.ttf"]
    assert caplog.text.count("broken.ttf") == 1                   # said once


def test_a_file_that_hangs_or_kills_freetype_is_refused(fonts, monkeypatch):
    (fonts / "bad.ttf").write_bytes(b"x")
    monkeypatch.setattr(U, "_PROBE", "import os, signal; os.kill(os.getpid(), signal.SIGSEGV)")
    assert "opening it failed" in dict(load(fonts).problems)["bad.ttf"]
    monkeypatch.setattr(U, "_PROBE", "import time; time.sleep(30)")
    monkeypatch.setattr(U, "PROBE_TIMEOUT", 0.5)
    assert "more than" in dict(load(fonts).problems)["bad.ttf"]


def test_a_link_out_of_the_folder_is_not_read(fonts):
    outside = fonts.parent / "outside.ttf"
    outside.write_bytes(tinyfont.build(CJK))
    (fonts / "link.ttf").symlink_to(outside)
    got = load(fonts)
    assert got.files == () and got.problems == ()


def test_bold_text_takes_the_bold_file(fonts):
    for name in ("a-Bold.ttf", "b-Regular.ttf"):
        (fonts / name).write_bytes(tinyfont.build(CJK))
    load(fonts)
    assert U.font_for("海", bold=True).endswith("a-Bold.ttf")
    assert U.font_for("海").endswith("b-Regular.ttf")


def test_mixed_words_are_drawn_run_by_run(fonts):
    (fonts / "tiny.ttf").write_bytes(tinyfont.build(CJK))
    load(fonts)
    c = S.FontC(scale=0.5)
    runs = c._runs("Tokyo 日本 é", 40, False)
    assert [t for t, _ in runs] == ["Tokyo ", "日本", " é"]
    assert c._runs("θάλασσα", 40, False) is None
    assert c.tw("ab海", 40) == pytest.approx(c.tw("ab", 40) + c.tw("海", 40))
    assert c.text(960, 500, "ab海", 40, (255, 255, 255), anchor="ms") == pytest.approx(c.tw("ab海", 40))
    assert c.img.getbbox() is not None
    top, foot = c.bbox("g海", 40)
    assert top < 0 < foot


def test_japanese_wraps_between_letters():
    s = "日本語日本語。 hello world"
    assert [p for _, p in S._pieces(s)] == ["日", "本", "語", "日", "本", "語。", "hello", "world"]
    assert [p for _, p in S._pieces("안녕 하세요")] == ["안녕", "하세요"]
    c = S.FontC(scale=0.5)
    lines = S._wrap(c, "日本語日本語日本語", 40, c.tw("日本語日", 40))
    assert len(lines) > 1 and "".join(lines) == "日本語日本語日本語"


def test_the_page_draws_the_word_and_follows_the_folder(fonts, monkeypatch):
    said: list[str] = []
    real = S.FontC.text

    def text(self, x, y, s, *a, **kw):
        said.append(s)
        return real(self, x, y, s, *a, **kw)

    monkeypatch.setattr(S.FontC, "text", text)
    monkeypatch.setattr(U, "CHECK_EVERY", 0.0)
    U.configure([fonts])
    sc = gfx.make_scene("wordwall", 960, 540, fmt="xrgb8888", source="words")
    view, now, _ = D.case("cjk")
    sc.set_data(view)
    sc.render(now)
    assert any("cannot show the word" in s for s in said) and "海" not in said
    (fonts / "tiny.ttf").write_bytes(tinyfont.build(CJK))
    U.refresh(wait=True)
    said.clear()
    sc.render(now + 1)
    assert "海" in said and not any("cannot show the word" in s for s in said)
    assert any("your own font file" in s for s in said)
    (fonts / "tiny.ttf").unlink()
    U.refresh(wait=True)
    said.clear()
    sc.render(now + 2)
    assert "海" not in said
