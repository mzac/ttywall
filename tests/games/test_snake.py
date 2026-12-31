"""Games on a display, part 1: snake (#604). Engine, config, keys, drawing, ticks."""
from __future__ import annotations

import pytest

from ttywall.config import ConfigError
from ttywall.core import games
from ttywall.core import keyboard as K
from ttywall.core.games.snake import OVER, PAUSED, READY, RUNNING, Snake
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.render.cells import Grid
from ttywall.render.term import LINUX, XTERM
from ttywall.transport.viewers import Viewer
from tests.transport.test_keys import Rig

# ---- engine ----------------------------------------------------------------------------------------------------


def test_snake_moves_one_cell_per_tick_and_waits_for_start():
    s = Snake(20, 10, seed=1)
    assert s.state == READY and not s.tick()
    s.start()
    head = s.body[0]
    assert s.tick() and s.body[0] == (head[0] + 1, head[1]) and len(s.body) == 3


def test_turn_back_is_ignored_and_quick_double_turn_works():
    s = Snake(20, 10, seed=1)
    s.start()
    s.key("left")                       # straight back: no
    s.tick()
    assert s.dir == (1, 0)
    s.key("up")
    s.key("left")                       # two turns before the next step: both happen, one per step
    s.tick()
    s.tick()
    assert s.dir == (-1, 0) and s.state == RUNNING


def test_eating_grows_and_scores_and_food_is_never_on_the_snake():
    s = Snake(20, 10, seed=3)
    s.start()
    hx, hy = s.body[0]
    s.food = (hx + 1, hy)
    s.tick()
    assert s.score == 1 and len(s.body) == 4
    assert s.food not in s.body


def test_wall_ends_the_game_and_sets_a_best_without_walls_it_wraps():
    s = Snake(8, 6, seed=1)
    s.start()
    for _ in range(20):
        s.tick()
    assert s.state == OVER
    w = Snake(8, 6, seed=1, walls=False)
    w.start()
    for _ in range(20):
        w.tick()
    assert w.state == RUNNING and all(0 <= x < 8 and 0 <= y < 6 for x, y in w.body)


def test_hitting_itself_ends_and_the_best_is_kept_over_a_restart():
    s = Snake(20, 20, seed=1)
    s.start()
    s.score = 4
    s.body = type(s.body)([(5, 5), (6, 5), (7, 5), (8, 5), (9, 5)])
    s.dir = (-1, 0)
    s.food = None
    s.key("down")
    s.tick()
    s.key("right")
    s.tick()
    s.key("up")
    s.tick()
    assert s.state == OVER and s.high == 4
    s.start()
    assert s.state == RUNNING and s.score == 0 and s.high == 4


def test_speed_goes_up_with_length_and_is_capped():
    s = Snake(20, 10, speed=5)
    a = s.interval()
    s.body.extend([(0, 0)] * 6)
    assert s.interval() < a and 1 / s.interval() <= 12.0
    assert 0.1 < a < 0.15               # about 8 steps/s


def test_same_seed_same_game():
    def run(seed):
        s = Snake(20, 10, seed=seed)
        s.start()
        out = [s.food]
        for _ in range(5):
            s.tick()
        return out, list(s.body)
    assert run(5) == run(5)


def test_pause_stops_time():
    s = Snake(20, 10)
    s.start()
    s.toggle_pause()
    assert s.state == PAUSED and not s.tick()
    s.toggle_pause()
    assert s.state == RUNNING


# ---- the page option -------------------------------------------------------------------------------------------


def test_game_option_is_checked():
    assert games.normalise({"name": "snake"}) == {"name": "snake", "speed": 5, "walls": True}
    for bad in ({"name": "pong"}, {"name": "snake", "speed": 11}, {"name": "snake", "walls": "x"},
                {"name": "snake", "x": 1}, "snake"):
        with pytest.raises(ValueError):
            games.normalise(bad)


def test_config_refuses_a_bad_game_page():
    from ttywall.config import build_config
    with pytest.raises(ConfigError, match="pages.g.game"):
        build_config({"pages": {"g": {"game": {"name": "tetris"}}}})
    build_config({"pages": {"g": {"title": "Snake", "game": {"name": "snake", "speed": 8, "walls": False}}}})


def test_game_key_table():
    assert K.game_action("up", "running") == "game_up" and K.game_action("w", "paused") == "game_up"
    assert K.game_action("up", "ready") is None and K.game_action("left", "over") is None   # page keys still work
    assert K.game_action("space", "ready") == "game_start" and K.game_action("enter", "over") == "game_start"
    assert K.game_action("esc", "ready") == "game_leave" and K.game_action("esc", "running") == "game_stop"
    assert K.game_action("p", "running") == "game_pause" and K.game_action("p", "ready") is None


# ---- on a display ----------------------------------------------------------------------------------------------


def grig(clock, kb=None, walls=True, **kw):
    over = {"pages": {
        "p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
        "snake": {"title": "Snake", "game": {"name": "snake", "walls": walls}},
        "p3": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
    }, "dashboards": {"main": {"pages": ["p1", "snake", "p3"], "every": 10}},
        "displays": {"d1": {"dashboard": "main", "games": "on", **({"keyboard": kb} if kb is not None else {})}}}
    r = Rig(clock, kb, **over, **kw)
    return r


def goto_snake(r):
    r.reg.command_page("d1", "snake")
    r.pass_()


def test_keys_asked_only_on_a_game_page(clock):
    r = grig(clock)
    assert "w" not in r.sent_keys
    goto_snake(r)
    r.pass_()
    assert {"w", "a", "s", "d", "space"} <= set(r.sent_keys)
    r.reg.command_page("d1", "p1")
    r.pass_()
    r.pass_()
    assert "w" not in r.sent_keys


def test_space_starts_arrows_steer_and_the_snake_moves(clock):
    r = grig(clock)
    goto_snake(r)
    assert "Press Space to start" in r.screen_text()
    r.key("space")
    ks = r.v.keys
    eng = ks.game.engine
    assert eng.state == RUNNING
    head = eng.body[0]
    r.key("s")
    for _ in range(5):
        r.pass_(0.2)
    assert eng.body[0] != head and r.v.page == "snake"
    assert "@@" in r.screen_text() and "score 0" in r.screen_text()


def test_game_mode_navigate_works_and_off_does_not(clock):
    r = grig(clock, {"mode": "navigate"})
    goto_snake(r)
    r.key("space")
    assert r.v.keys.game.engine.state == RUNNING
    r2 = grig(clock, {"mode": "off"})
    goto_snake(r2)
    assert r2.v.keys is None and "display's keyboard" in r2.screen_text()


def test_left_right_still_change_page_before_the_game_starts_and_esc_leaves(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("right")
    assert r.v.page == "p3"
    goto_snake(r)
    r.key("esc")
    assert r.v.page == "p1"             # Esc on the start screen: the previous page


def test_esc_stops_a_running_game_and_stays(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space", "esc")
    assert r.v.page == "snake" and r.v.keys.game.engine.state == READY
    assert "Press Space to start" in r.screen_text()


def test_pause_key_and_no_steps_while_paused(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space", "p")
    eng = r.v.keys.game.engine
    assert eng.state == PAUSED
    body = list(eng.body)
    for _ in range(5):
        r.pass_(0.3)
    assert list(eng.body) == body and "PAUSED" in r.screen_text()


def test_rotation_does_not_leave_a_running_game(clock):
    r = grig(clock, {"mode": "navigate", "idle": 10}, walls=False)
    goto_snake(r)
    r.reg.command_rotate("d1", True)
    r.key("space")
    eng = r.v.keys.game.engine
    for _ in range(60):                # 60 s without a key: past the dwell time and the keyboard's idle time
        r.pass_(1.0)
    assert r.v.page == "snake" and eng.state == RUNNING


def test_rotation_moves_on_when_no_game_runs(clock):
    r = grig(clock, {"mode": "navigate", "idle": 10})
    goto_snake(r)
    for _ in range(15):                # one dwell time: p3 follows the game page
        r.pass_(1.0)
    assert r.v.page == "p3"


def test_crit_problem_pauses_and_a_new_page_drops_the_game(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space")
    eng = r.v.keys.game.engine
    r.crit()
    assert eng.state == PAUSED and r.v.keys.game.why == "problem"
    assert "a problem needs attention" in r.screen_text()
    r.key("space")                      # the player goes on over the problem they have seen: it does not pause again
    for _ in range(3):
        r.pass_()
    assert eng.state == RUNNING and r.v.keys.game.why == ""
    r.crit("cpu")                       # a new one does
    assert eng.state == PAUSED and r.v.keys.game.why == "problem"
    r.reg.command_page("d1", "p1")
    r.pass_()
    r.key("up")
    assert r.v.keys.game is None
    assert r.reg.keyboard.game_due(clock()) is None


def test_ticks_stop_when_the_page_is_not_on_screen(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space")
    assert r.reg.keyboard.game_due(clock()) is not None
    r.reg.command_page("d1", "p3")
    r.pass_()
    r.pass_()
    assert r.reg.keyboard.game_due(clock()) is None


def test_idle_two_minutes_ends_the_game(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space")
    r.pass_(121)
    r.pass_(0.2)
    assert r.v.keys.game is None or r.v.keys.game.engine.state == READY


def test_best_score_is_kept_per_display(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space")
    eng = r.v.keys.game.engine
    eng.score = 7
    for _ in range(60):
        r.pass_(0.2)
        if eng.state == OVER:
            break
    assert eng.state == OVER and "GAME OVER" in r.screen_text()
    assert r.store.game_high("d1", "snake") == 7 and r.store.game_high("d2", "snake") == 0
    r.key("esc", "space")
    assert r.v.keys.game.engine.high == 7 and "best 7" in r.screen_text()


@pytest.mark.parametrize("cols,rows,profile", [(40, 7, LINUX), (40, 8, LINUX), (40, 10, LINUX), (160, 45, LINUX), (240, 67, XTERM), (100, 40, XTERM)])
def test_draws_at_every_size(clock, cols, rows, profile):
    r = grig(clock, cols=cols, rows=rows, profile=profile)
    goto_snake(r)
    txt = r.screen_text()
    if rows >= 8:
        assert "SNAKE" in txt
    else:
        assert "bigger screen" in txt   # 40x8 leaves no room for a field: said, not broken
    r.key("space")
    for _ in range(5):
        r.pass_(0.2)
    assert r.v.last_grid is not None


def test_ascii_only_in_the_field(clock):
    r = grig(clock, cols=160, rows=45, profile=LINUX)
    goto_snake(r)
    r.key("space")
    r.pass_(0.5)
    txt = r.screen_text()
    assert "@@" in txt and "**" in txt


def test_a_standing_crit_does_not_keep_a_game_from_starting(clock):
    r = grig(clock)
    r.crit()
    goto_snake(r)
    r.key("space")
    for _ in range(3):
        r.pass_()
    assert r.v.keys.game.engine.state == RUNNING


def test_a_message_banner_pauses_and_a_dismissed_one_does_not(clock):
    r = grig(clock)
    goto_snake(r)
    r.key("space")
    eng = r.v.keys.game.engine
    r.store.messages.post("dinner is ready")
    r.pass_()
    assert eng.state == PAUSED and r.v.keys.game.why == "message"
    r.key("esc")                        # Esc first puts the banner away
    assert r.v.page == "snake" and not r.v.msg_banner
    r.key("space")
    for _ in range(3):
        r.pass_()
    assert eng.state == RUNNING          # the message is still active, but not on screen any more


def test_footer_shows_the_game_keys(clock):
    r = grig(clock, {"mode": "navigate", "hints": "always"})
    goto_snake(r)
    assert "Space play" in r.screen_text().splitlines()[-1]
    r.key("space")
    last = r.screen_text().splitlines()[-1]
    assert "steer" in last and "Space pause" in last
