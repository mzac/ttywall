"""Maze chase (#604): the rules only. You walk a maze, pick up every crystal and leave through the exit while guards
patrol and chase you. An original design (crystals and an exit, no dots to eat): a seeded random maze with a few extra
openings so a guard can be dodged, a new maze each level with one more guard. ``tick()`` is one step, ``interval()``
the seconds it lasts, random numbers come from a seeded ``random.Random``."""
from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass

READY, RUNNING, PAUSED, OVER = "ready", "running", "paused", "over"
DIRS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
MIN_SIZE = (9, 3)  # game cells inside the frame (the frame is the outer wall): a 40x8 screen plays a three-row maze
MAX_GUARDS = 5
MAX_HZ = 10.0


@dataclass(frozen=True)
class MazeFrame:
    """A copy of the state to draw: hashable, so the render cache can key on it."""

    state: str
    w: int
    h: int
    walls: tuple[str, ...]  # rows of "#" and " ", the outer wall included (it is drawn as the frame)
    player: tuple[int, int]
    guards: tuple[tuple[int, int], ...]
    crystals: tuple[tuple[int, int], ...]
    exit: tuple[int, int]
    exit_open: bool
    score: int
    high: int
    lives: int
    level: int
    why: str = ""
    new_high: bool = False
    caught: bool = False  # the step the player was caught (a life lost)


class Maze:
    name = "maze"

    def __init__(self, w: int, h: int, *, seed: int = 1, speed: int = 5, guards: int = 2, lives: int = 3) -> None:
        """``w`` x ``h``: the game cells inside the frame. The grid adds the outer wall (drawn as the frame) and is odd in
        both directions, so rooms sit on odd coordinates."""
        w, h = max(MIN_SIZE[0], w) + 2, max(MIN_SIZE[1], h) + 2
        self.w, self.h = w - (1 - w % 2), h - (1 - h % 2)
        self.speed = max(1, min(10, int(speed)))
        self.guards0 = max(1, min(MAX_GUARDS, int(guards)))
        self.lives0 = max(1, min(5, int(lives)))
        self.rng = random.Random(seed)
        self.state = READY
        self.high = 0
        self.reset()

    def reset(self) -> None:
        self.score = 0
        self.level = 1
        self.lives = self.lives0
        self.new_high = False
        self.caught = False
        self._build()

    @property
    def record(self) -> int:
        return self.score

    # ---- maze
    def _build(self) -> None:
        w, h, rng = self.w, self.h, self.rng
        grid = [[True] * w for _ in range(h)]  # True = wall
        stack = [(1, 1)]
        grid[1][1] = False
        while stack:
            x, y = stack[-1]
            opts = [(dx, dy) for dx, dy in ((2, 0), (-2, 0), (0, 2), (0, -2))
                    if 0 < x + dx < w - 1 and 0 < y + dy < h - 1 and grid[y + dy][x + dx]]
            if not opts:
                stack.pop()
                continue
            dx, dy = rng.choice(opts)
            grid[y + dy // 2][x + dx // 2] = grid[y + dy][x + dx] = False
            stack.append((x + dx, y + dy))
        # loops: open a share of the inner walls that separate two floor cells
        cand = [(x, y) for y in range(1, h - 1) for x in range(1, w - 1) if grid[y][x] and
                ((not grid[y][x - 1] and not grid[y][x + 1]) or (not grid[y - 1][x] and not grid[y + 1][x]))]
        rng.shuffle(cand)
        for x, y in cand[: max(1, len(cand) // 7)]:
            grid[y][x] = False
        self.grid = grid
        self._rows = tuple("".join("#" if c else " " for c in r) for r in grid)  # the walls do not change in a level
        self.player = (1, 1)
        self.dir = (0, 0)
        self.want: tuple[int, int] | None = None
        dist = self._bfs(self.player)
        far = sorted(dist, key=lambda c: -dist[c])
        self.exit = far[0]
        # crystals and guards on cells away from the start; guards also away from the exit and each other
        mid = [c for c in far[1:] if dist[c] >= 4 and c != self.exit]
        rng.shuffle(mid)
        n_crystals = max(3, min(8, len(mid) // 12 + 2))
        self.crystals = set(mid[:n_crystals])
        ng = min(MAX_GUARDS, self.guards0 + self.level - 1)
        spots = [c for c in mid[n_crystals:] if dist[c] >= max(6, dist[self.exit] // 3)]
        self.guards: list[tuple[int, int]] = list(spots[:ng] if len(spots) >= ng else mid[n_crystals:n_crystals + ng])
        self.gdir = [(0, 0)] * len(self.guards)
        self.beat = 0

    def _free(self, c: tuple[int, int]) -> bool:
        x, y = c
        return 0 <= x < self.w and 0 <= y < self.h and not self.grid[y][x]

    def _neigh(self, c: tuple[int, int]) -> list[tuple[int, int]]:
        return [(c[0] + dx, c[1] + dy) for dx, dy in DIRS.values() if self._free((c[0] + dx, c[1] + dy))]

    def _bfs(self, start: tuple[int, int]) -> dict[tuple[int, int], int]:
        dist = {start: 0}
        q = deque([start])
        while q:
            c = q.popleft()
            for n in self._neigh(c):
                if n not in dist:
                    dist[n] = dist[c] + 1
                    q.append(n)
        return dist

    @property
    def exit_open(self) -> bool:
        return not self.crystals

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
        """Steer: the walk goes on in this direction; at a wall the player waits for the next turn."""
        d = DIRS.get(direction)
        if d is not None and self.state == RUNNING:
            self.want = d

    # ---- time
    def interval(self) -> float:
        return 1.0 / min(MAX_HZ, 2.5 + 0.9 * self.speed)

    def tick(self) -> bool:
        if self.state != RUNNING:
            return False
        self.caught = False
        if self.want is not None:
            nx = (self.player[0] + self.want[0], self.player[1] + self.want[1])
            if self._free(nx):
                self.dir, self.want = self.want, None
        nx = (self.player[0] + self.dir[0], self.player[1] + self.dir[1])
        old = self.player
        if self.dir != (0, 0) and self._free(nx):
            self.player = nx
        if self.player in self.guards:  # walked into a guard (also one standing on a crystal or the exit)
            self._catch()
            return True
        if self.player in self.crystals:
            self.crystals.discard(self.player)
            self.score += 10
        if self.player == self.exit and self.exit_open:
            self._next_level()
            return True
        # guards are a little slower than the player: they skip every fourth step below speed 8
        self.beat += 1
        before = list(self.guards)
        if self.beat % 4 or self.speed >= 8:
            self._move_guards()
        if self.player in self.guards or any(g == old and b == self.player for g, b in zip(self.guards, before)):
            self._catch()  # on the same cell, or walked through each other
        return True

    def _move_guards(self) -> None:
        dist = self._bfs(self.player)
        for i, g in enumerate(self.guards):
            opts = self._neigh(g)
            back = (g[0] - self.gdir[i][0], g[1] - self.gdir[i][1])
            fwd = [n for n in opts if n != back] or opts
            if self.rng.random() < 0.65:
                nxt = min(fwd, key=lambda n: (dist.get(n, 1 << 30), self.rng.random()))
            else:
                nxt = self.rng.choice(fwd)
            self.gdir[i] = (nxt[0] - g[0], nxt[1] - g[1])
            self.guards[i] = nxt

    def _catch(self) -> None:
        self.lives -= 1
        self.caught = True
        if self.lives <= 0:
            self.state = OVER
            if self.score > self.high:
                self.high, self.new_high = self.score, True
            return
        # back to the start; the guards keep their places but a guard on the start is moved on
        self.player, self.dir, self.want = (1, 1), (0, 0), None
        dist = self._bfs(self.player)
        far = sorted(dist, key=lambda c: -dist[c])
        for i, g in enumerate(self.guards):
            if dist.get(g, 99) < 5:  # a guard near the start is moved out of the way
                self.guards[i] = next((c for c in far if c not in self.guards and c != self.exit), g)

    def _next_level(self) -> None:
        self.score += 50 + 10 * self.level
        self.level += 1
        self._build()

    def frame(self, why: str = "") -> MazeFrame:
        return MazeFrame(self.state, self.w, self.h, self._rows, self.player, tuple(self.guards), tuple(sorted(self.crystals)),
                         self.exit, self.exit_open, self.score, self.high, self.lives, self.level, why,
                         self.new_high, self.caught)
