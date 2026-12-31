"""Games on a display, part 3: maze chase (#604). Engine, config, keys, drawing, rules shared with the other games."""
from __future__ import annotations

import pytest

from ttywall.config import ConfigError
from ttywall.core import games
from ttywall.core.games.maze import OVER, PAUSED, READY, RUNNING, Maze
from ttywall.render.term import LINUX, XTERM
from tests.transport.test_keys import Rig


def started(**kw) -> Maze:
    m = Maze(31, 15, seed=3, **kw)
    m.start()
    return m


# ---- engine ----------------------------------------------------------------------------------------------------


def test_maze_is_connected_and_everything_is_reachable():
    for seed in range(8):
        m = Maze(41, 19, seed=seed)
        dist = m._bfs(m.player)
        assert m.exit in dist and all(c in dist for c in m.crystals) and all(g in dist for g in m.guards)
        assert m.player not in m.crystals and m.player not in m.guards and len(m.crystals) >= 3
        assert m.w % 2 == 1 and m.h % 2 == 1


def test_smallest_field_still_has_a_game():
    for seed in range(30):
        m = Maze(9, 3, seed=seed, guards=5)  # a 40x8 screen gives 19x4 (the frame is the outer wall)
        dist = m._bfs(m.player)
        assert (m.w, m.h) == (11, 5) and m.exit in dist and len(m.crystals) >= 3 and m.guards
        assert m.player not in m.guards and m.exit not in m.crystals


def test_plays_on_a_40x8_screen(clock):
    r = grig(clock, cols=40, rows=8)
    goto(r)
    r.key("space")
    assert r.v.keys.game.engine.state == RUNNING
    r.pass_(0.3)
    txt = r.screen_text()
    assert "<>" in txt and "needs a big" not in txt


def test_same_seed_same_maze():
    assert Maze(31, 15, seed=5).frame().walls == Maze(31, 15, seed=5).frame().walls


def test_waits_for_start_and_walks_until_a_wall():
    m = Maze(31, 15, seed=3)
    assert m.state == READY and not m.tick()
    m.start()
    m.key("up")
    start = m.player
    m.tick()
    assert m.player == start  # a wall above the start
    for d in ("right", "down"):
        m.key(d)
        m.tick()
    assert m.state == RUNNING


def test_picking_up_all_crystals_opens_the_exit_and_the_next_level_has_more_guards():
    m = started(guards=2)
    m.guards = []
    m.gdir = []
    for c in list(m.crystals):
        m.player = c
        m.dir = (0, 0)
        m.tick()
    assert not m.crystals and m.exit_open and m.score >= 30
    m.player = m.exit
    m.tick()
    assert m.level == 2 and m.crystals and len(m.guards) == 3 and m.player == (1, 1)


def test_closed_exit_does_not_end_the_level():
    m = started()
    m.guards, m.gdir = [], []
    m.player = m.exit
    m.tick()
    assert m.level == 1


def test_a_guard_catches_the_player_and_lives_run_out():
    m = started(lives=2)
    m.player = (1, 1)
    m.guards = [(1, 1)]
    m.gdir = [(0, 0)]
    m.tick()
    assert m.lives == 1 and m.state == RUNNING and m.player == (1, 1)
    m.guards = [(1, 1)]
    m.gdir = [(0, 0)]
    m.score = 40
    m.tick()
    assert m.state == OVER and m.high == 40 and m.new_high


def test_guards_stay_on_floor_and_approach():
    m = started(speed=9)
    for _ in range(200):
        m.tick()
        if m.state != RUNNING:
            break
        assert all(m._free(g) for g in m.guards)


def test_pause_blocks_steps():
    m = started()
    m.key("right")
    m.pause()
    assert m.state == PAUSED and not m.tick()


# ---- config ----------------------------------------------------------------------------------------------------


def test_normalise():
    assert games.normalise({"name": "maze"}) == {"name": "maze", "speed": 5, "guards": 2, "lives": 3}
    for bad in ({"name": "maze", "guards": 9}, {"name": "maze", "lives": 0}, {"name": "maze", "walls": True},
                {"name": "maze", "guards": True}):
        with pytest.raises(ValueError):
            games.normalise(bad)


def test_config_refuses_a_bad_maze_page():
    from ttywall.config import build_config
    with pytest.raises(ConfigError, match="pages.g.game"):
        build_config({"pages": {"g": {"game": {"name": "maze", "guards": 50}}}})
    build_config({"pages": {"g": {"title": "Maze", "game": {"name": "maze", "guards": 3}}}})


# ---- on a display ----------------------------------------------------------------------------------------------


def grig(clock, kb=None, game=None, **kw):
    over = {"pages": {
        "p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
        "maze": {"title": "Maze", "game": {"name": "maze", **(game or {})}},
        "p3": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
    }, "dashboards": {"main": {"pages": ["p1", "maze", "p3"], "every": 10}},
        "displays": {"d1": {"dashboard": "main", "games": "on", **({"keyboard": kb} if kb is not None else {})}}}
    return Rig(clock, kb, **over, **kw)


def goto(r):
    r.reg.command_page("d1", "maze")
    r.pass_()


def test_starts_steers_and_draws_ascii(clock):
    r = grig(clock)
    goto(r)
    assert "Press Space to start" in r.screen_text() and "lives 3" in r.screen_text()
    r.key("space")
    eng = r.v.keys.game.engine
    assert eng.state == RUNNING
    r.key("right")
    for _ in range(5):
        r.pass_(0.3)
    txt = r.screen_text()
    assert "##" in txt and "<>" in txt and "XX" in txt and "::" in txt and r.v.page == "maze"


def test_alert_pauses_and_rotation_holds(clock):
    r = grig(clock)
    goto(r)
    r.key("space")
    eng = r.v.keys.game.engine
    eng.guards, eng.gdir = [], []  # no catch: the game must still run when the problem comes
    for _ in range(60):
        r.pass_(0.5)
        r.key("right" if _ % 2 else "down")  # a key now and then, so the idle timeout does not end the game
    assert r.v.page == "maze" and eng.state == RUNNING
    r.crit()
    r.pass_()
    assert eng.state == PAUSED and r.v.keys.game.why == "problem" and r.v.page == "maze"


def test_best_score_kept_per_display(clock):
    r = grig(clock, game={"lives": 1})
    goto(r)
    r.key("space")
    eng = r.v.keys.game.engine
    eng.score = 70
    eng.guards, eng.gdir = [eng.player], [(0, 0)]
    for _ in range(5):
        r.pass_(0.3)
        if eng.state == OVER:
            break
    assert eng.state == OVER and "CAUGHT" in r.screen_text()
    assert r.store.game_high("d1", "maze") == 70 and r.store.game_high("d1", "snake") == 0


@pytest.mark.parametrize("cols,rows,profile", [(40, 8, LINUX), (40, 10, LINUX), (60, 12, LINUX), (160, 45, LINUX), (240, 67, XTERM)])
def test_draws_at_every_size(clock, cols, rows, profile):
    r = grig(clock, cols=cols, rows=rows, profile=profile)
    goto(r)
    assert "MAZE" in r.screen_text()
    r.key("space")
    for _ in range(5):
        r.pass_(0.3)
    assert r.v.last_grid is not None


def test_too_small_and_keyboard_off(clock):
    r = grig(clock, cols=40, rows=6)
    goto(r)
    assert "needs a big" in r.screen_text()
    r2 = grig(clock, {"mode": "off"})
    goto(r2)
    assert r2.v.keys is None and "display's keyboard" in r2.screen_text()


def test_a_guard_on_the_open_exit_catches_instead_of_letting_through():
    m = started(guards=1)
    m.crystals.clear()
    ex = m.exit
    step = next(n for n in m._neigh(ex))
    m.player, m.guards, m.gdir = step, [ex], [(0, 0)]
    m.dir = (ex[0] - step[0], ex[1] - step[1])
    m.tick()
    assert m.caught and m.level == 1 and m.lives == 2
