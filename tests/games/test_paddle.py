"""Games on a display, part 2: paddle ball (#604). Engine, config, keys, drawing, rules shared with snake."""
from __future__ import annotations

import pytest

from ttywall.config import ConfigError
from ttywall.core import games
from ttywall.core import keyboard as K
from ttywall.core.games.paddle import OVER, PAUSED, READY, RUNNING, Paddle
from ttywall.render.term import LINUX, XTERM
from tests.transport.test_keys import Rig


def started(**kw) -> Paddle:
    p = Paddle(30, 12, seed=1, **kw)
    p.start()
    p.wait = 0
    return p


# ---- engine ----------------------------------------------------------------------------------------------------


def test_waits_for_start_and_the_ball_moves_one_cell_a_step():
    p = Paddle(30, 12, seed=1)
    assert p.state == READY and not p.tick()
    p.start()
    p.wait = 0
    x, y = p.bx, p.by
    assert p.tick() and abs(p.bx - x) == 1 and abs(p.by - y) <= 1


def test_ball_bounces_off_top_and_bottom():
    p = started()
    p.bx, p.by, p.dx, p.dy = 10, 0, 1, -1
    p.tick()
    assert p.dy == 1 and p.by == 1


def test_paddle_returns_the_ball_and_counts_the_rally():
    p = started(players=2)
    p.bx, p.by, p.dx, p.dy = 1, 5, -1, 0
    p.py[0] = 4
    p.tick()
    assert p.dx == 1 and p.rally == 1 and p.score == [0, 0] and p.state == RUNNING


def test_a_miss_scores_for_the_other_side_and_serves_again():
    p = started(players=2)
    p.py[0] = 8
    p.bx, p.by, p.dx, p.dy = 1, 1, -1, 0
    p.tick()
    assert p.score == [0, 1] and p.wait > 0 and (p.bx, p.by) == (15, 6) and p.rally == 0
    for _ in range(p.wait):
        assert p.tick()
    assert (p.bx, p.by) == (15, 6)       # the ball rests, then goes


def test_first_to_n_wins_and_the_best_rally_is_the_record():
    p = started(players=2, points=2)
    p.best_rally = 4
    for _ in range(2):
        p.py[0] = 9
        p.bx, p.by, p.dx, p.dy, p.wait = 1, 0, -1, 0, 0
        p.tick()
    assert p.state == OVER and p.winner == 2 and p.score == [0, 2]
    assert p.record == 4 and p.new_high and p.high == 4
    p.start()
    assert p.state == RUNNING and p.score == [0, 0]
    assert p.high == 4                    # kept over a restart


def test_keys_one_player_both_pairs_move_the_player_two_players_one_each():
    p = started()
    y = p.py[0]
    p.key("p1_down")
    p.key("p2_down")
    assert p.py[0] == y + 4 and p.py[1] == y
    q = started(players=2)
    q.key("p1_up")
    q.key("p2_down")
    assert q.py[0] < q.py[1]
    q.pause()
    top = q.py[0]
    q.key("p1_up")
    assert q.py[0] == top


def test_paddles_stay_inside():
    p = started(players=2)
    for _ in range(20):
        p.key("p1_up")
        p.key("p2_down")
    assert p.py[0] == 0 and p.py[1] == p.h - p.plen


def test_computer_follows_the_ball_and_skill_matters():
    def hits(skill):
        n = 0
        for seed in range(6):
            p = Paddle(30, 12, seed=seed, skill=skill, speed=5)
            p.start()
            for _ in range(600):
                p.tick()
                if p.state == OVER:
                    break
            n += p.score[0]
        return n
    # the player never moves: a better computer lets fewer balls through to its own side
    assert hits(10) <= hits(1)


def test_same_seed_same_game_and_speed_rises_with_the_rally():
    def run():
        p = Paddle(30, 12, seed=9)
        p.start()
        for _ in range(150):
            p.tick()
        return p.frame()
    assert run() == run()
    p = started()
    slow = p.interval()
    p.rally = 20
    assert p.interval() < slow


def test_pause_stops_time():
    p = started()
    p.pause()
    assert p.state == PAUSED and not p.tick()


# ---- the page option -------------------------------------------------------------------------------------------


def test_game_option_is_checked():
    assert games.normalise({"name": "paddle"}) == {"name": "paddle", "speed": 5, "players": 1, "skill": 5, "points": 7}
    assert games.normalise({"name": "paddle", "players": 2, "points": 3})["players"] == 2
    for bad in ({"name": "paddle", "players": 3}, {"name": "paddle", "skill": 0}, {"name": "paddle", "points": 99},
                {"name": "paddle", "walls": True}, {"name": "snake", "skill": 3}, {"name": "paddle", "points": True}):
        with pytest.raises(ValueError):
            games.normalise(bad)


def test_config_refuses_a_bad_paddle_page():
    from ttywall.config import build_config
    with pytest.raises(ConfigError, match="pages.g.game"):
        build_config({"pages": {"g": {"game": {"name": "paddle", "players": 5}}}})
    build_config({"pages": {"g": {"title": "Paddle", "game": {"name": "paddle", "players": 2, "skill": 9}}}})


def test_game_key_table():
    assert K.game_action("w", "running", "paddle") == "game_p1_up" and K.game_action("s", "paused", "paddle") == "game_p1_down"
    assert K.game_action("up", "running", "paddle") == "game_p2_up" and K.game_action("down", "running", "paddle") == "game_p2_down"
    assert K.game_action("left", "running", "paddle") == "game_none" == K.game_action("d", "paused", "paddle")
    assert K.game_action("left", "ready", "paddle") is None  # before a game: Left/Right turn pages as usual
    assert K.game_action("up", "ready", "paddle") is None and K.game_action("space", "ready", "paddle") == "game_start"
    assert K.game_action("up", "running") == "game_up"      # snake unchanged


# ---- on a display ----------------------------------------------------------------------------------------------


def grig(clock, kb=None, game=None, **kw):
    over = {"pages": {
        "p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
        "paddle": {"title": "Paddle", "game": {"name": "paddle", **(game or {})}},
        "p3": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
    }, "dashboards": {"main": {"pages": ["p1", "paddle", "p3"], "every": 10}},
        "displays": {"d1": {"dashboard": "main", "games": "on", **({"keyboard": kb} if kb is not None else {})}}}
    return Rig(clock, kb, **over, **kw)


def goto(r):
    r.reg.command_page("d1", "paddle")
    r.pass_()


def test_starts_moves_a_paddle_and_draws_ascii(clock):
    r = grig(clock)
    goto(r)
    assert "Press Space to start" in r.screen_text() and "you 0 : 0 cpu" in r.screen_text()
    r.key("space")
    eng = r.v.keys.game.engine
    assert eng.state == RUNNING
    y = eng.py[0]
    r.key("s")
    assert eng.py[0] > y
    for _ in range(5):
        r.pass_(0.2)
    txt = r.screen_text()
    assert "##" in txt and "OO" in txt and r.v.page == "paddle"


def test_two_players_use_their_own_keys(clock):
    r = grig(clock, game={"players": 2})
    goto(r)
    assert "P1 0 : 0 P2" in r.screen_text()
    r.key("space")
    eng = r.v.keys.game.engine
    a, b = eng.py
    r.key("s")
    r.key("up")
    assert eng.py[0] > a and eng.py[1] < b


def test_best_rally_is_kept_per_display_and_win_screen(clock):
    r = grig(clock, game={"players": 2, "points": 1})
    goto(r)
    r.key("space")
    eng = r.v.keys.game.engine
    eng.best_rally = 6
    eng.py[0], eng.bx, eng.by, eng.dx, eng.dy, eng.wait = 9, 1, 0, -1, 0, 0
    for _ in range(10):
        r.pass_(0.2)
        if eng.state == OVER:
            break
    assert eng.state == OVER and "P2 WINS" in r.screen_text()
    assert r.store.game_high("d1", "paddle") == 6 and r.store.game_high("d1", "snake") == 0
    assert r.store.game_high("d2", "paddle") == 0


def test_alert_pauses_and_rotation_holds_like_snake(clock):
    r = grig(clock)
    goto(r)
    r.key("space")
    eng = r.v.keys.game.engine
    for _ in range(60):
        r.pass_(0.5)
    assert r.v.page == "paddle"           # rotation held
    r.crit()
    r.pass_()
    assert eng.state == PAUSED and r.v.keys.game.why == "problem"


def test_idle_ends_the_game(clock):
    r = grig(clock)
    goto(r)
    r.key("space")
    r.pass_(130)
    assert r.v.keys.game is None or r.v.page != "paddle" or r.v.keys.game.engine.state != RUNNING


def test_footer_shows_the_paddle_keys(clock):
    r = grig(clock, {"mode": "navigate", "hints": "always"})
    goto(r)
    r.key("space")
    assert "paddle" in r.screen_text().splitlines()[-1]


def test_left_right_do_not_leave_a_running_game(clock):
    r = grig(clock)
    goto(r)
    r.key("space")
    for k in ("left", "right", "a", "d"):
        r.key(k)
    assert r.v.page == "paddle" and r.v.keys.game.engine.state == RUNNING


@pytest.mark.parametrize("cols,rows,profile", [(40, 8, LINUX), (40, 9, LINUX), (40, 10, LINUX), (160, 45, LINUX), (240, 67, XTERM), (100, 40, XTERM)])
def test_draws_at_every_size(clock, cols, rows, profile):
    r = grig(clock, cols=cols, rows=rows, profile=profile)
    goto(r)
    txt = r.screen_text()
    assert "PADDLE" in txt or "bigger screen" in txt
    r.key("space")
    for _ in range(5):
        r.pass_(0.2)
    assert r.v.last_grid is not None


def test_too_small_says_so_and_keyboard_off_says_so(clock):
    r = grig(clock, cols=24, rows=8)
    goto(r)
    assert "needs a big" in r.screen_text() and r.v.keys.game is None
    r1 = grig(clock, cols=40, rows=8)  # the 40x8 minimum still plays
    goto(r1)
    assert "PADDLE" in r1.screen_text()
    r2 = grig(clock, {"mode": "off"})
    goto(r2)
    assert r2.v.keys is None and "display's keyboard" in r2.screen_text()
