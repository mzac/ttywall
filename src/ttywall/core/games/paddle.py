"""Paddle ball (#604): the rules only. Two paddles at the short ends of a ``w`` x ``h`` field of game cells, one ball. One
player against the computer (``skill`` 1-10) or two players; first to ``points`` wins. Time comes in as ``tick()``
calls (``interval()`` says how long a step lasts), random numbers from a seeded ``random.Random``. The best score kept
per display is the longest rally (returns in a row)."""
from __future__ import annotations

import random
from dataclasses import dataclass

READY, RUNNING, PAUSED, OVER = "ready", "running", "paused", "over"
MIN_SIZE = (12, 4)  # a 40x8 screen still plays (a field of 4 rows)
SERVE_WAIT = 8  # steps the ball rests in the middle after a point
MOVE = 2  # cells a paddle moves per key press
MAX_HZ = 22.0


@dataclass(frozen=True)
class PaddleFrame:
    """A copy of the state to draw: hashable, so the render cache can key on it."""

    state: str
    w: int
    h: int
    left: int  # top cell of the left paddle
    right: int
    plen: int
    ball: tuple[int, int]
    score: tuple[int, int]
    players: int
    points: int
    rally: int
    high: int  # longest rally kept for this display
    winner: int = 0  # 1 = left, 2 = right, 0 = none
    why: str = ""
    new_high: bool = False
    serving: bool = False


class Paddle:
    name = "paddle"

    def __init__(self, w: int, h: int, *, seed: int = 1, speed: int = 5, players: int = 1, skill: int = 5,
                 points: int = 7) -> None:
        self.w, self.h = max(MIN_SIZE[0], w), max(MIN_SIZE[1], h)
        self.speed = max(1, min(10, int(speed)))
        self.players = 2 if players == 2 else 1
        self.skill = max(1, min(10, int(skill)))
        self.points = max(1, int(points))
        self.plen = max(3, min(self.h - 2, self.h // 4 + 1))
        self.rng = random.Random(seed)
        self.state = READY
        self.high = 0
        self.reset()

    def reset(self) -> None:
        mid = (self.h - self.plen) // 2
        self.py = [mid, mid]
        self.score = [0, 0]
        self.rally = 0
        self.best_rally = 0
        self.winner = 0
        self.new_high = False
        self.aim = 0
        self.wait = 0
        self._serve(self.rng.choice((1, 2)))

    @property
    def record(self) -> int:
        """What the per-display best keeps: the longest rally."""
        return self.best_rally

    # ---- control
    def start(self) -> None:
        if self.state in (READY, OVER):
            self.reset()
            self.state = RUNNING

    def toggle_pause(self) -> None:
        if self.state == RUNNING:
            self.state = PAUSED
        elif self.state == PAUSED:
            self.state = RUNNING

    def pause(self) -> None:
        if self.state == RUNNING:
            self.state = PAUSED

    def key(self, direction: str) -> None:
        """``p1_up`` ... ``p2_down``: the left paddle is W/S, the right one Up/Down; against the computer both pairs move
        the one player's paddle."""
        side, _, d = direction.partition("_")
        if self.state != RUNNING or d not in ("up", "down") or side not in ("p1", "p2"):
            return
        i = 0 if (side == "p1" or self.players == 1) else 1
        self._move(i, -MOVE if d == "up" else MOVE)

    def _move(self, i: int, dy: int) -> None:
        self.py[i] = max(0, min(self.h - self.plen, self.py[i] + dy))

    # ---- time
    def interval(self) -> float:
        hz = 7.0 + self.speed + 0.3 * min(self.rally, 25)
        return 1.0 / min(MAX_HZ, hz)

    def _serve(self, toward: int) -> None:
        """Ball in the middle, resting for a moment, then going toward side 1 (left) or 2 (right)."""
        self.bx, self.by = self.w // 2, self.h // 2
        self.dx = -1 if toward == 1 else 1
        self.dy = self.rng.choice((-1, 0, 1))
        self.rally = 0
        self.wait = SERVE_WAIT

    def tick(self) -> bool:
        if self.state != RUNNING:
            return False
        if self.players == 1:
            self._computer()
        if self.wait:
            self.wait -= 1
            return True
        ny = self.by + self.dy
        if not 0 <= ny < self.h:
            self.dy = -self.dy
            ny = self.by + self.dy
            if not 0 <= ny < self.h:  # a one-row field
                ny = self.by
        nx = self.bx + self.dx
        if nx <= 0 or nx >= self.w - 1:
            i = 0 if nx <= 0 else 1
            top = self.py[i]
            if top <= ny < top + self.plen or top <= self.by < top + self.plen:
                rel = (min(max(ny, top), top + self.plen - 1) - top) / max(1, self.plen - 1)
                self.dy = -1 if rel < 1 / 3 else 1 if rel > 2 / 3 else (self.dy if self.rng.random() < 0.3 else 0)
                self.dx = -self.dx
                self.rally += 1
                if self.rally > self.best_rally:
                    self.best_rally = self.rally
                self.aim = self.rng.randint(-1, 1) * max(0, (10 - self.skill) // 3)
                self.by = ny
                return True
            self.score[1 - i] += 1  # missed: the other side scores
            if self.score[1 - i] >= self.points:
                self.winner = 2 - i
                return self._over()
            self._serve(i + 1)  # toward the side that missed
            return True
        self.bx, self.by = nx, ny
        return True

    def _computer(self) -> None:
        """The right paddle follows the ball, a step at a time, not every step at a low skill."""
        if self.rng.random() > 0.35 + 0.06 * self.skill:
            return
        coming = self.dx > 0 and not self.wait
        target = (self.by + self.aim) if coming else self.h // 2
        centre = self.py[1] + self.plen // 2
        if target < centre:
            self._move(1, -1)
        elif target > centre:
            self._move(1, 1)

    def _over(self) -> bool:
        self.state = OVER
        if self.best_rally > self.high:
            self.high, self.new_high = self.best_rally, True
        return True

    def frame(self, why: str = "") -> PaddleFrame:
        return PaddleFrame(self.state, self.w, self.h, self.py[0], self.py[1], self.plen, (self.bx, self.by),
                           (self.score[0], self.score[1]), self.players, self.points, self.rally, self.high,
                           self.winner, why, self.new_high, bool(self.wait))
