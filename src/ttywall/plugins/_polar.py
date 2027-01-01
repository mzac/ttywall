"""The polar sky plot of text widgets, in half blocks: the horizon, rings at 30 and 60 degrees, the cross and the
compass letters. ``satellites.sky`` and ``observatory.pointing`` put their own marks on it."""
from __future__ import annotations

import math
from typing import Callable

from ttywall.plugin_api import Canvas, PixelCanvas, TermProfile
from ttywall.plugins._common import C_GREEN


class Polar:
    """The plot that fits ``canvas``. ``radius`` under 6 means there is no room for one. ``at(az, alt)`` is
    ``(x, y)`` in pixels (``vpc`` pixel rows per cell row); ``east_left`` mirrors it: the sky as you look up."""

    def __init__(self, canvas: Canvas, caps: TermProfile, *, east_left: bool = False) -> None:
        self.canvas, self.glyphs, self.east_left = canvas, caps.glyphs, east_left
        self.half = caps.glyphs.half_blocks
        self.vpc, self.ys = (2, 1.0) if self.half else (1, 0.5)
        self.radius = min((canvas.w - 1) // 2 - 3, int((canvas.h // 2 - 1.5) * self.vpc / self.ys))
        self.cx, self.cy = canvas.w // 2, (canvas.h // 2) * self.vpc

    def at(self, az: float, alt: float) -> tuple[int, int]:
        rr = self.radius * (90.0 - max(0.0, alt)) / 90.0
        a = math.radians(az)
        side = -1.0 if self.east_left else 1.0
        return round(self.cx + side * rr * math.sin(a)), round(self.cy - rr * math.cos(a) * self.ys)

    def frame(self, priority: int = 0) -> PixelCanvas:
        """The rings and the cross on a new pixel canvas: draw on it, ``flush`` it, then call ``letters``."""
        px = PixelCanvas(self.canvas.w, self.canvas.h, self.glyphs)
        for alt in (0, 30, 60):
            px.circle(self.cx, self.cy, round(self.radius * (90 - alt) / 90), C_GREEN, priority)
        ry = round(self.radius * self.ys)
        px.line(self.cx, self.cy - ry, self.cx, self.cy + ry, C_GREEN, priority, every=2)
        px.line(self.cx - self.radius, self.cy, self.cx + self.radius, self.cy, C_GREEN, priority, every=2)
        return px

    def letters(self) -> None:
        c, row = self.canvas, self.cy // self.vpc
        east, west = ("W", "E") if self.east_left else ("E", "W")
        for ch, x, y in (("N", self.cx, 0), ("S", self.cx, c.h - 1), (east, self.cx + self.radius + 2, row),
                         (west, self.cx - self.radius - 2, row)):
            if 0 <= x < c.w and 0 <= y < c.h:
                c.text(x, y, ch, C_GREEN, bold=True)
