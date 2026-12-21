"""Text-mode screensavers (#89): digital rain and a starfield.

A saver is cells in a ``Grid`` like any page: the server draws it, the per-viewer differ sends the change, the
client cannot tell it from a dashboard. Rules every saver keeps:

* 16 colours of the console palette (the theme remaps them), no blink, no palette animation;
* only glyphs the profile has (``Profile`` below: stock linux console: ASCII, Latin-1, ``· •``; 7-bit profile:
  printable ASCII only);
* time is counted in ticks (``step``), never wall-clock, and the random numbers come from a seeded
  ``random.Random``: the same seed gives the same frames (golden frames, tests);
* the saver draws only the rows it is given; the status line (clock) is the caller's.
"""

from __future__ import annotations

import random
from typing import Callable

from ttywall.render.cells import Grid
from ttywall.render.term import ASCII_GLYPHS, GlyphSet

DIM, BODY, HEAD = 8, 2, 7  # console colours: dark grey, green, white (bold)

_ASCII_SET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ+-*/=<>:;%&$#@!?"
_LATIN1_SET = _ASCII_SET + "§±µ¶×÷Ø¦"  # Latin-1 symbols: in the stock console font, no katakana


class Saver:
    """One animation for a ``cols`` x ``rows`` area. ``step`` advances one tick, ``draw`` paints the current state."""

    name = ""
    min_size = (40, 8)
    heavy = False  # a saver that costs a lot of bandwidth or CPU: only with allow_heavy (#556)

    def __init__(self, cols: int, rows: int, glyphs: GlyphSet, seed: int = 1) -> None:
        self.cols, self.rows, self.glyphs = max(1, cols), max(1, rows), glyphs
        self.ascii = glyphs == ASCII_GLYPHS
        self.rng = random.Random(seed)
        self.tick = 0
        self.start()

    def start(self) -> None:
        pass

    def step(self) -> None:
        self.tick += 1

    def draw(self, grid: Grid, top: int = 0) -> None:
        raise NotImplementedError


class Rain(Saver):
    """Streams of changing glyphs fall at mixed speeds: bright head, green body, dim tail."""

    name = "rain"

    def start(self) -> None:
        r, n = self.rng, self.cols
        self.charset = _ASCII_SET if self.ascii else _LATIN1_SET
        self.active = [r.random() < 0.55 for _ in range(n)]
        self.head = [r.randint(-self.rows, self.rows * 2 // 3) for _ in range(n)]
        self.period = [r.choice((1, 1, 2, 2, 3)) for _ in range(n)]
        self.length = [r.randint(max(3, self.rows // 4), max(4, self.rows * 3 // 4)) for _ in range(n)]
        self.chars = [[r.choice(self.charset) for _ in range(self.rows)] for _ in range(n)]

    def step(self) -> None:
        super().step()
        r = self.rng
        for x in range(self.cols):
            if not self.active[x]:
                if r.random() < 0.01:
                    self.active[x] = True
                continue
            if self.tick % self.period[x] == 0:
                self.head[x] += 1
            if self.head[x] - self.length[x] > self.rows:  # gone: a new stream after a pause
                self.head[x] = -r.randint(0, self.rows)
                self.period[x] = r.choice((1, 1, 2, 2, 3))
                self.length[x] = r.randint(max(3, self.rows // 4), max(4, self.rows * 3 // 4))
                self.active[x] = r.random() < 0.8
            if r.random() < 0.15:  # a glyph in the stream changes
                self.chars[x][r.randrange(self.rows)] = r.choice(self.charset)

    def draw(self, grid: Grid, top: int = 0) -> None:
        for x in range(self.cols):
            if not self.active[x]:
                continue
            h, n = self.head[x], self.length[x]
            for d in range(n):
                y = h - d
                if 0 <= y < self.rows:
                    ch = self.chars[x][y]
                    if d == 0:
                        grid.set(x, top + y, ch, HEAD, 0, True)
                    elif d >= n * 2 // 3:
                        grid.set(x, top + y, ch, DIM, 0, False)
                    else:
                        grid.set(x, top + y, ch, BODY, 0, d < 3)


class Starfield(Saver):
    """Stars fly out from the middle: near stars are brighter and faster."""

    name = "starfield"

    def start(self) -> None:
        n = max(8, self.cols * self.rows // 22)
        self.stars = [self._new(True) for _ in range(n)]

    def _new(self, anywhere: bool = False) -> list[float]:
        r = self.rng
        return [r.uniform(-1, 1), r.uniform(-1, 1), r.uniform(0.15, 1.0) if anywhere else 1.0]

    def step(self) -> None:
        super().step()
        for i, s in enumerate(self.stars):
            s[2] -= 0.025 + (1.0 - s[2]) * 0.02
            if s[2] <= 0.06 or not self._visible(s):
                self.stars[i] = self._new()

    def _pos(self, s: list[float]) -> tuple[int, int]:
        return (int(self.cols / 2 + s[0] / s[2] * self.cols / 4), int(self.rows / 2 + s[1] / s[2] * self.rows / 4))

    def _visible(self, s: list[float]) -> bool:
        x, y = self._pos(s)
        return 0 <= x < self.cols and 0 <= y < self.rows

    def draw(self, grid: Grid, top: int = 0) -> None:
        far, mid, near = (".", "+", "*") if self.ascii else ("·", self.glyphs.bullet, "*")
        for s in sorted(self.stars, key=lambda s: -s[2]):  # far ones first, near ones paint over them
            x, y = self._pos(s)
            if not (0 <= x < self.cols and 0 <= y < self.rows):
                continue
            if s[2] > 0.6:
                grid.set(x, top + y, far, DIM, 0, False)
            elif s[2] > 0.3:
                grid.set(x, top + y, mid, HEAD, 0, False)
            else:
                grid.set(x, top + y, near, HEAD, 0, True)


REGISTRY: dict[str, Callable[..., Saver]] = {"rain": Rain, "starfield": Starfield}


def make(name: str, cols: int, rows: int, glyphs: GlyphSet, seed: int = 1) -> Saver:
    return REGISTRY[name](cols, rows, glyphs, seed)


def status_row(grid: Grid, y: int, x0: int, text: str) -> None:
    """The one line a saver always leaves: clock and "all clear since" (17.7: the time stays on screen)."""
    grid.set_run(x0, y, text[: max(0, grid.cols - x0)], HEAD, 0, False)
