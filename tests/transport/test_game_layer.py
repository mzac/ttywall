"""#604: a game page on a graphics display is a pixel box: the pump, small deltas, the alerts, the mirror."""
from __future__ import annotations

import struct

import pytest

pytest.importorskip("PIL")

from tests.transport.test_layer import Rig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.games.snake import PAUSED, RUNNING  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, Snapshot  # noqa: E402
from ttywall.render.gfx.truecolour import F_KEY  # noqa: E402


def cfg(mode="graphics"):
    return build_config({
        "pages": {"text": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
                  "snake": {"title": "Snake", "game": {"name": "snake"}}},
        "displays": {"d1": {"pages": ["text", "snake"], "mode": mode, "games": "on", "keyboard": {"mode": "navigate"}}},
    })


@pytest.fixture
def game(clock, monkeypatch):
    def make(mode="graphics"):
        r = Rig(clock, cfg(mode), monkeypatch)
        r.store.register_source("nas", 30)
        r.v.caps, r.v.send_control = ("keys",), lambda o: None
        r.reg.keyboard.attach(r.v)
        r.clock = clock
        return r
    return make


def press(r, name):
    r.reg.keyboard.on_key(r.v, name)
    r.reg.render_pass()


def step(r, dt=0.2):
    r.clock.advance(dt)
    r.reg.render_pass()


def text_sent(r, since):
    return b"".join(p for t, p in r.log[since:] if t == "D").decode(errors="replace")


async def test_game_page_is_a_layer_and_a_step_is_a_small_delta(game):
    r = game()
    r.go("snake")
    assert r.g()["layer"] is True and len(r.g()["boxes"]) == 1
    pump = r.pumps[0]
    assert pump.base_fps > 10                       # not held to the data boxes' 10 pictures a second
    assert "Press Space" not in text_sent(r, 0)    # the words are in the picture
    assert await pump.tick()
    key = sum(len(p) for t, p in r.log if t == "P")
    pump.ack(pump._enc.seq, 1)
    press(r, "space")
    assert await pump.tick()
    pump.ack(pump._enc.seq, 1)
    assert r.v.keys.game.engine.state == RUNNING
    n = len(r.log)
    step(r)
    assert await pump.tick()
    pictures = [p for t, p in r.log[n:] if t == "P"]
    assert pictures and all(struct.unpack_from("<IBBH", p)[1] & F_KEY == 0 for p in pictures)   # a delta, no key picture
    assert sum(map(len, pictures)) < max(2000, key / 4)
    assert len(r.pumps) == 1 and "@@" not in text_sent(r, n)


async def test_a_problem_pauses_and_the_mirror_keeps_the_text_game(game):
    r = game()
    r.reg.want_mirror(r.v)
    r.go("snake")
    press(r, "space")
    r.store.publish("nas", Snapshot(items=[Item("disk", "down", Severity.CRIT)]))
    step(r, 1.1)
    assert r.v.keys.game.engine.state == PAUSED and r.v.keys.game.why == "problem"
    r.reg.want_mirror(r.v)
    step(r, 1.1)
    grid = r.v.mirror_grid
    text = "\n".join("".join(chr(grid.get(x, y)[0]) for x in range(grid.cols)) for y in range(grid.rows))
    assert "PAUSED" in text and "**" in text               # the text field, food and all


def test_text_mode_sends_the_text_game(game):
    r = game("text")
    r.go("snake")
    press(r, "space")
    assert not r.pumps and "@@" in "\n".join(r.v.last_grid.row_text(y) for y in range(r.v.last_grid.rows))
