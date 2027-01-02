"""wordwall plugin (#828): the list and its import, the three orders (``spaced`` over several days), what a console can
show, the memory of the cards shown and the card widget. An invented Greek list; nothing is fetched and the source
raises no problems, so there is none that appears or clears."""
from __future__ import annotations

import logging
from datetime import date, timedelta

import jsonschema
import pytest

from tests.plugins.harness import Harness, check_golden, render
from tests.render.gfx import wordwall_data as D
from ttywall.core import boards as B
from ttywall.core.state import SourceState
from ttywall.plugins.base import validate_options
from ttywall.plugins.wordwall import CardWidget, WordWallPlugin, board_def
from ttywall.render import wordwallmodel as M
from ttywall.render.term import LINUX_BLOCKS, XTERM

TODAY = date(2026, 11, 9)


@pytest.fixture(autouse=True)
def engine():
    B.install(None)
    yield
    B.install(None)


def text(view, w=80, h=20, profile=LINUX_BLOCKS):
    return render(CardWidget(), view, w, h, profile).split("--- fg")[0]


def test_options():
    jsonschema.Draft202012Validator.check_schema(WordWallPlugin.config_schema)
    validate_options(WordWallPlugin, {"id": "w", "type": "wordwall", **D.CONFIG, "credit": "Sentences: Tatoeba"})
    for bad in ({"order": "alphabet"}, {"change_seconds": 1}, {"new_per_day": 0}, {"list": "x"}):
        with pytest.raises(Exception):
            validate_options(WordWallPlugin, {"id": "w", "type": "wordwall", **bad})


def test_import_with_a_preview_and_a_header_of_fewer_columns():
    eng = B.BoardEngine()
    eng.configure("w", [board_def("w", "UTC")])
    csv = ("word,reading,meaning,example,translation\n"
           "θάλασσα,thálassa /ˈθalasa/,sea,Η θάλασσα είναι ήρεμη.,The sea is calm.\n"
           "海,umi,sea\n"
           "ψωμί,psomí,bread\n")
    out = eng.import_rows("w/words", "cards", csv, dry_run=True, by="t", origin="t")
    assert out["read"] == 3 and "header" in " ".join(out["notes"])
    assert eng.value(eng.get("w/words"), eng.get("w/words").field_def("cards")) == []
    eng.import_rows("w/words", "cards", csv, dry_run=False, by="t", origin="t")
    cards = M.cards_of(eng.value(eng.get("w/words"), eng.get("w/words").field_def("cards")))
    assert [c.word for c in cards] == ["θάλασσα", "海", "ψωμί"]          # wide letters are kept as typed
    assert cards[0].public()["sound"] == "/ˈθalasa/" and cards[0].public()["reading"] == "thálassa"


def test_cards_of_skips_rows_without_a_word_and_doubles():
    rows = [["", "x", "y"], ["a", "", "one"], ["a", "", "one"], ["a", "", "two"]]
    assert [c.meaning for c in M.cards_of(rows)] == ["one", "two"]


def test_spaced_over_several_days():
    cards = [M.Card(f"word{i}", meaning=str(i)) for i in range(20)]
    keys = [c.key for c in cards]
    m: dict = {}
    days = []
    for d in range(5):
        m = M.roll(m, cards, TODAY + timedelta(days=d), 6)
        assert M.roll(m, cards, TODAY + timedelta(days=d), 6) == m       # the same day: nothing changes
        days.append(m)
    assert days[0]["new"] == keys[0:6] and days[0]["back"] == []
    assert days[1]["new"] == keys[6:12] and days[1]["back"] == keys[0:6]
    assert days[2]["new"] == keys[12:18] and days[2]["back"] == keys[6:12]
    assert days[3]["new"] == keys[18:20] + keys[0:4] and days[3]["back"] == keys[12:18]    # round again
    assert days[4]["back"] == days[3]["new"] and not set(days[4]["new"]) & set(days[4]["back"])
    assert len(days[4]["seen"]) == 20
    play = M.playlist(days[2], TODAY + timedelta(days=2))
    focus = set(days[2]["new"]) | set(days[2]["back"])
    older = [k for k in play if k not in focus]
    assert all(play.count(k) == 2 for k in focus) and older and all(play.count(k) == 1 for k in older)
    # with more old cards than places, they take their turn from day to day
    long = [M.Card(f"long{i}") for i in range(60)]
    m = {}
    for d in range(5):
        m = M.roll(m, long, TODAY + timedelta(days=d), 6)
    rest = [k for k in m["seen"] if k not in m["new"] + m["back"]]
    one = [k for k in M.playlist(m, TODAY) if k in rest]
    two = [k for k in M.playlist(m, TODAY + timedelta(days=1)) if k in rest]
    assert len(one) == len(two) == 6 and not set(one) & set(two)


def test_spaced_after_a_pause_and_a_changed_list():
    cards = [M.Card(f"word{i}") for i in range(10)]
    m = M.roll({}, cards, TODAY, 3)
    later = M.roll(m, cards, TODAY + timedelta(days=9), 3)
    assert later["back"] == m["new"] and later["last"] == TODAY.isoformat()
    head, _ = M.recent({c.key: c for c in cards}, "spaced", [], 0, later, TODAY + timedelta(days=9))
    assert head == "Back from last time" and M.tag_of(m["new"][0], later, TODAY + timedelta(days=9)) == "last"
    shorter = M.roll(later, cards[5:], TODAY + timedelta(days=9), 3)
    assert set(shorter["new"] + shorter["back"] + shorter["seen"]) <= {c.key for c in cards[5:]}
    assert len(shorter["new"]) == 3                                       # topped up the same day
    empty_day = M.roll(M.roll({}, [], TODAY, 3), cards, TODAY, 3)          # the list arrives during the day
    assert len(empty_day["new"]) == 3


def test_sequence_and_random():
    cards = [M.Card(f"word{i}") for i in range(7)]
    keys = [c.key for c in cards]
    a = M.sequence(cards, "sequence", {}, TODAY, 3)
    b = M.sequence(cards, "sequence", {}, TODAY + timedelta(days=1), 3)
    assert b[0] == a[3] and sorted(a) == sorted(keys)                     # today goes on where yesterday stopped
    r = M.sequence(cards, "random", {}, TODAY, 3)
    assert r == M.sequence(cards, "random", {}, TODAY, 3) and sorted(r) == sorted(keys)
    assert r != M.sequence(cards, "random", {}, TODAY + timedelta(days=1), 3)


def test_what_a_console_shows():
    for ok in ("thálassa", "θάλασσα", "Привет", "Łódź"):
        assert M.console_shows(ok, "linux") and M.console_shows(ok, "linux-blocks") and M.console_shows(ok, "xterm"), ok
    for no in ("海", "안녕", "שלום", "مرحبا"):
        assert not M.console_shows(no, "linux") and not M.console_shows(no, "xterm"), no
    assert not M.console_shows("გამარჯობა", "linux") and M.console_shows("გამარჯობა", "xterm")


def test_the_widget_falls_back_to_the_reading():
    view, _, _ = D.case("cjk")
    for profile in (LINUX_BLOCKS, XTERM):
        shown = text(view, 60, 8, profile)              # small: the reading is not in block letters
        assert "umi" in shown and "海" not in shown and "cannot show the word" in shown and "sea" in shown


def test_the_widget_keeps_the_meaning_back():
    view, _, _ = D.case("guess")
    shown = text(view)
    assert "thálassa" in shown and "· · ·" in shown and "The sea is calm" not in shown and " sea" not in shown


def test_the_panel_does_not_give_the_meaning_away():
    """A card that is back is in the panel of the cards that are back: its meaning waits there as well."""
    for after, meaning in ((3600, "· · ·"), (0, "bread")):
        f = D.view(card="ψωμί", config={"meaning_after": after}).facts
        assert f["card"]["word"] == "ψωμί" and f["card"]["tag"] == "back"
        assert {r["word"]: r["meaning"] for r in f["recent"]}["ψωμί"] == meaning
        assert {r["word"]: r["meaning"] for r in f["recent"]}["νερό"] == "water"


def test_a_reading_no_text_display_can_show():
    for reading in ("", "うみ"):
        shown = text(D.view(rows=[["海", reading, "sea"]], card="海"), 60, 8)
        assert "(no reading to show)" in shown and "?" not in shown and "sea" in shown


def test_show_options_and_credit():
    v = D.view(config={"show_reading": False, "show_example": False, "credit": "Sentences: Tatoeba, CC BY 2.0 FR"})
    shown = text(v)
    assert "thálassa" not in shown and "/ˈθalasa/" not in shown and "ήρεμη" not in shown
    assert "Tatoeba" in shown and v.facts["credit_required"] is True


def test_the_facts_of_the_mockup():
    f = D.view().facts
    assert (f["total"], f["new_today"], f["back_count"], f["card"]["tag"]) == (12, 6, 6, "new")
    assert f["recent_title"] == "Back from yesterday" and [r["word"] for r in f["recent"]][:2] == ["ψωμί", "νερό"]


def test_the_memory_is_kept_without_an_undo_step():
    saved: list = []
    eng = B.BoardEngine(lambda: D.NOW, save=saved.append)
    d = board_def("w", "UTC")
    eng.configure("w", [d])
    eng.command("w/words", "set", "cards", D.ROWS, by="t", origin="t")
    WordWallPlugin().snapshot(eng, d, D.CONFIG, D.NOW)
    assert eng.row(d)["undo"] == 1 and "m" not in eng.row(d)
    again = B.BoardEngine(lambda: D.NOW, state=saved[-1])
    assert again.memory(d)["new"] == eng.memory(d)["new"]


def test_the_memory_alone_is_saved_too():
    saved: list = []
    eng = B.BoardEngine(save=saved.append)
    d = board_def("w", "UTC")
    eng.configure("w", [d])
    eng.remember(d, {"day": "2026-11-09"})
    assert saved[-1]["w/words"]["m"] == {"day": "2026-11-09"}


async def test_run_changes_the_card_and_reveals_the_meaning():
    clock = [D.NOW]
    B.install(B.BoardEngine(lambda: clock[0]))
    h = Harness(WordWallPlugin(now=lambda: clock[0]), {"change_seconds": 60, "meaning_after": 20}, interval=0.05)
    h.start()
    await h.until(lambda: h.snaps)
    assert h.last.facts["card"] is None and not h.last.items
    assert "no words yet" in await h.plugin.test(h.ctx)
    B.engine().command("t1/words", "set", "cards", D.ROWS, by="t", origin="t")
    await h.until(lambda: h.last.facts["card"])
    first = h.last.facts["card"]["word"]
    assert h.last.facts["revealed"] is False
    clock[0] += 25
    await h.until(lambda: h.last.facts["revealed"])
    clock[0] += 40
    await h.until(lambda: h.last.facts["card"]["word"] != first)
    assert "12 card(s)" in await h.plugin.test(h.ctx)
    await h.stop()


async def test_no_server_no_credentials_and_nothing_of_the_list_in_the_log(caplog):
    """There is no server, so nothing can be unreachable or answer ``auth_failed``: any use of HTTP is a violation. A
    malformed stored list (from a damaged state) reads as empty, and the words never reach the log (no leak)."""
    caplog.set_level(logging.DEBUG, "ttywall")
    violations: list = []
    B.install(B.BoardEngine(lambda: D.NOW, state={"t1/words": {"v": {"cards": "not a list"}, "m": {"seen": 7}}}))
    h = Harness(WordWallPlugin(now=lambda: D.NOW), {}, interval=0.05)
    h.sessions = None
    h.ctx.http = lambda *a, **kw: violations.append(a)
    h.start()
    await h.until(lambda: h.snaps)
    assert h.last.facts["card"] is None
    B.engine().command("t1/words", "set", "cards", [["marker-word", "", "marker-meaning"]], by="t", origin="t")
    await h.until(lambda: h.last.facts["card"])
    h.task.cancel()
    assert violations == [] and "marker" not in caplog.text
    assert SourceState.AUTH_FAILED not in [s for s, _ in h.statuses]


def test_a_damaged_memory_starts_again():
    cards = [M.Card("a"), M.Card("b")]
    m = M.roll({"day": 5, "new": "x", "back": [1, None], "seen": {"a": 1}}, cards, TODAY, 6)
    assert m["new"] == [c.key for c in cards] and m["back"] == []


def test_golden():
    check_golden("wordwall_card", CardWidget(), D.view())
    check_golden("wordwall_latin", CardWidget(), D.view(rows=[["harbour", "", "a safe place for ships",
                 "The boats are in the harbour.", "", "noun"]], card="harbour"))


async def test_the_test_names_the_font_files(tmp_path):
    pytest.importorskip("PIL")
    from tests.render.gfx import tinyfont
    from ttywall.render.gfx import userfonts
    from ttywall.plugins._wordwall_fonts import picture_page

    try:
        userfonts.configure([tmp_path])
        assert "1 of the words" in picture_page(["海", "sea"]) and "fonts folder" in picture_page(["海"])
        (tmp_path / "broken.ttf").write_bytes(b"nothing")
        assert "broken.ttf is not used" in picture_page(["海"])
        (tmp_path / "tiny.ttf").write_bytes(tinyfont.build("海"))
        said = picture_page(["海"])
        assert "in use: tiny.ttf" in said and "words show in their reading" not in said
    finally:
        userfonts.configure(())
