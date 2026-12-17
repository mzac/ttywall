"""A pixel canvas that is flushed into cells: vector drawing (line, circle, ellipse, point) on a character grid.

Where ``glyphs.half_blocks`` is set (xterm, ``linux-blocks``) a cell holds two stacked pixels, drawn as ``▀`` ``▄``
or ``█``; with an 8x16 font a pixel is then square. On the stock console font (no half blocks) a pixel is one cell and
is drawn as the profile's dot (``·``, or ``.`` in the ASCII set); a cell is about twice as high as wide there, so
circles are drawn as ellipses (``yscale`` = 0.5). Each pixel carries one palette colour and a priority; a cell takes
one foreground colour (background untouched), so a cell whose two pixels differ shows the one of higher priority.

Used by ``adsb.radar`` and meant for any widget that wants lines and rings (the screensaver idea, issue #89).
"""

from __future__ import annotations

import math

from ttywall.render.cells import Canvas
from ttywall.render.term import GlyphSet

NONE = -1  # "no pixel" in the colour array


class PixelCanvas:
    """``w`` x ``h`` cells of pixels: ``w`` x ``2h`` on half-block profiles, ``w`` x ``h`` otherwise."""

    def __init__(self, w: int, h: int, glyphs: GlyphSet) -> None:
        self.glyphs = glyphs
        self.half = bool(glyphs.half_blocks)
        self.cw, self.ch = max(0, w), max(0, h)
        self.vpc = 2 if self.half else 1  # pixel rows per cell row
        self.pw, self.ph = self.cw, self.ch * self.vpc
        # vertical pixels per horizontal pixel of the same on-screen length (1 = square pixels)
        self.yscale = 1.0 if self.half else 0.5
        self._c = [NONE] * (self.pw * self.ph)
        self._p = [0] * (self.pw * self.ph)

    # ---- pixels -------------------------------------------------------------------------------------------

    def set(self, x: int, y: int, color: int, pri: int = 0) -> None:
        """Set one pixel; off-canvas writes are ignored; a lower priority never overwrites a higher one."""
        if 0 <= x < self.pw and 0 <= y < self.ph:
            i = y * self.pw + x
            if self._c[i] == NONE or pri >= self._p[i]:
                self._c[i] = color
                self._p[i] = pri

    def get(self, x: int, y: int) -> int:
        """The colour of a pixel, or ``NONE``."""
        return self._c[y * self.pw + x] if 0 <= x < self.pw and 0 <= y < self.ph else NONE

    def clear(self) -> None:
        self._c = [NONE] * (self.pw * self.ph)
        self._p = [0] * (self.pw * self.ph)

    def count(self) -> int:
        return sum(1 for c in self._c if c != NONE)

    def cell_of(self, x: int, y: int) -> tuple[int, int]:
        """The (column, row) of the cell holding pixel (x, y)."""
        return x, y // self.vpc

    # ---- vectors ------------------------------------------------------------------------------------------

    def line(self, x0: int, y0: int, x1: int, y1: int, color: int, pri: int = 0, every: int = 1) -> None:
        """Bresenham line, both ends included. ``every`` > 1 draws a dotted line (only pixels with
        ``(x + y) % every == 0``)."""
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        x, y = x0, y0
        for _ in range(dx - dy + 1 + 2):  # bounded: a line has max(dx, -dy) + 1 pixels
            if every <= 1 or (x + y) % every == 0:
                self.set(x, y, color, pri)
            if x == x1 and y == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x += sx
            if e2 <= dx:
                err += dx
                y += sy

    def ellipse(self, cx: int, cy: int, rx: int, ry: int, color: int, pri: int = 0, every: int = 1) -> None:
        """Midpoint ellipse outline with centre (cx, cy) and radii rx, ry (pixels). ``every`` as for ``line``."""
        rx, ry = abs(int(rx)), abs(int(ry))

        def four(x: int, y: int) -> None:
            for px, py in ((cx + x, cy + y), (cx - x, cy + y), (cx + x, cy - y), (cx - x, cy - y)):
                if every <= 1 or (px + py) % every == 0:
                    self.set(px, py, color, pri)

        if rx == 0 or ry == 0:
            self.line(cx - rx, cy - ry, cx + rx, cy + ry, color, pri, every)
            return
        rx2, ry2 = rx * rx, ry * ry
        x, y = 0, ry
        d1 = ry2 - rx2 * ry + rx2 // 4
        dx, dy = 2 * ry2 * x, 2 * rx2 * y
        while dx < dy:
            four(x, y)
            x += 1
            dx += 2 * ry2
            if d1 < 0:
                d1 += dx + ry2
            else:
                y -= 1
                dy -= 2 * rx2
                d1 += dx - dy + ry2
        d2 = ry2 * (x * x + x) + ry2 // 4 + rx2 * (y - 1) * (y - 1) - rx2 * ry2
        while y >= 0:
            four(x, y)
            y -= 1
            dy -= 2 * rx2
            if d2 > 0:
                d2 += rx2 - dy
            else:
                x += 1
                dx += 2 * ry2
                d2 += dx - dy + rx2

    def circle(self, cx: int, cy: int, r: int, color: int, pri: int = 0, every: int = 1) -> None:
        """A circle of radius ``r`` pixels horizontally; vertically ``r * yscale`` so it is round on screen."""
        self.ellipse(cx, cy, r, int(round(r * self.yscale)), color, pri, every)

    def disc_cell(self, col: int, row: int, color: int, pri: int = 0) -> None:
        """Fill one whole cell (both pixels on half-block profiles)."""
        for k in range(self.vpc):
            self.set(col, row * self.vpc + k, color, pri)

    # ---- output -------------------------------------------------------------------------------------------

    def flush(self, canvas: Canvas, x: int = 0, y: int = 0, dot: str | None = None) -> None:
        """Write the pixels into ``canvas`` with their top-left cell at (x, y): ``▀ ▄ █`` on half-block profiles,
        else ``dot`` (default: the profile's dotted-line glyph, ``·`` or ``.``) per pixel. Cells without pixels
        are not touched."""
        if self.half:
            full = self.glyphs.shades[-1]
            for r in range(self.ch):
                for c in range(self.cw):
                    i, j = (2 * r) * self.pw + c, (2 * r + 1) * self.pw + c
                    top, bot = self._c[i], self._c[j]
                    if top == NONE and bot == NONE:
                        continue
                    if top != NONE and bot != NONE:
                        canvas.put(x + c, y + r, full, top if self._p[i] >= self._p[j] else bot)
                    elif top != NONE:
                        canvas.put(x + c, y + r, "▀", top)
                    else:
                        canvas.put(x + c, y + r, "▄", bot)
            return
        ch = dot if dot is not None else self.glyphs.dotted.h
        for r in range(self.ch):
            for c in range(self.cw):
                col = self._c[r * self.pw + c]
                if col != NONE:
                    canvas.put(x + c, y + r, ch, col)

    def to_text(self) -> list[str]:
        """The pixels as rows of ``#`` and ``.`` (debugging and tests)."""
        return ["".join("#" if self._c[y * self.pw + x] != NONE else "." for x in range(self.pw)) for y in range(self.ph)]


def polar_px(angle_deg: float, radius: float, yscale: float = 1.0) -> tuple[float, float]:
    """(dx, dy) pixel offset for a compass angle (0 = up, clockwise) at ``radius`` horizontal pixels."""
    a = math.radians(angle_deg)
    return radius * math.sin(a), -radius * math.cos(a) * yscale
