"""The go-to page list (#232): a key opens an overlay with every page of the dashboard; typing digits jumps by number."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.transport.test_keys import Rig
from tests.transport.test_keys_golden import PROFILES, SIZES, check
from ttywall.core import keyboard as K

N = 12


def many(n=N):
    pages = {f"pg{i}": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]} for i in range(1, n + 1)}
    return {"pages": pages, "dashboards": {"main": {"pages": list(pages), "every": 10}}}


def rig(clock, n=N, **kw):
    return Rig(clock, {"mode": "navigate", "hints": "always"}, **many(n), **kw)


@pytest.fixture
def clock():
    return FakeClock(1_800_000_000.0)


def test_key_table_and_reserved():
    assert K.resolve("G", K.PAGE) == "goto"
    assert K.builtin_label("G")  # not bindable as a custom key
    assert K.key_error("G")
    assert K.builtin_label("g") is None  # g stays free for custom keys
    assert K.resolve("enter", K.GOTO) == "goto_go" and K.resolve("5", K.GOTO) == "goto_digit_5"
    assert "G" in K.keys_for(K.NAVIGATE)


def test_hint_only_with_more_than_nine_pages():
    assert any(h[0] == "G" for h in K.hints_for(K.PAGE, K.NAVIGATE, pages=10))
    assert not any(h[0] == "G" for h in K.hints_for(K.PAGE, K.NAVIGATE, pages=9))
    assert "G" in " ".join(k for k, _ in K.key_help(K.NAVIGATE))


def test_open_move_enter_and_esc(clock):
    r = rig(clock)
    r.key("G")
    ov = r.v.keys.overlay
    assert ov.kind == K.GOTO and len(ov.choices) == N and ov.index == 0
    r.key("down", "down", "pgdn")
    assert r.v.keys.overlay.index > 2
    r.key("end")
    assert r.v.keys.overlay.index == N - 1
    r.key("enter")
    assert r.v.keys.overlay is None and r.v.page == "pg12"
    r.key("G")
    assert r.v.keys.overlay.index == N - 1  # starts on the page shown
    r.key("esc")
    assert r.v.keys.overlay is None and r.v.page == "pg12"


def test_two_digits_jump_to_page_12(clock):
    r = rig(clock)
    r.key("G", "1")
    ov = r.v.keys.overlay
    assert ov is not None and ov.index == 0 and ov.typed == "1"  # 10, 11 and 12 start with 1: wait
    r.key("2")
    assert r.v.keys.overlay is None and r.v.page == "pg12"


def test_single_digit_jumps_at_once_when_nothing_continues_it(clock):
    r = rig(clock)
    r.key("G", "5")
    assert r.v.keys.overlay is None and r.v.page == "pg5"


def test_single_digit_jumps_after_the_pause(clock):
    r = rig(clock)
    r.key("G", "1")
    assert r.v.keys.overlay is not None
    clock.advance(1.0)
    r.pass_(0.2)
    assert r.v.keys.overlay is None and r.v.page == "pg1"
    r.key("G", "2")
    assert r.v.page == "pg2"


def test_digit_past_the_last_page_says_so_and_zero_is_refused(clock):
    r = rig(clock)
    r.key("G", "1", "5")
    assert r.v.keys.overlay is not None and "no page 15" in r.screen_text()
    r.key("0")
    assert r.v.keys.overlay is not None and "start at 1" in r.screen_text()


def test_digits_outside_the_list_are_unchanged(clock):
    r = rig(clock)
    r.key("3")
    assert r.v.page == "pg3"
    r.key("9")
    assert r.v.page == "pg9"


def test_typing_highlights_the_match(clock):
    r = rig(clock)
    r.key("G", "1")
    assert r.v.keys.overlay.index == 0
    text = r.screen_text()
    assert "GO TO PAGE" in text and "pg12" in text


def test_list_scrolls_to_keep_the_cursor_visible(clock):
    r = rig(clock, rows=8, cols=40)
    r.key("G", "end")
    assert "pg12" in r.screen_text()
    r.key("home")
    assert "pg1 " in r.screen_text() or "pg1" in r.screen_text()


def test_page_step_moves_by_the_rows_shown(clock):
    r = rig(clock, n=60, rows=24, cols=80)  # a small grid: the overlay is the whole area, 20 rows of pages
    r.key("G", "pgdn")
    assert r.v.keys.overlay.index == 20
    r.key("pgup")
    assert r.v.keys.overlay.index == 0


def test_picture_help_channel_carries_the_list(clock):
    r = rig(clock)
    r.key("G", "down")
    rows = r.reg.keyboard.gfx_help(r.v)
    assert rows and rows[0][0] == "Go to page" and any(k.startswith(">") and t == "pg2" for k, t in rows)


@pytest.mark.parametrize("prof", sorted(PROFILES))
@pytest.mark.parametrize("cols,rows", SIZES)
def test_golden(cols, rows, prof):
    r = Rig(FakeClock(1_800_000_000.0), {"mode": "operate", "hints": "always"}, profile=PROFILES[prof], cols=cols,
            rows=rows, **many())
    r.key("G", "down", "down", "down")
    check(f"goto_{cols}x{rows}_{prof}", r.v.last_grid)


# ---- a chosen key, the hints on pictures (#273) -------------------------------------------------------------------


def test_goto_key_parse_rules():
    assert K.parse_goto_key("d", None) is None and K.parse_goto_key("d", "") is None and K.parse_goto_key("d", "G") is None
    assert K.parse_goto_key("d", "g") == "g" and K.parse_goto_key("d", "F6") == "f6"
    for bad in ("a", "s", "1", "enter", "?", "gg"):
        with pytest.raises(ValueError):
            K.parse_goto_key("d", bad)
    with pytest.raises(ValueError, match="custom key"):
        K.parse_goto_key("d", "g", {"g": object()})
    assert K.goto_text(None) == "G" and K.goto_text("g") == "g  G" and K.goto_text("f6") == "F6  G"


def test_goto_key_config_errors():
    from ttywall.config import ConfigError, build_config

    with pytest.raises(ConfigError, match="goto_key"):
        build_config({"pages": {"a": {"boxes": []}}, "dashboards": {"m": {"pages": ["a"], "goto_key": "a"}}})
    with pytest.raises(ConfigError, match="goto_key"):
        build_config({"pages": {"a": {"boxes": []}}, "displays": {"d": {"keyboard": {"goto_key": "m"}}}})


def test_dashboard_goto_key_opens_the_list(clock):
    d = many()
    d["dashboards"]["main"]["goto_key"] = "g"
    r = Rig(clock, {"mode": "navigate", "hints": "always"}, **d)
    assert "g" in r.v.sent_keys and "G" in r.v.sent_keys
    r.key("g")
    assert r.v.keys.overlay is not None and r.v.keys.overlay.kind == K.GOTO
    r.key("esc", "G")
    assert r.v.keys.overlay is not None  # G still works
    r.key("esc")
    assert "g" in r.screen_text()  # the hint bar names the chosen key


def test_display_goto_key_wins_and_beats_a_custom_key(clock):
    d = many()
    d["dashboards"]["main"]["goto_key"] = "g"
    d["dashboards"]["main"]["keys"] = {"h": "pg3"}
    r = Rig(clock, {"mode": "navigate", "hints": "always", "goto_key": "h"}, **d)
    r.key("h")
    assert r.v.keys.overlay is not None and r.v.keys.overlay.kind == K.GOTO and r.v.page != "pg3"
    r.key("esc", "g")
    assert r.v.keys.overlay is None  # the dashboard's g is shadowed by the display's h


def test_display_custom_key_beats_the_dashboards_goto_key(clock):
    d = many()
    d["dashboards"]["main"]["goto_key"] = "g"
    r = Rig(clock, {"mode": "navigate", "hints": "always", "keys": {"g": "pg3"}}, **d)
    r.key("g")
    assert r.v.keys.overlay is None and r.v.page == "pg3"  # the display's own binding wins per key
    r.key("G")
    assert r.v.keys.overlay is not None and r.v.keys.overlay.kind == K.GOTO


def test_goto_key_in_hints_and_help():
    assert any(h[0] == "g" for h in K.hints_for(K.PAGE, K.NAVIGATE, pages=10, goto_key="g"))
    assert any(k == "g  G" for k, _ in K.key_help(K.NAVIGATE, goto_key="g"))
    for kw in ({}, {"radar": False}, {"clock": True}):
        assert any(k == "F6  G" for k, _ in K.gfx_key_help(K.NAVIGATE, goto_key="f6", **kw))


def test_picture_hint_bars_show_pages_with_more_than_nine():
    for fn in (K.picture_hints, K.clock_hints):
        assert any(h[0] == "G" for h in fn(K.NAVIGATE, pages=10))
        assert not any(h[0] == "G" for h in fn(K.NAVIGATE, pages=9))
        assert any(h[0] == "g" for h in fn(K.NAVIGATE, pages=10, goto_key="g"))
    assert any(h[0] == "G" for h in K.picture_hints(K.NAVIGATE, "full", pages=12))
    # the radar bar outside control
    assert any(h[0] == "G" for h in K.hints_for(K.PAGE, K.NAVIGATE, pages=10, graphics=True))
    assert not any(h[0] == "G" for h in K.hints_for(K.PAGE, K.NAVIGATE, pages=9, graphics=True))
