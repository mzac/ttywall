"""The temperature colour ramp and the high/low bars of the text weather widgets (issue #144).

The ramp is blue, cyan, plain text, green, magenta from cold to hot. It deliberately skips red and yellow/amber: those
mean crit and warn on every page, and a hot afternoon is not a problem. Colour is never the only cue: the number stays
next to it. The bands are fixed in Celsius (Fahrenheit is converted), so a colour means the same temperature on every
page; a value whose unit is neither is left in the normal text colour. Monochrome and other themes map the slots as usual.
"""

from __future__ import annotations

from typing import Sequence

from ttywall.render.cells import Canvas
from ttywall.render.widgets import C_DIM, C_LIGHTBLUE, C_LIGHTGREEN, C_WHITE

_C_LIGHTMAGENTA, _C_LIGHTCYAN = 13, 14
# (upper edge in °C, colour); ``None`` = the caller's normal text colour
BANDS: tuple[tuple[float, int | None], ...] = ((0.0, C_LIGHTBLUE), (10.0, _C_LIGHTCYAN), (18.0, None), (26.0, C_LIGHTGREEN))
HOTTEST = _C_LIGHTMAGENTA
MAX_HEIGHT = 12


def temp_colour(value: float | None, unit: object, default: int = C_WHITE) -> int:
    """The ramp colour of ``value`` in ``unit`` (``C``, ``°C``, ``F``, ``°F``); ``default`` when there is no value or
    the unit is unknown."""
    u = str(unit or "").replace("°", "").strip().upper()
    if value is None or u not in ("C", "F"):
        return default
    c = (value - 32) * 5 / 9 if u == "F" else value
    for edge, colour in BANDS:
        if c <= edge:
            return default if colour is None else colour
    return HOTTEST


def draw_range_bars(canvas: Canvas, col_w: int, ranges: Sequence[tuple[float, float] | None],
                    unit: object) -> tuple[float, float] | None:
    """One (low, high) bar per column of ``col_w`` cells, all on one shared scale (the lowest low to the highest high
    of ``ranges``), in the whole of ``canvas``. With five rows or more the bars stand upright under a blank row (at
    most ``MAX_HEIGHT`` tall); with fewer each column gets one row, low at the left, high at the right, over a dotted
    track. Returns the scale, or ``None`` when nothing was drawn."""
    shown = [r for r in ranges if r is not None]
    if not shown or canvas.h < 1 or col_w < 3:
        return None
    lo, hi = min(min(r) for r in shown), max(max(r) for r in shown)
    span = (hi - lo) or 1.0
    block = canvas.glyphs.shades[-1]
    upright = canvas.h >= 5
    height = min(canvas.h - 1, MAX_HEIGHT)
    width = col_w - 1
    for i, r in enumerate(ranges):
        if r is None:
            continue
        low, high = min(r), max(r)
        x = i * col_w
        if upright:
            top, bottom = (round((hi - v) / span * (height - 1)) for v in (high, low))
            for row in range(top, bottom + 1):
                value = hi - row * span / (height - 1)
                canvas.text(x, 1 + row, block * max(2, width // 2), temp_colour(value, unit))
        else:
            y = min(1, canvas.h - 1)
            a, b = (round((v - lo) / span * (width - 1)) for v in (low, high))
            canvas.text(x, y, canvas.glyphs.dotted.h * width, C_DIM)
            for col in range(a, b + 1):
                canvas.text(x + col, y, block, temp_colour(lo + col * span / max(1, width - 1), unit))
    return lo, hi
