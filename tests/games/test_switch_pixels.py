"""#604: the per-display ``games`` switch, and the games as pixels on graphics displays."""
from __future__ import annotations

import pytest

from tests.games.test_snake import goto_snake, grig
from tests.transport.test_keys import Rig
from ttywall.config import ConfigError, build_config
from ttywall.core.games.maze import Maze
from ttywall.core.games.paddle import Paddle
from ttywall.core.games.snake import RUNNING, Snake
from ttywall.render.gamewidget import GamePixels

PAGES = {"p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
         "snake": {"title": "Snake", "game": {"name": "snake"}}}


def displays(**d1):
    return build_config({"pages": PAGES, "dashboards": {"main": {"pages": ["p1", "snake"]}},
                         "displays": {"d1": d1}})


# ---- the switch ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("over", [{}, {"pages": ["p1", "snake"]}, {"dashboard": "main"}])
@pytest.mark.parametrize("on", ["on", True])
def test_on_lets_game_pages_in(over, on):
    assert displays(games=on, **over).page_names_for("d1") == ["p1", "snake"]


@pytest.mark.parametrize("over", [{}, {"pages": ["p1", "snake"]}, {"dashboard": "main"}])
def test_the_default_is_off_also_for_a_display_without_an_entry(over):
    c = displays(**over)
    assert c.page_names_for("d1") == ["p1"] and c.page_names_for("other") == ["p1"]


@pytest.mark.parametrize("off", ["off", False])
@pytest.mark.parametrize("over", [{}, {"pages": ["p1", "snake"]}, {"dashboard": "main"}])
def test_off_leaves_game_pages_out(over, off):
    assert displays(games=off, **over).page_names_for("d1") == ["p1"]


def test_a_display_with_only_games_keeps_the_page_and_a_bad_value_is_refused():
    assert displays(games="off", pages=["snake"]).page_names_for("d1") == ["snake"]
    with pytest.raises(ConfigError):
        displays(games="maybe")


def offrig(clock, only=False):
    r = grig(clock)
    cfg = r.config
    over = {"pages": dict(cfg.pages), "dashboards": {"main": {"pages": ["snake"] if only else ["p1", "snake", "p3"], "every": 10}},
            "displays": {"d1": {"games": "off", "dashboard": "main"}}}
    return r, build_config(over)


def test_switching_off_moves_a_running_game_off_the_display(clock):
    r, off = offrig(clock)
    goto_snake(r)
    r.key("space")
    assert r.v.keys.game.engine.state == RUNNING
    r.reg.reconfigure(off)
    r.pass_()
    assert r.v.page == "p1" and r.reg.keyboard.game_due(clock()) is None
    assert not r.reg.command_page("d1", "snake")
    assert "snake" not in r.reg.rotation_pages(r.v)


def test_a_display_with_nothing_but_a_game_says_games_are_off(clock):
    r, off = offrig(clock, only=True)
    goto_snake(r)
    r.reg.reconfigure(off)
    r.pass_()
    assert r.v.page == "snake" and "Games are switched off on this display" in r.screen_text()
    r.key("space")
    r.pass_()
    assert r.v.keys.game is None


# ---- pixels ----------------------------------------------------------------------------------------------------


def _draw(engine, name, cells=None, cw=8, ch=16, why=""):
    pytest.importorskip("PIL")
    from ttywall.plugins.base import PixelEnv

    inner = cells or ((engine.w - 2) * 2, engine.h - 2) if name == "maze" else cells or (engine.w * 2, engine.h)
    return GamePixels(name, engine.frame(why), inner).render_pixels(None, PixelEnv(), inner[0] * cw, inner[1] * ch, 0.0)


@pytest.mark.parametrize("name,make", [("snake", lambda: Snake(30, 20, seed=3)), ("paddle", lambda: Paddle(30, 20, seed=3)),
                                       ("maze", lambda: Maze(30, 20, seed=3))])
def test_pictures_in_every_state_and_a_step_changes_little(name, make):
    pytest.importorskip("PIL")
    from ttywall.render.gfx.truecolour import dirty_rects_tol

    eng = make()
    ready = _draw(eng, name)
    eng.start()
    before = _draw(eng, name)
    assert before.tobytes() != ready.tobytes()                 # the start words are gone
    if name == "maze":
        eng.key("right")
        eng.key("down")
    for _ in range(12):                                        # past the ball's rest after a serve
        eng.tick()
    before = _draw(eng, name)
    eng.tick()
    after = _draw(eng, name)
    changed = sum(w * h for _x, _y, w, h in dirty_rects_tol(before, after, 0))
    assert 0 < changed < after.width * after.height * 0.08
    eng.toggle_pause()
    assert _draw(eng, name, why="problem").tobytes() != after.tobytes()


def test_small_fields_draw():
    for eng, name in ((Snake(6, 4), "snake"), (Paddle(12, 4), "paddle"), (Maze(9, 5), "maze")):
        assert _draw(eng, name, cw=6, ch=12).width > 0


@pytest.mark.parametrize("rows,cw,ch", [(4, 5, 10), (4, 8, 16), (6, 8, 16)])
def test_the_words_stay_inside_a_low_field(rows, cw, ch):
    img = _draw(Snake(19, rows, seed=3), "snake", cw=cw, ch=ch)
    rim = [img.getpixel((x, y)) for y in (img.height - 2, img.height - 3) for x in range(img.width // 4, img.width * 3 // 4)]
    assert len(set(rim)) == 1                                  # only the panel at the bottom, no cut letters


# ---- on a graphics display -------------------------------------------------------------------------------------


def test_text_display_keeps_the_text_field(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space")
    assert "@@" in r.screen_text()
