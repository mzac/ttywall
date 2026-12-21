"""Video walls (#134): one page drawn across several displays.

A wall is a grid (rows x columns) of display ids. The server renders the page once at the combined size and every
member display gets its own slice, so boxes, flashing phase and repaints stay in step. This module holds the setting
(``walls:`` in the settings, off unless a wall is declared), its checks and the geometry; ``ViewerRegistry`` draws.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ttywall.render.cells import Grid

SCHEMA: dict[str, Any] = {
    "type": "object",
    # wall ids; never ``*_file``/``*_env`` (the settings treat such keys in a section as secret references)
    "propertyNames": {"pattern": r"^(?!.*_(file|env)$)[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"},
    "additionalProperties": {
        "type": "object",
        "required": ["grid"],
        "additionalProperties": False,
        "properties": {
            # rows of display ids; the first one (top left) is the lead: its page drives the wall
            "grid": {"type": "array", "minItems": 1, "maxItems": 8,
                     "items": {"type": "array", "minItems": 1, "maxItems": 8,
                               "items": {"type": "string", "minLength": 1}}},
            "page": {"type": "string", "minLength": 1},  # a fixed page; absent = the page of the lead display
            "bezel": {"type": "object", "additionalProperties": False,
                      "properties": {"cols": {"type": "integer", "minimum": 0, "maximum": 20},
                                     "rows": {"type": "integer", "minimum": 0, "maximum": 20}}},
            "enabled": {"type": "boolean"},
        },
    },
}


class WallError(ValueError):
    pass


@dataclass(frozen=True)
class Wall:
    id: str
    grid: tuple[tuple[str, ...], ...]
    page: str | None = None
    bezel_cols: int = 0  # cells hidden between two screens side by side (the bezels)
    bezel_rows: int = 0
    enabled: bool = True

    @property
    def lead(self) -> str:
        return self.grid[0][0]

    def members(self) -> list[str]:
        return [d for row in self.grid for d in row]

    def position(self, display_id: str) -> tuple[int, int] | None:
        for r, row in enumerate(self.grid):
            if display_id in row:
                return r, row.index(display_id)
        return None


def parse(raw: Mapping[str, Any] | None, displays: Sequence[str] | Mapping[str, Any],
          pages: Sequence[str] | Mapping[str, Any]) -> dict[str, Wall]:
    """Check ``walls`` and build the objects. A display belongs to one wall at most and appears once."""
    out: dict[str, Wall] = {}
    owner: dict[str, str] = {}
    for wid, w in (raw or {}).items():
        grid = tuple(tuple(r) for r in w["grid"])
        if len({len(r) for r in grid}) != 1:
            raise WallError(f"walls.{wid}.grid: every row needs the same number of displays")
        for d in (d for r in grid for d in r):
            if d not in displays:
                raise WallError(f"walls.{wid}.grid: unknown display {d!r}")
            if d in owner:
                where = "twice in the grid" if owner[d] == wid else f"also in wall {owner[d]!r}"
                raise WallError(f"walls.{wid}.grid: display {d!r} is {where}")
            owner[d] = wid
        page = w.get("page")
        if page is not None and page not in pages:
            raise WallError(f"walls.{wid}.page: unknown page {page!r}")
        bz = w.get("bezel") or {}
        out[wid] = Wall(wid, grid, page, int(bz.get("cols", 0)), int(bz.get("rows", 0)), bool(w.get("enabled", True)))
    return out


def wall_of(walls: Mapping[str, Wall], display_id: str) -> Wall | None:
    for w in walls.values():
        if w.enabled and display_id in w.members():
            return w
    return None


@dataclass(frozen=True)
class Layout:
    """Where each member's slice lies in the combined canvas."""
    cols: int
    rows: int
    origin: dict[str, tuple[int, int]]  # display id -> (x, y) of its top left cell


def layout(wall: Wall, sizes: Mapping[str, tuple[int, int]]) -> Layout | None:
    """``sizes``: (cols, rows) of the connected members. Column and row sizes are the largest of their connected
    members; a column or row without a connected member takes the largest known one. None while nobody is connected."""
    if not sizes:
        return None
    nr, nc = len(wall.grid), len(wall.grid[0])
    widths = [max((sizes[d][0] for r in wall.grid for d in (r[c],) if d in sizes), default=0) for c in range(nc)]
    heights = [max((sizes[d][1] for d in wall.grid[r] if d in sizes), default=0) for r in range(nr)]
    wmax, hmax = max(widths), max(heights)
    widths = [w or wmax for w in widths]
    heights = [h or hmax for h in heights]
    xs, y = [], 0
    ys: list[int] = []
    x = 0
    for c in range(nc):
        xs.append(x)
        x += widths[c] + wall.bezel_cols
    for r in range(nr):
        ys.append(y)
        y += heights[r] + wall.bezel_rows
    origin = {wall.grid[r][c]: (xs[c], ys[r]) for r in range(nr) for c in range(nc)}
    return Layout(x - wall.bezel_cols, y - wall.bezel_rows, origin)


def slice_grid(full: Grid, x0: int, y0: int, cols: int, rows: int) -> Grid:
    """The ``cols`` x ``rows`` part of ``full`` that starts at (x0, y0) (cells outside stay blank)."""
    g = Grid(cols, rows)
    w = min(cols, full.cols - x0)
    if w <= 0:
        return g
    for y in range(rows):
        sy = y0 + y
        if not 0 <= sy < full.rows:
            break
        a, b = sy * full.cols + x0, y * cols
        g.cp[b:b + w] = full.cp[a:a + w]
        g.fg[b:b + w] = full.fg[a:a + w]
        g.bg[b:b + w] = full.bg[a:a + w]
        g.attrs[b:b + w] = full.attrs[a:a + w]
    return g
