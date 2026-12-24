"""Text-mode screensavers (#89).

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

from ttywall.render import orbnet, scribenet
from ttywall.render.bignum import big_number, big_size, fit_best
from ttywall.render.cells import Canvas, Grid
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
    density = 1.0
    label = ""
    options: dict = {}  # external savers only: the values of their options_schema
    clock_text = ""  # the time of day, set by the caller before ``draw`` (only ``clock`` shows it); empty: a demo time from the ticks
    date_text = ""  # the date, set the same way (only ``clock`` shows it); empty: no date

    def __init__(self, cols: int, rows: int, glyphs: GlyphSet, seed: int = 1, density: float = 1.0, label: str = "") -> None:
        self.cols, self.rows, self.glyphs = max(1, cols), max(1, rows), glyphs
        self.density = max(0.2, min(1.0, density))  # hint from the byte budget: 1 = as designed, less = thin yourself out
        self.label = "".join(c for c in label if c.isprintable() and ord(c) < 127)[:12].strip()  # the display's name (ASCII only)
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
        self.active = [r.random() < 0.55 * self.density for _ in range(n)]
        self.head = [r.randint(-self.rows, self.rows * 2 // 3) for _ in range(n)]
        self.period = [r.choice((1, 1, 2, 2, 3)) for _ in range(n)]
        self.length = [r.randint(max(3, self.rows // 4), max(4, self.rows * 3 // 4)) for _ in range(n)]
        self.chars = [[r.choice(self.charset) for _ in range(self.rows)] for _ in range(n)]

    def step(self) -> None:
        super().step()
        r = self.rng
        for x in range(self.cols):
            if not self.active[x]:
                if r.random() < 0.01 * self.density:
                    self.active[x] = True
                continue
            if self.tick % self.period[x] == 0:
                self.head[x] += 1
            if self.head[x] - self.length[x] > self.rows:  # gone: a new stream after a pause
                self.head[x] = -r.randint(0, self.rows)
                self.period[x] = r.choice((1, 1, 2, 2, 3))
                self.length[x] = r.randint(max(3, self.rows // 4), max(4, self.rows * 3 // 4))
                self.active[x] = r.random() < 0.8 * self.density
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
        n = max(8, int(min(self.cols * self.rows // 22, 260) * self.density))  # thinned on big screens: it was 64 kB/s at 240x67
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


# The wordmark's letters as strokes on a 2 x 4 grid (our own single-line lettering), three units apart.
_STROKES = {
    "t": [((0, 0), (2, 0)), ((1, 0), (1, 4))],
    "y": [((0, 0), (1, 2)), ((2, 0), (1, 2)), ((1, 2), (1, 4))],
    "w": [((0, 0), (0.5, 4)), ((0.5, 4), (1, 1.5)), ((1, 1.5), (1.5, 4)), ((1.5, 4), (2, 0))],
    "a": [((0, 1), (2, 1)), ((2, 1), (2, 4)), ((2, 4), (0, 4)), ((0, 4), (0, 2.5)), ((0, 2.5), (2, 2.5))],
    "l": [((1, 0), (1, 4))],
}


def _wordmark(text: str = "ttywall", depth: float = 0.18) -> tuple[list[tuple[float, float, float]], list[tuple[int, int]]]:
    """The word as a front and a back copy of its strokes joined at every end point: an extruded wordmark. Width -2.2..2.2."""
    width = 3 * len(text) - 1
    k = 4.4 / width
    verts: list[tuple[float, float, float]] = []
    index: dict[tuple[float, float, float], int] = {}
    edges: list[tuple[int, int]] = []

    def vert(x: float, y: float, z: float) -> int:
        key = (x, y, z)
        if key not in index:
            index[key] = len(verts)
            verts.append(((x - width / 2) * k, (y - 2) * k, z))
        return index[key]

    for n, ch in enumerate(text):
        for (ax, ay), (bx, by) in _STROKES[ch]:
            pts = [(ax + 3 * n, ay), (bx + 3 * n, by)]
            f = [vert(x, y, -depth) for x, y in pts]
            b = [vert(x, y, depth) for x, y in pts]
            edges += [(f[0], f[1]), (b[0], b[1]), (f[0], b[0]), (f[1], b[1])]
    return verts, sorted({(min(a, b), max(a, b)) for a, b in edges})


def _solid(name: str) -> tuple[list[tuple[float, float, float]], list[tuple[int, int]]]:
    if name == "wordmark":
        return _wordmark()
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
    SOLIDS = ("cube", "octahedron", "icosahedron", "wordmark")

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
        if name == "wordmark":  # the lettering turns about its vertical axis and nods a little, so it stays readable
            ax, ay, az = 0.25 * math.sin(self.tick * 0.02), 0.9 * math.sin(self.tick * 0.03), 0.0
            sx, sy = sx * 1.2, sy * 1.2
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
        return max(2, int(min(9, self.cols * self.rows // 260) * self.density))

    def _body(self, kind: str) -> tuple[list[str], str]:
        if kind == "named":  # a terminal whose screen shows the display's name
            w = len(self.label) + 4
            return (["+" + "-" * w + "+", "| > " + self.label + " |", "+" + "-" * w + "+", " " * (w // 2 - 1) + "/___\\" + " " * (w - w // 2 - 3)], "")
        return _BODIES[kind]

    def _spawn(self, x: float, kind: str | None = None, layer: int | None = None, y: int | None = None) -> None:
        r = self.rng
        kind = kind or r.choice(list(_BODIES))
        layer = r.randrange(3) if layer is None else layer
        h = len(self._body(kind)[0]) + 1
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
        if self.label and r.random() < 1 / 900 and not any(o[2] == "named" for o in self.objs):  # a terminal showing the display's name
            self._spawn(-float(len(self.label) + 8), "named")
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
            body, trail = self._body(kind)
            colour, _s, bold = _LAYERS[layer]
            ox = int(x0)
            wings = (self.tick // 3 + ph) % 2
            h, w = len(body), len(body[0])
            cells: list[tuple[int, int, str, int, bool]] = []
            for j, line in enumerate(body):
                for i, ch in enumerate(line):
                    if ch == " ":
                        continue
                    if ch == "o" and kind != "named":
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
    """Conway's Game of Life on a torus: new cells bright, old ones dim; a new random start when it settles.
    Half-block profiles play it on twice as many rows (square pixels); the others one cell per cell."""

    name = "life"
    STEP = 3  # ticks per generation
    HALF_AGES = (7, 6, 2, 4)  # a lower pixel is a background colour (below 8): the grey of the cell version is blue here

    def start(self) -> None:
        r = self.rng
        self.half = self.glyphs.half_blocks and not self.ascii
        self.h = self.rows * 2 if self.half else self.rows
        self.live = {(x, y): 0 for x in range(self.cols) for y in range(self.h) if r.random() < 0.2}
        self.seen: list[int] = []
        self.gen = 0

    def step(self) -> None:
        super().step()
        if self.tick % self.STEP:
            return
        cnt: dict[tuple[int, int], int] = {}
        cols, rows = self.cols, self.h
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
        if self.half:
            cv = Pixels(self.cols, self.rows, True)
            for (x, y), age in self.live.items():
                cv.px[(x, y)] = (self.HALF_AGES[0 if age == 0 else 1 if age < 4 else 2 if age < 12 else 3], 0, "#")
            cv.paint(grid, top, self.glyphs)
            return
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


def _ramp(glyphs: GlyphSet, colours: tuple[tuple[int, int, bool], ...]) -> list[tuple[str, int, bool]]:
    """Shade glyph x colour steps from dark to bright, from the profile's own shades (stock linux has ``░ ▒ █``)."""
    sh = [c for i, c in enumerate(glyphs.shades) if i and c not in glyphs.shades[:i]]  # the distinct shades, no space
    return [(sh[min(len(sh) - 1, lv)], c, b) for lv, c, b in colours]


class Fire(Saver):
    """Classic heat-diffusion fire along the bottom: heat from the floor rises, cools and flickers; red, then amber,
    then white at the hottest. Heavy: half of the bottom of the screen changes every frame."""

    name = "fire"
    heavy = True
    fills = False
    LOW = ((0, 1, False), (1, 1, False), (2, 1, False), (0, 3, False), (1, 3, False), (2, 3, True), (3, 7, True))

    def start(self) -> None:
        self.fh = max(3, self.rows * 2 // 5)
        self.heat = [[0] * self.cols for _ in range(self.fh)]
        self.ramp = _ramp(self.glyphs, self.LOW)

    def step(self) -> None:
        super().step()
        r, h, fh = self.rng, self.heat, self.fh
        h[fh - 1] = [r.choice((0, 3, 5, 6, 6, 6)) if r.random() < 0.85 else 0 for _ in range(self.cols)]
        for y in range(fh - 1):
            below, row = h[y + 1], h[y]
            for x in range(self.cols):
                src = (below[x - 1] + below[x] + below[(x + 1) % self.cols] + h[min(fh - 1, y + 2)][x]) // 4
                row[x] = max(0, src - (1 if r.random() < 0.55 else 0) - (1 if y < fh // 2 and r.random() < 0.25 else 0))

    def draw(self, grid: Grid, top: int = 0) -> None:
        y0 = top + self.rows - self.fh
        n = len(self.ramp)
        for j, row in enumerate(self.heat):
            for x, v in enumerate(row):
                if v > 0:
                    ch, c, b = self.ramp[min(n - 1, v - 1)]
                    grid.set(x, y0 + j, ch, c, 0, b)


class Plasma(Saver):
    """Slow sine fields summed and mapped to shade and colour bands (blue, cyan, magenta): it moves slowly, so only
    the band edges change from one frame to the next. Heavy: it fills the screen."""

    name = "plasma"
    heavy = True
    BANDS = ((0, 4, False), (1, 4, False), (2, 4, False), (1, 6, False), (2, 6, False), (1, 5, False), (2, 5, False))

    def start(self) -> None:
        self.ramp = _ramp(self.glyphs, self.BANDS)
        self.ph = (self.rng.uniform(0, 6.28), self.rng.uniform(0, 6.28), self.rng.uniform(0, 6.28))

    def draw(self, grid: Grid, top: int = 0) -> None:
        t = self.tick * 0.03
        a, b, c = self.ph
        sx = [math.sin(x * 0.11 + t + a) for x in range(self.cols)]
        sy = [math.sin(y * 0.23 - t * 0.7 + b) for y in range(self.rows)]
        sd = [math.sin((d * 0.07) + t * 0.5 + c) for d in range(self.cols + self.rows)]
        n = len(self.ramp)
        for y in range(self.rows):
            for x in range(self.cols):
                v = (sx[x] + sy[y] + sd[x + y] + 3.0) / 6.0  # 0..1
                ch, col, bold = self.ramp[min(n - 1, int(v * n))]
                grid.set(x, top + y, ch, col, 0, bold)


class Maze(Saver):
    """A maze is carved with a recursive backtracker, solved with a visible path, then wiped for the next one."""

    name = "maze"
    HOLD = 40  # ticks the finished maze with its path stays

    def start(self) -> None:
        self.mw, self.mh = max(1, (self.cols - 1) // 2), max(1, (self.rows - 1) // 2)
        self.open: set[tuple[int, int]] = set()  # passage cells (in the (2m+1) grid)
        self.seen = {(0, 0)}
        self.stack = [(0, 0)]
        self.open.add((1, 1))
        self.path: list[tuple[int, int]] = []
        self.shown = 0
        self.hold = 0
        self.per = max(2, self.mw * self.mh // 150)  # carving steps per tick

    def _carve(self) -> None:
        r = self.rng
        x, y = self.stack[-1]
        nb = [(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
              if 0 <= x + dx < self.mw and 0 <= y + dy < self.mh and (x + dx, y + dy) not in self.seen]
        if not nb:
            self.stack.pop()
            return
        n = r.choice(nb)
        self.seen.add(n)
        self.open.add((2 * n[0] + 1, 2 * n[1] + 1))
        self.open.add((x + n[0] + 1, y + n[1] + 1))  # the wall between
        self.stack.append(n)

    def _solve(self) -> None:
        end = (self.mw - 1, self.mh - 1)
        parent: dict[tuple[int, int], tuple[int, int] | None] = {(0, 0): None}
        todo = [(0, 0)]
        while todo and end not in parent:
            x, y = todo.pop(0)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                n = (x + dx, y + dy)
                if n not in parent and (x + n[0] + 1, y + n[1] + 1) in self.open:
                    parent[n] = (x, y)
                    todo.append(n)
        cell, out = end, []
        while cell is not None and cell in parent:
            out.append(cell)
            cell = parent[cell]
        out.reverse()
        cells: list[tuple[int, int]] = []
        for a, b in zip(out, out[1:]):
            cells += [(2 * a[0] + 1, 2 * a[1] + 1), (a[0] + b[0] + 1, a[1] + b[1] + 1)]
        cells.append((2 * end[0] + 1, 2 * end[1] + 1))
        self.path = cells

    def step(self) -> None:
        super().step()
        if self.stack:
            for _ in range(self.per):
                if not self.stack:
                    break
                self._carve()
            if not self.stack:
                self._solve()
        elif self.shown < len(self.path):
            self.shown += 2
        else:
            self.hold += 1
            if self.hold > self.HOLD:
                self.start()

    def draw(self, grid: Grid, top: int = 0) -> None:
        wall = self.glyphs.shades[-1]
        w, h = 2 * self.mw + 1, 2 * self.mh + 1
        for y in range(h):
            for x in range(w):
                if (x, y) not in self.open:
                    grid.set(x, top + y, wall, DIM, 0, False)
        for x, y in self.path[: self.shown]:
            grid.set(x, top + y, ".", 3, 0, True)
        if self.stack:  # the carving head
            x, y = self.stack[-1]
            grid.set(2 * x + 1, top + 2 * y + 1, "+" if self.ascii else self.glyphs.bullet, HEAD, 0, True)


# ASCII fish drawn for this project: (facing right, facing left); a rare larger visitor. Eyes are ``o``/``O``.
_FISH = (
    (["><>"], ["<><"]),
    (["><(o>"], ["<o)><"]),
    (["><(((o>"], ["<o)))><"]),
)
_BIG = (["    __/\\_", "><_______o>", "    \\/ \\/"], ["_/\\__    ", "<o_______><", "\\/ \\/    "])


class Aquarium(Saver):
    """Small ASCII fish in several sizes and colours swim in both directions, bubbles rise, seaweed sways, and now and
    then a larger visitor crosses."""

    name = "aquarium"
    fills = False

    def start(self) -> None:
        r = self.rng
        self.fish: list[list] = []
        for _ in range(max(3, min(14, self.cols * self.rows // 130))):
            self._spawn(r.uniform(0, self.cols))
        self.bubbles: list[list[float]] = []
        self.weed = [(x, r.randint(2, max(3, self.rows // 3))) for x in range(3, self.cols - 2, max(5, self.cols // 12))]

    def _spawn(self, x: float | None = None, big: bool = False) -> None:
        r = self.rng
        kind = -1 if big else r.randrange(len(_FISH))
        d = r.choice((1, -1))
        art = (_BIG if big else _FISH[kind])[0 if d > 0 else 1]
        w = max(len(a) for a in art)
        if x is None:
            x = -float(w) if d > 0 else float(self.cols)
        y = r.randrange(1, max(2, self.rows - len(art) - 2))
        sp = r.uniform(0.15, 0.4) * (0.7 if big else 1)
        self.fish.append([x, y, kind, d, sp * d, r.choice((3, 6, 5, 2, 4, 7))])

    def step(self) -> None:
        super().step()
        r = self.rng
        for f in self.fish:
            f[0] += f[4]
        self.fish = [f for f in self.fish if -20 < f[0] < self.cols + 20]
        if len(self.fish) < max(3, min(14, self.cols * self.rows // 130)) and r.random() < 0.1:
            self._spawn()
        if r.random() < 1 / 900:
            self._spawn(big=True)
        if r.random() < 0.08:
            self.bubbles.append([float(r.randrange(self.cols)), float(self.rows - 1)])
        for b in self.bubbles:
            b[1] -= 0.4
        self.bubbles = [b for b in self.bubbles if b[1] >= 1]

    def draw(self, grid: Grid, top: int = 0) -> None:
        for x, hgt in self.weed:
            for j in range(hgt):
                y = self.rows - 1 - j
                grid.set(x + (1 if (j + self.tick // 8) % 2 else 0), top + y, "(" if j % 2 else ")", BODY, 0, False)
        for b in self.bubbles:
            y = int(b[1])
            grid.set(int(b[0]), top + y, "o" if y > self.rows // 2 else ".", 6, 0, False)
        for x, y, kind, d, _sp, col in self.fish:
            art = (_BIG if kind < 0 else _FISH[kind])[0 if d > 0 else 1]
            for j, line in enumerate(art):
                for i, ch in enumerate(line):
                    if ch != " " and 0 <= int(x) + i < self.cols and 0 <= y + j < self.rows:
                        grid.set(int(x) + i, top + y + j, ch, HEAD if ch == "o" else col, 0, kind < 0)


class Clock(Saver):
    """The time in big digits with the date under them, jumping to a new place every so often. The cheapest saver and a
    good quiet-night one; it shows the time itself."""

    name = "clock"
    fills = False
    DRIFT = 150  # ticks between two places

    def start(self) -> None:
        self.pos = (0.5, 0.5)
        self.colour = 0

    def step(self) -> None:
        super().step()
        if self.tick % self.DRIFT == 0:
            self.pos = (self.rng.random(), self.rng.random())
            self.colour += 1

    def draw(self, grid: Grid, top: int = 0) -> None:
        text = "".join(c for c in self.clock_text if c in "0123456789:") or "%02d:%02d" % (12 + self.tick // 600, self.tick // 10 % 60)
        ampm = next((m for m in ("AM", "PM") if m in self.clock_text.upper()), "")  # 12 h format: the suffix in small text
        sw = len(ampm) + 1 if ampm else 0
        date = "".join(c for c in self.date_text if c.isprintable() and ord(c) < 127).strip()
        k, st = fit_best(text, self.cols * 3 // 4 - sw, self.rows * 2 // 3, self.glyphs, 3)
        col = ACCENTS[self.colour % len(ACCENTS)]
        if not k:
            small = f"{text} {ampm}".strip()
            if date and len(small) + 2 + len(date) <= self.cols:
                small += "  " + date
            x, y = int(self.pos[0] * max(0, self.cols - len(small))), int(self.pos[1] * max(0, self.rows - 1))
            grid.set_run(x, top + y, small, col, 0, True)
            return
        w, h = big_size(text, self.glyphs, k, st)
        date = date if len(date) <= self.cols else ""
        below = min(2, max(0, self.rows - h)) if date else 0  # rows for the date: a blank one and the text, or the text alone
        span = max(w + sw, len(date) if below else 0)
        x, y = int(self.pos[0] * max(0, self.cols - span)), int(self.pos[1] * max(0, self.rows - h - below))
        x += (span - w - sw) // 2  # a date wider than the digits: the digits sit centred over it
        if below:
            left = x + (w + sw - len(date)) // 2
            grid.set_run(max(0, min(self.cols - len(date), left)), top + y + h + below - 1, date, col, 0, False)
        big_number(Canvas(grid, x, top + y, w, h, self.glyphs), 0, 0, text, col, k, style=st)
        if ampm:
            grid.set_run(x + w + 1, top + y + h - 1, ampm, col, 0, True)


class Fireworks(Saver):
    """Rockets climb and burst into sparks that fall and fade: bright, then plain, then a dim dot. No red (red means a
    problem)."""

    name = "fireworks"
    fills = False

    def start(self) -> None:
        self.rockets: list[list] = []  # x, y, burst height, colour
        self.sparks: list[list] = []  # x, y, vx, vy, age, life, colour
        self.max_rockets = max(1, int(min(6, 2 + self.cols * self.rows // 3000) * self.density))
        self._launch()

    def _launch(self) -> None:
        r = self.rng
        x = r.uniform(self.cols * 0.1, self.cols * 0.9)
        burst = r.uniform(self.rows * 0.15, self.rows * 0.55)
        self.rockets.append([x, float(self.rows - 1), burst, r.choice(ACCENTS)])

    def _burst(self, x: float, y: float, colour: int) -> None:
        r = self.rng
        reach = max(0.25, min(1.1, self.rows / 40))  # rows per tick at the start
        n = max(8, int(min(48, 8 + self.rows) * self.density))
        for i in range(n):
            a = 6.2832 * i / n + r.uniform(-0.15, 0.15)
            v = reach * r.uniform(0.45, 1.0)
            self.sparks.append([x, y, math.cos(a) * v * 2, math.sin(a) * v, 0, r.randint(10, 20), colour])

    def step(self) -> None:
        super().step()
        climb = max(0.3, min(1.2, self.rows / 45))
        flying = []
        for o in self.rockets:
            o[1] -= climb
            if o[1] <= o[2]:
                self._burst(o[0], o[1], o[3])
            else:
                flying.append(o)
        self.rockets = flying
        for s in self.sparks:
            s[0] += s[2]
            s[1] += s[3]
            s[2] *= 0.9
            s[3] = s[3] * 0.9 + 0.04  # drag, then gravity wins
            s[4] += 1
        self.sparks = [s for s in self.sparks if s[4] < s[5] and s[1] < self.rows]
        if len(self.rockets) < self.max_rockets and (not (self.rockets or self.sparks) or self.rng.random() < 0.08 * self.density):
            self._launch()

    def draw(self, grid: Grid, top: int = 0) -> None:
        dot = "." if self.ascii else "\u00b7"
        for x, y, vx, _vy, age, life, col in self.sparks:
            ix, iy = math.floor(x), math.floor(y)
            if not (0 <= ix < self.cols and 0 <= iy < self.rows):
                continue
            if age * 3 < life:
                grid.set(ix, top + iy, "*", col, 0, True)
            elif age * 3 < life * 2:
                grid.set(ix, top + iy, "+", col, 0, False)
            else:
                grid.set(ix, top + iy, dot, DIM, 0, False)
        for x, y, _burst, col in self.rockets:
            ix, iy = int(x), int(y)
            if 0 <= iy < self.rows:
                grid.set(ix, top + iy, "^", HEAD, 0, True)
            if 0 <= iy + 1 < self.rows:
                grid.set(ix, top + iy + 1, "|", col, 0, False)


class Snow(Saver):
    """Snow falls with a gentle sway, piles up on the bottom, and when the drift is deep it melts away again."""

    name = "snow"
    fills = False

    def start(self) -> None:
        self.want = max(4, int(min(160, self.cols * self.rows // 45) * self.density))
        self.flakes = [self._new(True) for _ in range(self.want)]
        self.pile = [0.0] * self.cols  # depth in rows, per column
        self.deep = max(2.0, self.rows / 5)
        self.melting = False

    def _new(self, anywhere: bool = False) -> list[float]:
        r = self.rng
        near = r.randrange(3)  # 0 far (small, slow), 2 near
        return [r.uniform(0, self.cols), r.uniform(0, self.rows - 1) if anywhere else 0.0,
                0.12 + 0.1 * near + r.uniform(0, 0.05), near, r.uniform(0, 6.28)]

    def step(self) -> None:
        super().step()
        pile, cols = self.pile, self.cols
        for i, f in enumerate(self.flakes):
            f[0] = (f[0] + math.sin(self.tick * 0.08 + f[4]) * 0.18) % cols
            f[1] += f[2]
            x = min(cols - 1, int(f[0]))
            if f[1] >= self.rows - 1 - pile[x]:
                if not self.melting:
                    x = min((x, max(0, x - 1), min(cols - 1, x + 1)), key=lambda c: pile[c])  # slides to the lowest side
                    pile[x] += 0.5
                    if pile[x] >= self.deep:
                        self.melting = True
                self.flakes[i] = self._new()
        if self.melting and self.tick % 3 == 0:
            self.pile = [max(0.0, h - 0.25) for h in self.pile]
            self.melting = any(self.pile)

    def draw(self, grid: Grid, top: int = 0) -> None:
        glyph = ("." if self.ascii else "\u00b7", "+", "*")
        for x, y, _sp, near, _ph in self.flakes:
            grid.set(min(self.cols - 1, int(x)), top + min(self.rows - 1, int(y)), glyph[int(near)],
                     DIM if near == 0 else HEAD, 0, near == 2)
        shades = self.glyphs.shades
        for x, h in enumerate(self.pile):
            full = int(h)
            for j in range(min(full, self.rows)):
                grid.set(x, top + self.rows - 1 - j, shades[-1], HEAD, 0, False)
            if h > full and full < self.rows:
                grid.set(x, top + self.rows - 1 - full, shades[2] if h - full >= 0.5 else shades[1], HEAD, 0, False)


class Boids(Saver):
    """A flock: each bird keeps its distance, matches its neighbours' heading and drifts to their middle (Reynolds'
    three rules). Drawn as an arrow head pointing where it flies; the screen wraps around."""

    name = "boids"
    fills = False
    SEE, NEAR = 14.0, 3.5  # neighbourhood and personal space, in columns (a row counts as two)

    def start(self) -> None:
        r = self.rng
        n = max(5, int(min(60, self.cols * self.rows // 220) * self.density))
        # x, y (in columns: a row is two), vx, vy, colour
        self.birds = [[r.uniform(0, self.cols), r.uniform(0, self.rows * 2), r.uniform(-0.6, 0.6), r.uniform(-0.6, 0.6),
                       (6, 3, 7)[i % 3]] for i in range(n)]

    def step(self) -> None:
        super().step()
        r, w, h = self.rng, float(self.cols), float(self.rows * 2)
        see2, near2 = self.SEE ** 2, self.NEAR ** 2
        new = []
        for i, (x, y, vx, vy, col) in enumerate(self.birds):
            n, cx, cy, ax, ay, sx, sy = 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
            for j, o in enumerate(self.birds):
                if i == j:
                    continue
                dx = (o[0] - x + w / 2) % w - w / 2
                dy = (o[1] - y + h / 2) % h - h / 2
                d2 = dx * dx + dy * dy
                if d2 < see2:
                    n += 1
                    cx, cy, ax, ay = cx + dx, cy + dy, ax + o[2], ay + o[3]
                    if d2 < near2:
                        sx, sy = sx - dx, sy - dy
            if n:
                vx += cx / n * 0.004 + (ax / n - vx) * 0.06 + sx * 0.03
                vy += cy / n * 0.004 + (ay / n - vy) * 0.06 + sy * 0.03
            vx += r.uniform(-0.03, 0.03)
            vy += r.uniform(-0.03, 0.03)
            speed = math.hypot(vx, vy) or 0.001
            k = max(0.35, min(0.8, speed)) / speed
            vx, vy = vx * k, vy * k
            new.append([(x + vx) % w, (y + vy) % h, vx, vy, col])
        self.birds = new

    def draw(self, grid: Grid, top: int = 0) -> None:
        for x, y, vx, vy, col in self.birds:
            ch = (">" if vx > 0 else "<") if abs(vx) >= abs(vy) else ("v" if vy > 0 else "^")
            grid.set(min(self.cols - 1, int(x)), top + min(self.rows - 1, int(y / 2)), ch, col, 0, True)


class Polylines(Saver):
    """Closed lines whose corners bounce off the edges, each leaving a short trail of its earlier shapes: the newest
    bright, the older ones plain. Half-block profiles draw them with twice the vertical resolution."""

    name = "polylines"
    fills = False
    CORNERS = 4
    TRAIL = 4  # shapes of a line on screen
    EVERY = 4  # ticks between two kept shapes

    def start(self) -> None:
        r = self.rng
        self.half = self.glyphs.half_blocks and not self.ascii
        self.w, self.h = self.cols, self.rows * 2 if self.half else self.rows
        fast = max(0.4, min(2.0, self.w / 100))
        self.trail = max(2, int(round(self.TRAIL * self.density)))
        self.shapes = []  # [corners [x, y, vx, vy], earlier outlines, colour]
        for i in range(2 if self.cols * self.rows >= 4000 else 1):
            corners = [[r.uniform(0, self.w - 1), r.uniform(0, self.h - 1), r.choice((-1, 1)) * r.uniform(0.35, 1.0) * fast,
                        r.choice((-1, 1)) * r.uniform(0.15, 0.5) * fast] for _ in range(self.CORNERS)]
            self.shapes.append([corners, [], (6, 5)[i]])

    def step(self) -> None:
        super().step()
        for corners, old, _colour in self.shapes:
            if self.tick % self.EVERY == 0:
                old.append([(c[0], c[1]) for c in corners])
                del old[: -(self.trail - 1)]
            for c in corners:
                for axis, size in ((0, self.w), (1, self.h)):
                    c[axis] += c[axis + 2]
                    if not 0 <= c[axis] <= size - 1:  # off the edge: come back
                        c[axis] = min(max(c[axis], 0.0), float(size - 1))
                        c[axis + 2] = -c[axis + 2]

    def draw(self, grid: Grid, top: int = 0) -> None:
        cv = Pixels(self.cols, self.rows, self.half)
        for corners, old, colour in self.shapes:
            outlines = [(o, 0 if i < len(old) // 2 else 1) for i, o in enumerate(old)]
            for pts, level in outlines + [([(c[0], c[1]) for c in corners], 2)]:
                for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
                    cv.line(ax, ay, bx, by, colour, level)
        cv.paint(grid, top, self.glyphs)


class Ant(Saver):
    """Langton's ant, up to three of them on a torus, each in its own colour: on an empty cell turn right and paint it,
    on a painted one turn left and clear it, then walk one cell. After a while the chaos turns into a "highway". The
    screen is cleared when a third of it is painted. Half-block profiles have twice as many rows."""

    name = "ant"
    fills = False
    STEPS = 4  # steps of each ant per tick
    LIMIT = 4000  # ticks before a new start (a highway on a torus never fills the screen quickly)
    _D = ((0, -1), (1, 0), (0, 1), (-1, 0))

    def start(self) -> None:
        r = self.rng
        self.half = self.glyphs.half_blocks and not self.ascii
        self.h = self.rows * 2 if self.half else self.rows
        n = max(1, int(round(min(3, 1 + self.cols * self.rows // 1500) * self.density)))
        self.painted: dict[tuple[int, int], int] = {}
        self.ants = [[r.randrange(self.cols // 4, self.cols * 3 // 4 + 1) % self.cols,
                      r.randrange(self.h // 4, self.h * 3 // 4 + 1) % self.h, r.randrange(4), (6, 2, 5)[i]] for i in range(n)]
        self.age = 0

    def step(self) -> None:
        super().step()
        self.age += 1
        painted = self.painted
        for _ in range(self.STEPS):
            for a in self.ants:
                key = (a[0], a[1])
                if key in painted:
                    del painted[key]
                    a[2] = (a[2] - 1) % 4
                else:
                    painted[key] = a[3]
                    a[2] = (a[2] + 1) % 4
                a[0] = (a[0] + self._D[a[2]][0]) % self.cols
                a[1] = (a[1] + self._D[a[2]][1]) % self.h
        if self.age >= self.LIMIT or len(painted) * 3 > self.cols * self.h:
            self.start()

    def draw(self, grid: Grid, top: int = 0) -> None:
        if self.half:
            cv = Pixels(self.cols, self.rows, True)
            for k, colour in self.painted.items():
                cv.px[k] = (colour, 0, "#")
            for x, y, _d, _c in self.ants:
                cv.px[(x, y)] = (HEAD, 0, "#")
            cv.paint(grid, top, self.glyphs)
            return
        ch = "#" if self.ascii else "\u2588"
        for (x, y), colour in self.painted.items():
            grid.set(x, top + y, ch, colour, 0, False)
        for x, y, _d, _c in self.ants:
            grid.set(x, top + y, "@", HEAD, 0, True)


def _bubble(a: list[int]):
    for end in range(len(a) - 1, 0, -1):
        for i in range(end):
            if a[i] > a[i + 1]:
                a[i], a[i + 1] = a[i + 1], a[i]
                yield i, i + 1


def _shell(a: list[int]):
    gap = len(a) // 2
    while gap:
        for i in range(gap, len(a)):
            j = i
            while j >= gap and a[j - gap] > a[j]:
                a[j - gap], a[j] = a[j], a[j - gap]
                yield j - gap, j
                j -= gap
        gap //= 2


def _quick(a: list[int]):
    todo = [(0, len(a) - 1)]
    while todo:
        lo, hi = todo.pop()
        if lo >= hi:
            continue
        pivot, at = a[hi], lo
        for i in range(lo, hi):
            if a[i] < pivot:
                a[i], a[at] = a[at], a[i]
                yield i, at
                at += 1
        a[at], a[hi] = a[hi], a[at]
        yield at, hi
        todo += [(lo, at - 1), (at + 1, hi)]


def _heap(a: list[int]):
    def sift(root: int, end: int):
        while 2 * root + 1 < end:
            child = 2 * root + 1
            if child + 1 < end and a[child + 1] > a[child]:
                child += 1
            if a[root] >= a[child]:
                return
            a[root], a[child] = a[child], a[root]
            yield root, child
            root = child

    for start in range(len(a) // 2 - 1, -1, -1):
        yield from sift(start, len(a))
    for end in range(len(a) - 1, 0, -1):
        a[0], a[end] = a[end], a[0]
        yield 0, end
        yield from sift(0, end)


_SORTS = (("quick sort", _quick), ("heap sort", _heap), ("shell sort", _shell), ("bubble sort", _bubble))


class Sort(Saver):
    """A shuffled bar chart is put in order by a sorting algorithm (quick, heap, shell, bubble sort in turn); the two
    bars being moved are bright, a sorted chart turns green, rests, and is shuffled again."""

    name = "sort"
    fills = True
    RUN = 250  # about how many ticks one sort takes
    HOLD = 25  # ticks the sorted chart stays

    def start(self) -> None:
        self.algorithm = self.rng.randrange(len(_SORTS))
        self.step_w = 2 if self.cols < 120 else 3  # a bar and its gap
        self.n = max(2, self.cols // self.step_w)
        self.room = max(2, self.rows - 1)  # the top row names the algorithm
        self._shuffle()

    def _shuffle(self) -> None:
        self.values = [1 + i * (self.room * 2 - 1) // (self.n - 1) for i in range(self.n)]  # in half rows
        self.rng.shuffle(self.values)
        fn = _SORTS[self.algorithm][1]
        self.per = max(1, sum(1 for _ in fn(list(self.values))) // self.RUN)
        self.work = fn(self.values)
        self.active: tuple[int, ...] = ()
        self.hold = 0

    def step(self) -> None:
        super().step()
        if self.hold:
            self.hold += 1
            if self.hold > self.HOLD:
                self.algorithm = (self.algorithm + 1) % len(_SORTS)
                self._shuffle()
            return
        for _ in range(self.per):
            move = next(self.work, None)
            if move is None:
                self.hold, self.active = 1, ()
                return
            self.active = move

    def draw(self, grid: Grid, top: int = 0) -> None:
        full = "#" if self.ascii else "\u2588"
        half = self.glyphs.half_blocks and not self.ascii
        base = top + self.rows - 1
        width = self.step_w - 1
        left = (self.cols - (self.n * self.step_w - 1)) // 2
        for i, v in enumerate(self.values):
            colour = BODY if self.hold else HEAD if i in self.active else 6
            rows = v // 2 if half else (v + 1) // 2
            x = left + i * self.step_w
            for dx in range(width):
                for j in range(rows):
                    grid.set(x + dx, base - j, full, colour, 0, i in self.active)
                if half and v % 2 and rows < self.room:
                    grid.set(x + dx, base - rows, "\u2584", colour, 0, i in self.active)
        grid.set_run(0, top, _SORTS[self.algorithm][0][: self.cols], DIM, 0, False)


class Scribe(Saver):
    """A small network learns to write (#889): the text version of the client's ``scribe``. A teacher shows a character
    of a script that does not exist; the network, trained while it runs, writes it again and again (the older
    attempts dim) until it has it. Now and then it makes one up from two it knows (magenta), and after every few new
    characters it writes all it knows in one line. A dot is half a cell on half-block profiles, else a cell."""

    name = "scribe"
    fills = False
    TEACH = 8  # ticks the teacher takes
    ATTEMPT = 30  # ticks to write a character once
    LEARN = 16  # training steps a tick
    MIN_TRIES, MAX_TRIES, GOOD = 5, 12, 0.04
    KNOWN = 9
    DREAM_EVERY, LINE_EVERY, LINE_MIN = 3, 4, 5
    LINE_TICKS = 40
    AGES = ((8, 0), (40, 1), (75, 2), (100, 3))  # ticks since the pen was there -> how bright, newest first

    def start(self) -> None:
        self.net = scribenet.Net(self.rng)
        self.feats = [scribenet.features((i + 0.5) / scribenet.N) for i in range(scribenet.N)]
        self.half = self.glyphs.half_blocks and not self.ascii
        self.known: list = []  # (output layer, samples), oldest first
        self.lessons = self.added = self.line = 0
        self.script: set = set()
        self.lesson()

    def lesson(self) -> None:
        self.lessons += 1
        self.dream = bool(self.lessons % (self.DREAM_EVERY + 1) == 0 and len(self.known) >= 2)
        if self.dream:  # across like one, up and down like the other; it keeps what it writes
            a, b = self.rng.sample(self.known, 2)
            self.head = [list(a[0][0]), list(b[0][1]), list(a[0][2])]
            self.target: list = [None] * scribenet.N
        else:
            self.target = scribenet.glyph(self.rng)
            self.head = scribenet.Net.head(self.rng)
            if self.known:  # it starts from something it knows, and has to change its mind
                self.head = [[0.6 * v for v in row] for row in self.rng.choice(self.known)[0]]
        self.err, self.tries = 0.2, 0
        self.at = 0 if self.dream else -self.TEACH
        self.lit: dict[tuple[int, int], int] = {}  # dot -> tick the pen was there
        # the character's square; a dot is about as high as wide (two of them a row)
        self.size = max(2.0, min(self.rows - 1, (self.cols - 2) // 2) * 0.9)
        self.ox = self.cols / 2 + (self.rng.random() - 0.5) * max(0.0, self.cols - 2 * self.size - 4)
        self.ghost: list = []  # the teacher's dots, in the order of writing
        for (ax, ay, ap), (bx, by, bp) in zip(*((self.target, self.target[1:]) if not self.dream else ([], []))):
            if ap > 0.13 and bp > 0.13:
                self.ghost.append(self.dots(ax, ay, bx, by, self.ox, self.rows, self.size))

    def dots(self, ax: float, ay: float, bx: float, by: float, ox: float, oy: float, size: float) -> list:
        clamp = lambda v: max(-1.1, min(1.1, v))  # noqa: E731
        x0, y0 = int(ox + clamp(ax) * size), int(oy + clamp(ay) * size)
        x1, y1 = int(ox + clamp(bx) * size), int(oy + clamp(by) * size)
        n = max(abs(x1 - x0), abs(y1 - y0), 1)
        return [(x0 + (x1 - x0) * i // n, y0 + (y1 - y0) * i // n) for i in range(n + 1)]

    def write_line(self) -> None:
        """All it knows side by side, from what the network answers now."""
        n = len(self.known)
        cell = self.cols / n
        size = max(1.0, min(cell * 0.45, self.rows * 0.8))
        self.script = set()
        for i, (head, _) in enumerate(self.known):
            pts = [self.net.out(f, head) for f in self.feats]
            for (ax, ay, ap), (bx, by, bp) in zip(pts, pts[1:]):
                if ap > 0.13 and bp > 0.13:
                    self.script.update(self.dots(ax, ay, bx, by, cell * (i + 0.5), self.rows, size))
        self.line, self.added = self.LINE_TICKS, 0

    def learn(self) -> None:
        for _ in range(self.LEARN):
            i = self.rng.randrange(scribenet.N)
            if self.known and (self.dream or self.rng.random() < 0.25):
                head, target = self.rng.choice(self.known)
                self.net.learn(self.feats[i], head, target[i], 0.15, 0.06)
            elif not self.dream:
                rate = 0.3 * min(1.0, 0.2 + 0.2 * self.tries)
                e = self.net.learn(self.feats[i], self.head, self.target[i], rate, 0.06)
                self.err += (e - self.err) * 0.02

    def step(self) -> None:
        super().step()
        if self.line:
            self.line -= 1
            if not self.line:
                self.lesson()
            return
        self.at += 1
        if self.at < 0:
            return
        self.learn()
        if self.at >= self.ATTEMPT + 3:
            self.at, self.tries = 0, self.tries + 1
            good = math.sqrt(self.err) < self.GOOD and self.tries >= self.MIN_TRIES
            if self.dream or good or self.tries >= self.MAX_TRIES:
                if self.dream:
                    self.target = [self.net.out(f, self.head) for f in self.feats]
                self.known = (self.known + [(self.head, self.target)])[-self.KNOWN :]
                self.added += 1
                if self.added >= self.LINE_EVERY and len(self.known) >= self.LINE_MIN:
                    self.write_line()
                else:
                    self.lesson()
            return
        if self.at >= self.ATTEMPT:
            return
        pts = [self.net.out(scribenet.features((self.at + k / 4) / self.ATTEMPT), self.head) for k in range(5)]
        for (ax, ay, ap), (bx, by, bp) in zip(pts, pts[1:]):
            if ap > 0.13 and bp > 0.13:
                for dot in self.dots(ax, ay, bx, by, self.ox, self.rows, self.size):
                    self.lit[dot] = self.tick

    def draw(self, grid: Grid, top: int = 0) -> None:
        # (fg, bold) from the newest light to the oldest, then the teacher's trace
        light = ((7, True), (5, True) if self.dream else (6, True), (5, False) if self.dream else (6, False), (DIM, False))
        dots: dict[tuple[int, int], int] = {}  # dot -> index into ``inks``; lower is stronger
        inks = light + ((DIM, False), (3, True))
        if self.line:
            dots = dict.fromkeys(self.script, 5)
        else:
            shown = len(self.ghost) if self.at >= 0 else len(self.ghost) * (self.at + self.TEACH + 1) // self.TEACH
            for part in self.ghost[: max(0, shown)]:
                dots.update(dict.fromkeys(part, 4))
            for dot, when in self.lit.items():
                age = self.tick - when
                for limit, ink in self.AGES:
                    if age < limit:
                        dots[dot] = ink
                        break
        cells: dict[tuple[int, int], list] = {}
        for (x, y), ink in dots.items():
            if 0 <= x < self.cols and 0 <= y < self.rows * 2:
                cells.setdefault((x, y // 2), [None, None])[y % 2] = ink
        for (x, y), (up, low) in cells.items():
            ink = min(v for v in (up, low) if v is not None)
            colour, bold = inks[ink]
            if ink == 4:
                ch = "." if self.ascii else "\u00b7"
            elif self.half:
                ch = "\u2588" if up is not None and low is not None else "\u2580" if up is not None else "\u2584"
            elif self.ascii:
                ch = "#" if ink in (0, 1, 5) else "+" if ink == 2 else ":"
            else:
                ch = "\u2588" if ink in (0, 1, 5) else "\u2592" if ink == 2 else "\u2591"
            grid.set(x, top + y, ch, colour, 0, bold)


class Orb(Saver):
    """A sphere of units is a memory that recalls (#892): the text version of the client's ``orb``, with fewer units.
    Cyan capitals are on, magenta crosses are off, near units larger. From one spot a band of doubt goes round, behind
    it the recalled pattern stands; if the measured overlap says so the units flash white from that spot on, else the
    middle and the sphere dim and it tries again."""

    name = "orb"
    fills = False
    CALM = 40  # ticks between two thoughts
    THINK = 36  # ticks the band takes
    BAND = 0.95  # its width, radians
    SETTLE, WAVE, DOUBT = 8, 6, 12
    TURN = 300  # ticks for one turn

    def start(self) -> None:
        self.r = max(2.0, min(self.rows / 2 - 0.6, self.cols / 4 - 1))  # a cell is about twice as high as wide
        pts = orbnet.sphere(max(24, min(260, int(self.r * self.r * 2.6))))
        self.net = orbnet.Memory(self.rng, pts, 4)
        self.white: set = set()
        self.ang = [0.0] * len(pts)
        self.cur = self.target = self.recalls = 0
        self.cue = self.net.pat[0]
        self.g = 1.4
        self.outcome = ""
        self.phase, self.at = "calm", self.CALM // 2

    def begin(self, retry: bool = False) -> None:
        rng, net = self.rng, self.net
        if not retry:
            self.target = rng.choice([k for k in range(len(net.pat)) if k != self.cur])
        tp = net.pat[self.target]
        if retry or rng.random() >= 0.25:
            self.cue, self.g = tp, 1.4
        else:  # a damaged cue, and a weak one
            self.cue, self.g = [-v if rng.random() < 0.3 else v for v in tp], 0.75
        q = net.pts[rng.randrange(net.n)]
        self.ang = [math.acos(max(-1.0, min(1.0, sum(a * b for a, b in zip(p, q))))) for p in net.pts]
        self.phase, self.at = "think", 0

    def some(self, units: list, count: int, temperature: float, g: float) -> None:
        for _ in range(count if units else 0):
            self.net.decide(self.rng.choice(units), temperature, self.cue, g)

    def step(self) -> None:
        super().step()
        self.at += 1
        net, everyone = self.net, range(self.net.n)
        self.white = set()
        if self.phase == "calm":
            self.some(everyone, max(1, net.n // 60), 0.3, 0.0)
            if self.at >= self.CALM:
                self.begin()
        elif self.phase == "think":
            front = self.at * (math.pi + self.BAND) / self.THINK
            band = [i for i in everyone if front - self.BAND < self.ang[i] <= front]
            behind = [i for i in everyone if self.ang[i] <= front - self.BAND]
            self.some(band, len(band) // 3, 0.9, 0.3)
            self.some(behind, len(behind) // 2, 0.12, self.g)
            if self.at >= self.THINK:
                for i in everyone:  # the last of them, once each
                    net.decide(i, 0.12, self.cue, self.g)
                self.phase, self.at = "settle", 0
        elif self.phase == "settle":  # the cue is gone: does it hold what it has by itself?
            self.some(everyone, net.n // 3, 0.15, 0.0)
            if self.at >= self.SETTLE:
                self.judge()
        elif self.phase == "wave":
            front = self.at * math.pi / self.WAVE
            self.white = {i for i in everyone if front - math.pi / self.WAVE - 0.2 < self.ang[i] <= front}
            if self.at > self.WAVE:
                self.phase, self.at = "calm", 0
                if self.recalls % 3 == 0:
                    net.forget(self.rng.choice([k for k in range(len(net.pat)) if k != self.cur]))
        else:  # doubt: a shiver, then again
            self.some(everyone, net.n // 8, 0.6 if 2 < self.at < 6 else 0.15, 0.0)
            if self.at >= self.DOUBT:
                self.begin(retry=True)

    def judge(self) -> None:
        self.outcome = self.net.verdict(self.target)
        self.at = 0
        if self.outcome == "recalled":
            self.cur, self.phase = self.target, "wave"
            self.recalls += 1
        else:
            self.phase = "doubt"

    def draw(self, grid: Grid, top: int = 0) -> None:
        cx, cy, r = self.cols / 2, self.rows / 2, self.r
        a = self.tick * 6.283 / self.TURN
        ca, sa, cl, sl = math.cos(a), math.sin(a), math.cos(0.45), math.sin(0.45)
        miss = self.phase == "doubt" and self.at < 8
        cells: dict[tuple[int, int], tuple] = {(int(cx), int(cy)): (0.0, "*", DIM if miss else 6 if self.phase == "calm" else 15)}
        for i, (x, y, z) in enumerate(self.net.pts):
            x1, z1 = x * ca + z * sa, -x * sa + z * ca
            y2, z2 = y * cl - z1 * sl, y * sl + z1 * cl
            col, row = int(cx + 2 * r * x1), int(cy - r * y2)
            if 0 <= col < self.cols and 0 <= row < self.rows and z2 > cells.get((col, row), (-9.0,))[0]:
                on = self.net.s[i] > 0
                size = 0 if z2 > 0.45 else 1 if z2 > -0.2 else 2
                ch = ("Oo." if on else "x+,")[size]
                colour = DIM if miss else 15 if i in self.white else (14 if z2 > 0 else 6) if on else (13 if z2 > 0 else 5)
                cells[(col, row)] = (z2, ch, colour)
        for (col, row), (_, ch, colour) in cells.items():
            grid.set(col, top + row, ch, colour, 0, colour >= 13)


REGISTRY: dict[str, Callable[..., Saver]] = {
    "rain": Rain, "starfield": Starfield, "wireframe": Wireframe, "flyby": Flyby, "bounce": Bounce,
    "life": Life, "pipes": Pipes, "fire": Fire, "plasma": Plasma, "maze": Maze, "aquarium": Aquarium, "clock": Clock,
    "fireworks": Fireworks, "snow": Snow, "boids": Boids, "polylines": Polylines, "ant": Ant, "sort": Sort, "scribe": Scribe,
    "orb": Orb,
}

# external savers (render/extsaver.py): style name ``x-<name>`` -> factory with the arguments of ``Saver``
EXTERNAL: dict[str, Callable[..., Saver]] = {}


def known(name: str) -> bool:
    return name in REGISTRY or name in EXTERNAL


def heavy_names() -> frozenset[str]:
    return frozenset(n for reg in (REGISTRY, EXTERNAL) for n, c in reg.items() if getattr(c, "heavy", False))


def density_for(max_kbytes: float, default: float = 32.0) -> float:
    """The density hint for a byte budget: the default budget (32 kB/s) and above is 1, a lower one thins the saver."""
    return max(0.2, min(1.0, max_kbytes / default))


def make(name: str, cols: int, rows: int, glyphs: GlyphSet, seed: int = 1, density: float = 1.0, label: str = "",
         options: dict | None = None) -> Saver:
    """``options`` only concern external savers (None: their defaults)."""
    if name in REGISTRY:
        return REGISTRY[name](cols, rows, glyphs, seed, density, label)
    return EXTERNAL[name](cols, rows, glyphs, seed, density, label, options=options)


def status_row(grid: Grid, y: int, x0: int, text: str, alert: bool = False) -> None:
    """The one line a saver always leaves: clock and "all clear since", or how many problems are open (``alert``)
    (17.7: the time stays on screen)."""
    grid.set_run(x0, y, text[: max(0, grid.cols - x0)], 3 if alert else HEAD, 0, alert)
