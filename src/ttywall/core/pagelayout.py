"""Page layout rules shared by the web interface (issue #15): validation, the first free space for a new box and
auto-arrange. The browser only proposes; the server decides, and every page written in the web interface is
checked here (a box inside the grid, no two boxes overlapping).

Sizes of widgets are given in characters on a reference screen (160x45: 43 rows between header and footer) and
converted to grid cells of the page at hand, so the same widget needs about the same screen space on a 12x12 and
a 24x24 grid.
"""

from __future__ import annotations

import math
from typing import Any

REF_COLS, REF_ROWS = 160, 43
MAX_GRID = 60  # the editor's limit (cols, rows)
MAX_BOXES = 100  # boxes on one page written in the web interface (a 60x60 grid holds more, no screen shows them)

# widget (the part after the last '.' of "<source>.<widget>") -> (minimum, default) size in characters
_SIZES: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {
    "problems": ((32, 8), (100, 24)),
    "clock": ((16, 3), (30, 6)),
    "big": ((16, 3), (60, 12)),  # clock.big
    "summary": ((28, 6), (50, 10)),
    "alerts": ((32, 8), (80, 16)),
}
_OTHER = ((24, 6), (60, 12))


class LayoutError(ValueError):
    pass


def _kind(widget: str) -> str:
    return widget.rsplit(".", 1)[-1]


def grid_of(doc: dict[str, Any]) -> tuple[int, int]:
    g = doc.get("grid") or {}
    if not isinstance(g, dict):
        raise LayoutError("grid: columns and rows")
    gc, gr = g.get("cols", 12), g.get("rows", 12)
    if not (isinstance(gc, int) and isinstance(gr, int)) or isinstance(gc, bool) or isinstance(gr, bool) \
            or not 1 <= gc <= MAX_GRID or not 1 <= gr <= MAX_GRID:
        raise LayoutError(f"grid: columns and rows are whole numbers from 1 to {MAX_GRID}")
    return gc, gr


def _cells(chars: tuple[int, int], gc: int, gr: int) -> tuple[int, int]:
    return max(1, math.ceil(chars[0] * gc / REF_COLS)), max(1, math.ceil(chars[1] * gr / REF_ROWS))


def min_size(widget: str, gc: int, gr: int) -> tuple[int, int]:
    w, h = _cells(_SIZES.get(_kind(widget), _OTHER)[0], gc, gr)
    return min(w, gc), min(h, gr)


def size_chars(widget: str) -> dict[str, list[int]]:
    """Minimum and default size of a widget in characters on the 160x43 reference (what the editor converts)."""
    mn, df = _SIZES.get(_kind(widget), _OTHER)
    return {"min": list(mn), "default": list(df)}


def default_size(widget: str, gc: int, gr: int) -> tuple[int, int]:
    mw, mh = min_size(widget, gc, gr)
    w, h = _cells(_SIZES.get(_kind(widget), _OTHER)[1], gc, gr)
    return min(max(w, mw), gc), min(max(h, mh), gr)


def _boxes(doc: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    raw = doc.get("boxes") or []
    if not isinstance(raw, list):
        raise LayoutError("boxes: a list")
    for i, b in enumerate(raw):
        at = b.get("at") if isinstance(b, dict) else None
        if not (isinstance(at, list) and len(at) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in at)):
            raise LayoutError(f"boxes.{i}.at: four whole numbers [x, y, width, height]")
        out.append(b)
    return out


def problems(doc: dict[str, Any], limit: bool = False) -> list[str]:
    """What is wrong with the layout of a page document (empty = fine): outside the grid, empty, overlapping;
    with ``limit`` also more than ``MAX_BOXES`` boxes (a page written in the web interface)."""
    try:
        gc, gr = grid_of(doc)
        boxes = _boxes(doc)
    except LayoutError as e:
        return [str(e)]
    if limit and len(boxes) > MAX_BOXES:
        return [f"boxes: at most {MAX_BOXES}"]
    out: list[str] = []
    for i, b in enumerate(boxes):
        x, y, w, h = b["at"]
        if w < 1 or h < 1 or x < 0 or y < 0 or x + w > gc or y + h > gr:
            out.append(f"box {i + 1} ({b.get('widget')}): outside the {gc}x{gr} grid or empty")
    for i, a in enumerate(boxes):
        for j in range(i + 1, len(boxes)):
            if _overlap(a["at"], boxes[j]["at"]):
                out.append(f"box {i + 1} ({a.get('widget')}) overlaps box {j + 1} ({boxes[j].get('widget')})")
    return out


def _overlap(a: list[int], b: list[int]) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def first_free(doc: dict[str, Any], widget: str) -> list[int]:
    """Where a new box for ``widget`` goes: the largest size up to the default that fits in free space, scanned
    top to bottom, left to right. LayoutError when not even the minimum size fits."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    used = [[False] * gc for _ in range(gr)]
    for b in boxes:
        x, y, w, h = b["at"]
        for yy in range(max(0, y), min(gr, y + h)):
            for xx in range(max(0, x), min(gc, x + w)):
                used[yy][xx] = True
    # prefix sums of used cells: a rectangle is free when its sum is 0
    ps = [[0] * (gc + 1) for _ in range(gr + 1)]
    for yy in range(gr):
        for xx in range(gc):
            ps[yy + 1][xx + 1] = ps[yy][xx + 1] + ps[yy + 1][xx] - ps[yy][xx] + (1 if used[yy][xx] else 0)

    def free(x: int, y: int, w: int, h: int) -> bool:
        return ps[y + h][x + w] - ps[y][x + w] - ps[y + h][x] + ps[y][x] == 0

    free_cells = gc * gr - ps[gr][gc]
    mw, mh = min_size(widget, gc, gr)
    dw, dh = default_size(widget, gc, gr)
    sizes = sorted(((w, h) for w in range(mw, dw + 1) for h in range(mh, dh + 1)),
                   key=lambda s: (-s[0] * s[1], abs(s[0] / dw - s[1] / dh)))
    for w, h in sizes:
        if w * h > free_cells:
            continue
        for y in range(gr - h + 1):
            for x in range(gc - w + 1):
                if free(x, y, w, h):
                    return [x, y, w, h]
    raise LayoutError(f"no free space for a {widget} box ({mw}x{mh} cells at least): make room, enlarge the grid or use Auto-arrange")


def _split(total: int, weights: list[float], mins: list[int]) -> list[int] | None:
    """total cells divided by weight, each at least its minimum; None when the minimums do not fit."""
    if sum(mins) > total:
        return None
    rest = total - sum(mins)
    ws = sum(weights)
    ideal = [rest * w / ws for w in weights]
    out = [m + math.floor(v) for m, v in zip(mins, ideal, strict=True)]
    left = total - sum(out)
    for i in sorted(range(len(out)), key=lambda i: ideal[i] - math.floor(ideal[i]), reverse=True)[:left]:
        out[i] += 1
    return out


def arrange(doc: dict[str, Any]) -> list[list[int]]:
    """New ``at`` for every box (same order as ``boxes``): rows of boxes filling the whole grid, the Problems box
    first and larger, every widget at least its minimum size. LayoutError when they cannot all fit."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    n = len(boxes)
    if n == 0:
        return []
    widgets = [str(b.get("widget", "")) for b in boxes]
    mins = [min_size(w, gc, gr) for w in widgets]
    wts = [2.0 if _kind(w) == "problems" else 1.0 for w in widgets]
    order = sorted(range(n), key=lambda i: (_kind(widgets[i]) != "problems", i))
    best: tuple[float, list[list[int]]] | None = None
    for r in range(1, n + 1):
        sizes = [n // r + (1 if k < n % r else 0) for k in range(r)]
        rows_idx, pos = [], 0
        for s in sizes:
            rows_idx.append(order[pos:pos + s]); pos += s
        heights = _split(gr, [1.5 if any(wts[i] > 1 for i in grp) else 1.0 for grp in rows_idx],
                         [max(mins[i][1] for i in grp) for grp in rows_idx])
        if heights is None:
            continue
        at: list[list[int]] = [[0, 0, 0, 0] for _ in range(n)]
        ok, y, score = True, 0, 0.0
        for grp, hh in zip(rows_idx, heights, strict=True):
            widths = _split(gc, [wts[i] for i in grp], [mins[i][0] for i in grp])
            if widths is None:
                ok = False
                break
            x = 0
            for i, ww in zip(grp, widths, strict=True):
                at[i] = [x, y, ww, hh]
                # a box about three times as wide as high (in characters) reads best
                score += abs(math.log((ww / gc * REF_COLS) / (hh / gr * REF_ROWS) / 3))
                x += ww
            y += hh
        if ok and (best is None or score < best[0]):
            best = (score, at)
    if best is None:
        raise LayoutError("the boxes do not all fit at their minimum sizes: remove a box or enlarge the grid")
    return best[1]


def fill_gaps(doc: dict[str, Any]) -> list[list[int]]:
    """New ``at`` for every box (same order as ``boxes``): the boxes grow, one cell at a time and in turn, into the
    free cells next to them (e.g. the gap a removed box left), without moving and without overlapping. Boxes that
    already overlap or leave the grid stay as they are."""
    gc, gr = grid_of(doc)
    at = [list(b["at"]) for b in _boxes(doc)]
    bad = {i for i, a in enumerate(at)
           if a[2] < 1 or a[3] < 1 or a[0] < 0 or a[1] < 0 or a[0] + a[2] > gc or a[1] + a[3] > gr
           or any(j != i and _overlap(a, o) for j, o in enumerate(at))}

    def ok(i: int, a: list[int]) -> bool:
        return (a[0] >= 0 and a[1] >= 0 and a[0] + a[2] <= gc and a[1] + a[3] <= gr
                and not any(j != i and _overlap(a, o) for j, o in enumerate(at)))

    grown = True
    while grown:
        grown = False
        for i in range(len(at)):
            if i in bad:
                continue
            for dx, dy, dw, dh in ((0, 0, 1, 0), (-1, 0, 1, 0), (0, 0, 0, 1), (0, -1, 0, 1)):
                x, y, w, h = at[i]
                cand = [x + dx, y + dy, w + dw, h + dh]
                if ok(i, cand):
                    at[i] = cand
                    grown = True
    return at
