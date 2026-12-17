"""Changed area between two pictures: 16x16 tiles, runs per tile row, equal runs merged downwards."""
from __future__ import annotations

import re

from PIL import Image, ImageChops

TILE = 16
Rect = tuple[int, int, int, int]
_RUN = re.compile(rb"[^\x00]+")
_NZ = bytes([0] + [255] * 255)


def dirty_rects(prev: Image.Image | None, cur: Image.Image, gap: int = 1) -> list[Rect]:
    """Changed area as (x, y, w, h) rectangles on a TILE grid, clipped to the picture. Everything when ``prev`` is
    None or has another size; nothing when the pictures are equal. Runs of dirty tiles closer than ``gap`` + 1
    tiles are bridged (fewer, larger rectangles)."""
    w, h = cur.size
    if prev is None or prev.size != cur.size:
        return [(0, 0, w, h)] if w and h else []
    diff = ImageChops.difference(prev, cur).point(_NZ)
    grid = diff.reduce(TILE)                    # one byte per tile, non-zero when any pixel in it changed
    return rects_from_grid(grid.tobytes(), grid.size[0], grid.size[1], w, h, gap)


def rects_from_grid(data: bytes, gw: int, gh: int, w: int, h: int, gap: int = 1) -> list[Rect]:
    """Rectangles (pixels, clipped to w x h) from a grid of ``gw`` x ``gh`` tiles, one byte per tile, non-zero =
    dirty: runs per tile row, equal runs merged downwards."""
    open_: dict[tuple[int, int], int] = {}      # (first tile, end tile) -> first tile row of the run
    rects: list[Rect] = []
    for ty in range(gh + 1):
        runs: list[tuple[int, int]] = []
        if ty < gh:
            for m in _RUN.finditer(data[ty * gw:(ty + 1) * gw]):
                if runs and m.start() - runs[-1][1] <= gap:
                    runs[-1] = (runs[-1][0], m.end())
                else:
                    runs.append((m.start(), m.end()))
        now = set(runs)
        for k in list(open_):
            if k not in now:
                y0 = open_.pop(k)
                rects.append((k[0] * TILE, y0 * TILE, min(w, k[1] * TILE) - k[0] * TILE, min(h, ty * TILE) - y0 * TILE))
        for k in runs:
            open_.setdefault(k, ty)
    rects.sort(key=lambda r: (r[1], r[0]))
    return rects
