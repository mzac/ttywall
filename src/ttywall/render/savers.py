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

import math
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
    fills = True  # covers the whole area over time (False: a figure that moves in it)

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


ACCENTS = (2, 3, 6, 5, 4, 7)  # console colours below 8 only (a lower half-block pixel is a background colour); no red: red means a problem


class Pixels:
    """A small line canvas that rasterises to cells. Half-block profiles get two pixels per cell (square pixels); the
    others one per cell, where a line is drawn with ``- | / \\`` by its slope (the cell is twice as tall as wide, so
    x is stretched by 2). Every pixel has a colour (<8) and a depth level (0 far .. 2 near)."""

    def __init__(self, cols: int, rows: int, half: bool) -> None:
        self.cols, self.rows, self.half = cols, rows, half
        self.w, self.h = (cols, rows * 2) if half else (cols, rows)
        self.px: dict[tuple[int, int], tuple[int, int, str]] = {}

    def line(self, x0: float, y0: float, x1: float, y1: float, colour: int, level: int) -> None:
        """A line between two points given in canvas pixels (x already stretched for the profile)."""
        ax, ay, bx, by = round(x0), round(y0), round(x1), round(y1)
        dx, dy = abs(bx - ax), abs(by - ay)
        n = max(dx, dy, 1)
        if self.half:
            ch = "#"
        else:
            sx, sy = (bx - ax), (by - ay) * 2  # cell geometry: one row is two columns
            ch = "-" if abs(sy) * 3 < abs(sx) else "|" if abs(sx) * 3 < abs(sy) else ("/" if (sx > 0) != (sy > 0) else "\\")
        for i in range(n + 1):
            x, y = ax + (bx - ax) * i // n, ay + (by - ay) * i // n
            if 0 <= x < self.w and 0 <= y < self.h:
                old = self.px.get((x, y))
                if old is None or level >= old[1]:
                    self.px[(x, y)] = (colour, level, ch)

    def paint(self, grid: Grid, top: int, glyphs: GlyphSet) -> None:
        if not self.half:
            for (x, y), (c, lv, ch) in self.px.items():
                grid.set(x, top + y, ch, c, 0, lv == 2)
            return
        cells: dict[tuple[int, int], list] = {}
        for (x, y), (c, _lv, _ch) in self.px.items():
            cells.setdefault((x, y // 2), [None, None])[y % 2] = c
        for (x, y), (up, low) in cells.items():
            if up is not None and up == low:
                grid.set(x, top + y, "\u2588", up, 0, False)
            elif up is not None:
                grid.set(x, top + y, "\u2580", up, 0 if low is None else low, False)
            else:
                grid.set(x, top + y, "\u2584", low, 0, False)


def _solid(name: str) -> tuple[list[tuple[float, float, float]], list[tuple[int, int]]]:
    if name == "cube":
        v = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
        e = [(a, b) for a in range(8) for b in range(a + 1, 8) if sum(p != q for p, q in zip(v[a], v[b])) == 1]
    elif name == "octahedron":
        v = [(1.3, 0, 0), (-1.3, 0, 0), (0, 1.3, 0), (0, -1.3, 0), (0, 0, 1.3), (0, 0, -1.3)]
        e = [(a, b) for a in range(6) for b in range(a + 1, 6) if v[a] != tuple(-c for c in v[b])]
    else:  # icosahedron
        t = (1 + 5 ** 0.5) / 2
        v = [(0, s1, s2 * t) for s1 in (-1, 1) for s2 in (-1, 1)]
        v += [(s1, s2 * t, 0) for s1 in (-1, 1) for s2 in (-1, 1)]
        v += [(s2 * t, 0, s1) for s1 in (-1, 1) for s2 in (-1, 1)]
        v = [(x * 0.8, y * 0.8, z * 0.8) for x, y, z in v]
        e = [(a, b) for a in range(12) for b in range(a + 1, 12)
             if abs(sum((p - q) ** 2 for p, q in zip(v[a], v[b])) - 2.56) < 0.05]
    return v, e


class Wireframe(Saver):
    """Vector art: a rotating wireframe solid (cube, octahedron, icosahedron), perspective projected; edges nearer to
    the viewer are brighter. Half-block profiles draw it with twice the vertical resolution."""

    name = "wireframe"
    fills = False
    PHASE = 360  # ticks per solid
    SOLIDS = ("cube", "octahedron", "icosahedron")

    def start(self) -> None:
        self.solids = {n: _solid(n) for n in self.SOLIDS}
        self.half = self.glyphs.half_blocks and not self.ascii
        self.spin = (self.rng.uniform(0.02, 0.04), self.rng.uniform(0.03, 0.05), self.rng.uniform(0.01, 0.02))

    def draw(self, grid: Grid, top: int = 0) -> None:
        name = self.SOLIDS[(self.tick // self.PHASE) % len(self.SOLIDS)]
        verts, edges = self.solids[name]
        k = self.tick % self.PHASE
        grow = min(1.0, k / 24, (self.PHASE - k) / 24)  # the solid grows in and shrinks out between two shapes
        cv = Pixels(self.cols, self.rows, self.half)
        sy = min(cv.h * 0.30, cv.w * (0.14 if self.half else 0.07)) * grow
        sx = sy if self.half else sy * 2
        ax, ay, az = (self.tick * s for s in self.spin)
        pts = []
        for x, y, z in verts:
            y, z = y * math.cos(ax) - z * math.sin(ax), y * math.sin(ax) + z * math.cos(ax)
            x, z = x * math.cos(ay) + z * math.sin(ay), -x * math.sin(ay) + z * math.cos(ay)
            x, y = x * math.cos(az) - y * math.sin(az), x * math.sin(az) + y * math.cos(az)
            f = 4.0 / (4.0 + z)  # perspective: z > 0 is away from the viewer
            pts.append((cv.w / 2 + x * f * sx, cv.h / 2 + y * f * sy, z))
        order = sorted(edges, key=lambda e: -(pts[e[0]][2] + pts[e[1]][2]))  # far edges first, near ones paint over
        for a, b in order:
            z = (pts[a][2] + pts[b][2]) / 2
            lv = 2 if z < -0.35 else 1 if z < 0.35 else 0
            cv.line(pts[a][0], pts[a][1], pts[b][0], pts[b][1], (2, 6, 7)[lv], lv)
        cv.paint(grid, top, self.glyphs)


# Flying home-lab hardware with little wings: our own art, nothing traced from any other work. Bodies are ASCII.
_BODIES = {
    "rack": (["+--------+", "|[==] ..o|", "+--------+"], ""),
    "tower": (["+-----+", "|[===]|", "| o   |", "+-----+"], ""),
    "floppy": (["+-----+", "|[ # ]|", "|     |", "+-----+"], ""),
    "terminal": (["+-------+", "| > _  o|", "+-------+", "  /___\\  "], ""),
    "switch": (["+-----------+", "|o o o o o o|", "+-----------+"], "~~~~"),
    "ups": (["+--------+", "|  UPS  o|", "| [####] |", "+--------+"], ""),
}
_LAYERS = ((DIM, 0.25, False), (6, 0.5, False), (HEAD, 0.8, True))  # colour, cells per tick, bold


class Flyby(Saver):
    """Hardware with wings crosses the screen left to right in three parallax layers over a sparse starfield; LEDs
    twinkle in green. Now and then a formation of floppies flies by. The UPS flies lowest and slowest."""

    name = "flyby"
    fills = False

    def start(self) -> None:
        r = self.rng
        self.stars = [(r.randrange(self.cols), r.randrange(self.rows), r.randrange(40)) for _ in range(max(4, self.cols * self.rows // 90))]
        self.objs: list[list] = []
        for _ in range(self.want()):
            self._spawn(r.uniform(-20, self.cols))

    def want(self) -> int:
        return max(2, min(9, self.cols * self.rows // 260))

    def _spawn(self, x: float, kind: str | None = None, layer: int | None = None, y: int | None = None) -> None:
        r = self.rng
        kind = kind or r.choice(list(_BODIES))
        layer = r.randrange(3) if layer is None else layer
        h = len(_BODIES[kind][0]) + 1
        if kind == "ups":
            layer, y = 0, self.rows - h
        elif y is None:
            y = r.randrange(max(1, self.rows - h + 1))
        speed = _LAYERS[layer][1] * (0.6 if kind == "ups" else r.uniform(0.85, 1.15))
        self.objs.append([x, y, kind, layer, speed, r.randrange(8)])

    def step(self) -> None:
        super().step()
        for o in self.objs:
            o[0] += o[4]
        self.objs = [o for o in self.objs if o[0] < self.cols + 2]
        r = self.rng
        if len(self.objs) < self.want() and r.random() < 0.25:
            self._spawn(-16.0)
        if r.random() < 1 / 700 and len(self.objs) < self.want() + 3:  # a formation of floppies
            y = r.randrange(max(1, self.rows - 8))
            layer = r.randrange(3)
            for i in range(3):
                self._spawn(-16.0 - i * 9, "floppy", layer, y + (i if i < 2 else 1) * 2)

    def draw(self, grid: Grid, top: int = 0) -> None:
        for x, y, ph in self.stars:
            on = (self.tick // 6 + ph) % 40 < 34
            if on:
                grid.set(x, top + y, "." if ph % 3 else "+", DIM, 0, False)
        for o in sorted(self.objs, key=lambda o: o[3]):  # far layers first
            x0, y0, kind, layer, _sp, ph = o
            body, trail = _BODIES[kind]
            colour, _s, bold = _LAYERS[layer]
            ox = int(x0)
            wings = (self.tick // 3 + ph) % 2
            h, w = len(body), len(body[0])
            cells: list[tuple[int, int, str, int, bool]] = []
            for j, line in enumerate(body):
                for i, ch in enumerate(line):
                    if ch == " ":
                        continue
                    if ch == "o":
                        led = (self.tick // 4 + ph + i) % 3 != 0  # a twinkling LED
                        cells.append((i + 1, j, "o" if led else ".", 2, led))
                    else:
                        cells.append((i + 1, j, ch, colour, bold))
            wy = 0 if wings == 0 else h - 1
            cells += [(0, wy, "\\" if wings == 0 else "/", colour, bold), (w + 1, wy, "/" if wings == 0 else "\\", colour, bold)]
            for i, ch in enumerate(reversed(trail)):
                cells.append((-1 - i, h // 2, ch, DIM, False))
            for i, j, ch, c, b in cells:
                grid.set(ox + i, top + y0 + j, ch, c, 0, b) if 0 <= y0 + j < self.rows else None


class Bounce(Saver):
    """The ``ttywall`` wordmark in a frame bounces off the edges and changes colour on each bounce."""

    name = "bounce"
    fills = False

    def start(self) -> None:
        self.w, self.h = 11, 3
        r = self.rng
        self.x = float(r.randrange(max(1, self.cols - self.w)))
        self.y = float(r.randrange(max(1, self.rows - self.h)))
        self.dx, self.dy = r.choice((-1, 1)) * 0.5, r.choice((-1, 1)) * 0.25
        self.colour = 0

    def step(self) -> None:
        super().step()
        self.x += self.dx
        self.y += self.dy
        hit = False
        if self.x <= 0 or self.x >= self.cols - self.w:
            self.dx, self.x, hit = -self.dx, min(max(self.x, 0.0), float(self.cols - self.w)), True
        if self.y <= 0 or self.y >= self.rows - self.h:
            self.dy, self.y, hit = -self.dy, min(max(self.y, 0.0), float(self.rows - self.h)), True
        if hit:
            self.colour += 1

    def draw(self, grid: Grid, top: int = 0) -> None:
        b = ("-", "|", "+", "+", "+", "+") if self.ascii else (lambda c: (c.h, c.v, c.tl, c.tr, c.bl, c.br))(self.glyphs.single)
        h, v, tl, tr, bl, br = b
        x, y, c = int(self.x), int(self.y), ACCENTS[self.colour % len(ACCENTS)]
        rows = (tl + h * 9 + tr, v + " ttywall " + v, bl + h * 9 + br)
        for j, line in enumerate(rows):
            if 0 <= y + j < self.rows:
                for i, ch in enumerate(line):
                    grid.set(x + i, top + y + j, ch, c, 0, j == 1 and 0 < i < 10)


class Life(Saver):
    """Conway's Game of Life on a torus: new cells bright, old ones dim; a new random start when it settles."""

    name = "life"
    STEP = 3  # ticks per generation

    def start(self) -> None:
        r = self.rng
        self.live = {(x, y): 0 for x in range(self.cols) for y in range(self.rows) if r.random() < 0.2}
        self.seen: list[int] = []
        self.gen = 0

    def step(self) -> None:
        super().step()
        if self.tick % self.STEP:
            return
        cnt: dict[tuple[int, int], int] = {}
        cols, rows = self.cols, self.rows
        for x, y in self.live:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if dx or dy:
                        k = ((x + dx) % cols, (y + dy) % rows)
                        cnt[k] = cnt.get(k, 0) + 1
        self.live = {k: self.live[k] + 1 if k in self.live else 0 for k, n in cnt.items() if n == 3 or (n == 2 and k in self.live)}
        self.gen += 1
        sig = hash(frozenset(self.live))
        if not self.live or sig in self.seen or self.gen > 500:
            self.start()
            return
        self.seen = (self.seen + [sig])[-8:]

    def draw(self, grid: Grid, top: int = 0) -> None:
        ch = "#" if self.ascii else "\u2588"
        for (x, y), age in self.live.items():
            grid.set(x, top + y, ch, HEAD if age == 0 else 6 if age < 4 else BODY if age < 12 else DIM, 0, age == 0)


class Pipes(Saver):
    """Three pipes grow in box-drawing glyphs and turn at random, each in its own colour; the picture is wiped when
    it is more than half full."""

    name = "pipes"
    fills = False
    FULL = 0.5
    MOVES = 3  # cells per tick
    _D = ((0, -1), (1, 0), (0, 1), (-1, 0))  # up, right, down, left

    def start(self) -> None:
        self.cells: dict[tuple[int, int], tuple[str, int]] = {}
        self.pipes = [self._new(i) for i in range(3)]

    def _new(self, i: int) -> list:
        r = self.rng
        return [r.randrange(self.cols), r.randrange(self.rows), r.randrange(4), ACCENTS[(i * 2 + self.rng.randrange(2)) % len(ACCENTS)]]

    def _glyph(self, a: int, b: int) -> str:
        c = ("-", "|", "+", "+", "+", "+") if self.ascii else (lambda c: (c.h, c.v, c.tl, c.tr, c.bl, c.br))(self.glyphs.single)
        h, v, tl, tr, bl, br = c
        if a == b:
            return h if a % 2 else v
        return {(1, 2): tr, (1, 0): br, (3, 2): tl, (3, 0): bl, (2, 1): bl, (2, 3): br, (0, 1): tl, (0, 3): tr}[(a, b)]

    def step(self) -> None:
        super().step()
        r = self.rng
        for _ in range(self.MOVES):
            for i, p in enumerate(self.pipes):
                x, y, d, col = p
                nd = d
                if r.random() < 0.18:
                    nd = (d + r.choice((1, 3))) % 4
                nx, ny = x + self._D[nd][0], y + self._D[nd][1]
                if not (0 <= nx < self.cols and 0 <= ny < self.rows):  # at the edge: turn, or start somewhere else
                    nd = (d + r.choice((1, 3))) % 4
                    nx, ny = x + self._D[nd][0], y + self._D[nd][1]
                    if not (0 <= nx < self.cols and 0 <= ny < self.rows):
                        self.pipes[i] = self._new(i)
                        continue
                self.cells[(x, y)] = (self._glyph(d, nd), col)
                p[0], p[1], p[2] = nx, ny, nd
        if len(self.cells) > self.cols * self.rows * self.FULL:
            self.start()

    def draw(self, grid: Grid, top: int = 0) -> None:
        for (x, y), (ch, c) in self.cells.items():
            grid.set(x, top + y, ch, c, 0, False)
        for x, y, _d, c in self.pipes:
            grid.set(x, top + y, "+" if self.ascii else self.glyphs.single.tl, HEAD, 0, True)


REGISTRY: dict[str, Callable[..., Saver]] = {
    "rain": Rain, "starfield": Starfield, "wireframe": Wireframe, "flyby": Flyby, "bounce": Bounce,
    "life": Life, "pipes": Pipes,
}


def make(name: str, cols: int, rows: int, glyphs: GlyphSet, seed: int = 1) -> Saver:
    return REGISTRY[name](cols, rows, glyphs, seed)


def status_row(grid: Grid, y: int, x0: int, text: str) -> None:
    """The one line a saver always leaves: clock and "all clear since" (17.7: the time stays on screen)."""
    grid.set_run(x0, y, text[: max(0, grid.cols - x0)], HEAD, 0, False)
