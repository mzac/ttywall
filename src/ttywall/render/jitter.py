"""Layout jitter against burn-in (#85): on an always-on LCD the picture moves one cell each hour.

Off by default (``displays.<id>.jitter``). The text picture is shifted right and/or down by one cell, in a four-step
cycle (0,0) (1,0) (1,1) (0,1); the last column and row that fall off are lost for that hour, the first ones are blank.
"""

from __future__ import annotations

from ttywall.render.cells import Grid

_CYCLE = ((0, 0), (1, 0), (1, 1), (0, 1))


def jitter_offset(now: float) -> tuple[int, int]:
    """(dx, dy) in cells for the hour that contains ``now`` (epoch hours, so every display agrees)."""
    return _CYCLE[int(now // 3600) % 4]


def shift_grid(grid: Grid, dx: int, dy: int) -> Grid:
    """A copy of ``grid`` moved by (dx, dy) cells, dx and dy 0 or more; vacated cells are blank."""
    out = Grid(grid.cols, grid.rows)
    out.marks, out.pixel_marks = grid.marks, grid.pixel_marks
    w = grid.cols - dx
    if w <= 0 or grid.rows - dy <= 0:
        return out
    for y in range(grid.rows - dy):
        a = y * grid.cols
        b = (y + dy) * grid.cols + dx
        out.cp[b:b + w] = grid.cp[a:a + w]
        out.fg[b:b + w] = grid.fg[a:a + w]
        out.bg[b:b + w] = grid.bg[a:a + w]
        out.attrs[b:b + w] = grid.attrs[a:a + w]
    return out
