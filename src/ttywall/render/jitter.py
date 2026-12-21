"""Layout jitter against burn-in (#85): on an always-on LCD the picture moves one cell each hour.

Off by default (``displays.<id>.jitter``). The text picture is shifted right and/or down by one cell, in a four-step
cycle (0,0) (1,0) (1,1) (0,1); the last column and row that fall off are lost for that hour. The vacated first column/row are blank cells in the
colours of their moved neighbour, so a themed background or a header bar carries on instead of a black stripe.
"""

from __future__ import annotations

from array import array

from ttywall.render.cells import SPACE, Grid

_CYCLE = ((0, 0), (1, 0), (1, 1), (0, 1))


def jitter_offset(now: float) -> tuple[int, int]:
    """(dx, dy) in cells for the hour that contains ``now`` (epoch hours, so every display agrees)."""
    return _CYCLE[int(now // 3600) % 4]


def shift_grid(grid: Grid, dx: int, dy: int) -> Grid:
    """A copy of ``grid`` moved by (dx, dy) cells, dx and dy 0 or 1; vacated cells are blank in their neighbour's colours."""
    out = grid.copy()
    cols, rows = grid.cols, grid.rows
    w, h = cols - dx, rows - dy
    if (dx == 0 and dy == 0) or w <= 0 or h <= 0:
        return out
    for y in range(rows - 1, dy - 1, -1):  # bottom up: each target row is written from the untouched source
        a = (y - dy) * cols
        b = y * cols + dx
        out.cp[b:b + w] = grid.cp[a:a + w]
        out.fg[b:b + w] = grid.fg[a:a + w]
        out.bg[b:b + w] = grid.bg[a:a + w]
        out.attrs[b:b + w] = grid.attrs[a:a + w]
        if dx:
            out.cp[y * cols] = SPACE
            out.fg[y * cols], out.bg[y * cols], out.attrs[y * cols] = out.fg[b], out.bg[b], 0
    if dy:  # row 0 takes the colours of the row now below it
        r = dy * cols
        out.cp[0:cols] = array("I", [SPACE]) * cols
        out.fg[0:cols] = out.fg[r:r + cols]
        out.bg[0:cols] = out.bg[r:r + cols]
        out.attrs[0:cols] = bytes(cols)
    return out
