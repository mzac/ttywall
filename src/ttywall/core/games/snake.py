"""Snake (#604): the rules only. A ``w`` x ``h`` field of game cells; time comes in as ``tick()`` calls (the caller
decides when, ``interval()`` says how long a step lasts), the random numbers from a seeded ``random.Random``."""
from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass

READY, RUNNING, PAUSED, OVER = "ready", "running", "paused", "over"
DIRS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
MIN_SIZE = (6, 4)
START_LEN = 3
MAX_HZ = 12.0


@dataclass(frozen=True)
class SnakeFrame:
    """A copy of the state to draw: hashable, so the render cache can key on it."""

    state: str
    w: int
    h: int
    body: tuple[tuple[int, int], ...]  # head first
    food: tuple[int, int] | None
    score: int
    high: int
    walls: bool
    won: bool = False
    why: str = ""  # why it is paused by the server: "problem" | "message" | ""
    new_high: bool = False


class Snake:
    name = "snake"
    def __init__(self, w: int, h: int, *, seed: int = 1, speed: int = 5, walls: bool = True) -> None:
        self.w, self.h = max(MIN_SIZE[0], w), max(MIN_SIZE[1], h)
        self.speed, self.walls = max(1, min(10, int(speed))), bool(walls)
        self.rng = random.Random(seed)
        self.state = READY
        self.high = 0
        self.reset()

    def reset(self) -> None:
        cx, cy = self.w // 2, self.h // 2
        self.body: deque[tuple[int, int]] = deque((cx - i, cy) for i in range(START_LEN))
        self.dir = (1, 0)
        self.queue: list[tuple[int, int]] = []
        self.score = 0
        self.won = False
        self.new_high = False
        self.food: tuple[int, int] | None = None
        self._place_food()

    @property
    def record(self) -> int:
        """What the per-display best keeps."""
        return self.score

    # ---- control
    def start(self) -> None:
        """Start (from ready) or restart (after game over)."""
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
        """Steer. A turn straight back is ignored; up to two turns wait for the next steps (a quick double turn works)."""
        d = DIRS.get(direction)
        if d is None or self.state != RUNNING:
            return
        last = self.queue[-1] if self.queue else self.dir
        if d == last or (d[0] == -last[0] and d[1] == -last[1]):
            return
        if len(self.queue) < 2:
            self.queue.append(d)

    # ---- time
    def interval(self) -> float:
        """Seconds a step lasts: about 8 steps/s at speed 5, a little faster with every segment."""
        hz = 3.0 + self.speed + 0.15 * (len(self.body) - START_LEN)
        return 1.0 / min(MAX_HZ, hz)

    def tick(self) -> bool:
        """One step. False when nothing moved (not running)."""
        if self.state != RUNNING:
            return False
        if self.queue:
            self.dir = self.queue.pop(0)
        hx, hy = self.body[0]
        nx, ny = hx + self.dir[0], hy + self.dir[1]
        if self.walls:
            if not (0 <= nx < self.w and 0 <= ny < self.h):
                return self._die()
        else:
            nx, ny = nx % self.w, ny % self.h
        new = (nx, ny)
        eating = new == self.food
        # the tail moves away this step unless the snake grows
        blocked = list(self.body) if eating else list(self.body)[:-1]
        if new in blocked:
            return self._die()
        self.body.appendleft(new)
        if eating:
            self.score += 1
            if len(self.body) >= self.w * self.h:
                self.won = True
                self.food = None
                self._die()
                return True
            self._place_food()
        else:
            self.body.pop()
        return True

    def _die(self) -> bool:
        self.state = OVER
        if self.score > self.high:
            self.high, self.new_high = self.score, True
        return True

    def _place_food(self) -> None:
        taken = set(self.body)
        free = [(x, y) for y in range(self.h) for x in range(self.w) if (x, y) not in taken]
        self.food = self.rng.choice(free) if free else None

    def frame(self, why: str = "") -> SnakeFrame:
        return SnakeFrame(self.state, self.w, self.h, tuple(self.body), self.food, self.score, self.high, self.walls,
                          self.won, why, self.new_high)
