"""Page layout rules shared by the web interface (issue #15): validation, the first free space for a new box and
auto-arrange. The browser only proposes; the server decides, and every page written in the web interface is
checked here (a box inside the grid, no two boxes overlapping).

Sizes of widgets are given in characters on a reference screen (160x45: 43 rows between header and footer) and
converted to grid cells of the page at hand, so the same widget needs about the same screen space on a 12x12 and
a 24x24 grid.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

REF_COLS, REF_ROWS = 160, 43
MAX_GRID = 60  # the editor's limit (cols, rows)
MAX_BOXES = 100  # boxes on one page written in the web interface (a 60x60 grid holds more, no screen shows them)

# widget (the part after the last '.' of "<source>.<widget>") -> (minimum, default) size in characters
_SIZES: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {
    "problems": ((32, 8), (100, 24)),
    "clock": ((16, 3), (30, 6)),
    "big": ((16, 3), (60, 12)),  # clock.big
    "value": ((16, 5), (40, 12)),  # core big-number widget
    "summary": ((28, 6), (50, 10)),
    "alerts": ((32, 8), (80, 16)),
    "machines": ((40, 8), (80, 16)),  # core machine rows (#823)
    "note": ((12, 3), (40, 8)),  # core static text widget
    "template": ((12, 3), (40, 8)),  # core template widget
    "strip": ((16, 1), (160, 2)),  # core status strip
    "timeline": ((24, 4), (80, 12)),  # core incident timeline
    "sla": ((22, 3), (50, 8)),  # core uptime/SLA tiles
    "backups": ((30, 4), (60, 10)),  # core backups widget
    "wind": ((24, 9), (50, 11)),  # core weather widgets (#162)
    "trend": ((24, 5), (60, 10)),
    "suntimes": ((24, 3), (40, 5)),
    "wind_compass": ((24, 12), (64, 30)),  # pixel weather widgets (#564): text from 20x4, best sizes of the design
    "thermometer": ((16, 6), (44, 30)),
    "wind_sock": ((20, 5), (48, 15)),
    "barometer": ((24, 5), (40, 24)),
    "humidity": ((24, 4), (36, 24)),
    "rain_gauge": ((20, 5), (36, 24)),
    "uv_meter": ((16, 3), (36, 15)),
    "anemometer": ((20, 3), (48, 15)),
    "wind_rose": ((24, 3), (40, 20)),  # weather set 2 (#565)
    "wind_trace": ((30, 3), (64, 18)),
    "lightning": ((24, 3), (36, 22)),
    "sun_arc": ((24, 3), (50, 16)),
    "forecast_strip": ((36, 5), (80, 12)),
    "light_gauge": ((24, 3), (40, 14)),  # set 3 (#565)
    "sky_strip": ((24, 3), (40, 14)),
    "precip": ((24, 2), (40, 14)),
    "today": ((24, 4), (40, 14)),
    "comfort": ((24, 3), (40, 14)),  # set 4 (#565)
    "air_quality": ((24, 3), (40, 14)),
    "forecast": ((36, 5), (80, 7)),
    "history": ((30, 6), (80, 16)),  # core history graph
    "qr": ((31, 17), (44, 22)),  # core QR code widget (half blocks: a version 3 code with its quiet zone is 37x19)
    "messages": ((24, 5), (60, 10)),  # core message board widget
}
_OTHER = ((24, 6), (60, 12))


@dataclass(frozen=True)
class Spec:
    """What a widget wants, in characters: minimum, preferred and (optional) maximum size, and the axes it grows on
    when the page is filled (``both`` | ``width`` | ``height`` | ``none``). Declared by the widget
    (``ttywall.plugin_api.SizeHints``); ``_SIZES`` is only the fallback."""

    min: tuple[int, int]
    pref: tuple[int, int]
    max: tuple[int, int] | None = None
    grow: str = "both"


Hints = Mapping[str, Spec]
"""Widget name as used in a box (``<source>.<widget>`` or ``problems``) -> its declared :class:`Spec`."""
Content = Mapping[int, tuple[int, int]]
"""Box index -> the size in characters the widget's content asks for (``preferred_size``, issue #280); used by
:func:`natural` and :func:`natural_fill` instead of the declared preferred size, kept between its minimum and maximum."""
Ref = tuple[int, int]
"""Characters of the area the grid is spread over (the preview size without header and footer line)."""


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


def spec_of(widget: str, hints: Hints | None = None) -> Spec:
    if hints and widget in hints:
        return hints[widget]
    mn, df = _SIZES.get(_kind(widget), _OTHER)
    return Spec(mn, df)


def _cells(chars: tuple[int, int], gc: int, gr: int, ref: Ref | None = None) -> tuple[int, int]:
    rc, rr = ref or (REF_COLS, REF_ROWS)
    return max(1, math.ceil(chars[0] * gc / rc)), max(1, math.ceil(chars[1] * gr / rr))


def min_size(widget: str, gc: int, gr: int, hints: Hints | None = None, ref: Ref | None = None) -> tuple[int, int]:
    w, h = _cells(spec_of(widget, hints).min, gc, gr, ref)
    return min(w, gc), min(h, gr)


def size_chars(widget: str, hints: Hints | None = None) -> dict[str, Any]:
    """Minimum, default (preferred) and maximum size of a widget in characters, and how it grows (what the editor
    converts)."""
    sp = spec_of(widget, hints)
    return {"min": list(sp.min), "default": list(sp.pref), "max": list(sp.max) if sp.max else None, "grow": sp.grow}


def default_size(widget: str, gc: int, gr: int, hints: Hints | None = None, ref: Ref | None = None) -> tuple[int, int]:
    mw, mh = min_size(widget, gc, gr, hints, ref)
    w, h = _cells(spec_of(widget, hints).pref, gc, gr, ref)
    return min(max(w, mw), gc), min(max(h, mh), gr)


def max_size(widget: str, gc: int, gr: int, hints: Hints | None = None, ref: Ref | None = None) -> tuple[int, int]:
    """The most cells a box may be grown to when the page is filled (the grid when the widget has no maximum)."""
    sp = spec_of(widget, hints)
    if sp.max is None:
        return gc, gr
    w, h = _cells(sp.max, gc, gr, ref)
    return min(w, gc), min(h, gr)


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


def first_free(doc: dict[str, Any], widget: str, hints: Hints | None = None, ref: Ref | None = None) -> list[int]:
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
    mw, mh = min_size(widget, gc, gr, hints, ref)
    dw, dh = default_size(widget, gc, gr, hints, ref)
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


def arrange(doc: dict[str, Any], hints: Hints | None = None, ref: Ref | None = None) -> list[list[int]]:
    """New ``at`` for every box (same order as ``boxes``): rows of boxes filling the whole grid, the Problems box
    first and larger, every widget at least its minimum size. LayoutError when they cannot all fit."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    n = len(boxes)
    if n == 0:
        return []
    widgets = [str(b.get("widget", "")) for b in boxes]
    mins = [min_size(w, gc, gr, hints, ref) for w in widgets]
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


def fill_gaps(doc: dict[str, Any], hints: Hints | None = None, ref: Ref | None = None,
              limits: bool = False) -> list[list[int]]:
    """New ``at`` for every box (same order as ``boxes``): the boxes grow, one cell at a time and in turn, into the
    free cells next to them (e.g. the gap a removed box left), without moving and without overlapping. Boxes that
    already overlap or leave the grid stay as they are."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    at = [list(b["at"]) for b in boxes]
    # with ``limits`` a box stops at the widget's maximum and grows only along the axes it declares
    lim = [(max_size(str(b.get("widget", "")), gc, gr, hints, ref), spec_of(str(b.get("widget", "")), hints).grow)
           for b in boxes] if limits else None
    bad = {i for i, a in enumerate(at)
           if a[2] < 1 or a[3] < 1 or a[0] < 0 or a[1] < 0 or a[0] + a[2] > gc or a[1] + a[3] > gr
           or any(j != i and _overlap(a, o) for j, o in enumerate(at))}

    def ok(i: int, a: list[int]) -> bool:
        if lim is not None:
            (mw, mh), grow = lim[i]
            if (a[2] > max(mw, at[i][2]) or a[3] > max(mh, at[i][3])
                    or (a[2] > at[i][2] and grow not in ("both", "width"))
                    or (a[3] > at[i][3] and grow not in ("both", "height"))):
                return False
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


def _natural_rows(doc: dict[str, Any], hints: Hints | None, ref: Ref | None,
                  content: Content | None = None) -> tuple[list[list[int]], list[list[int]]]:
    """:func:`natural`'s packing: ``at`` for every box and the rows (box indexes, left to right) it made."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    n = len(boxes)
    widgets = [str(b.get("widget", "")) for b in boxes]
    order = sorted(range(n), key=lambda i: (_kind(widgets[i]) != "problems", i))
    mins = [min_size(w, gc, gr, hints, ref) for w in widgets]
    prefs = [default_size(w, gc, gr, hints, ref) for w in widgets]
    for i, ch in (content or {}).items():
        if 0 <= i < n:
            sp = spec_of(widgets[i], hints)
            cw, chh = max(ch[0], sp.min[0]), max(ch[1], sp.min[1])
            if sp.max is not None:
                cw, chh = min(cw, max(sp.max[0], sp.min[0])), min(chh, max(sp.max[1], sp.min[1]))
            w, h = _cells((cw, chh), gc, gr, ref)
            prefs[i] = (min(max(w, mins[i][0]), gc), min(max(h, mins[i][1]), gr))

    def pack(scale: float) -> tuple[list[list[int]], list[list[int]]] | None:
        at = [[0, 0, 0, 0] for _ in range(n)]
        rows: list[list[int]] = [[]]
        x = y = rowh = 0
        for i in order:
            w = min(gc, max(mins[i][0], math.floor(prefs[i][0] * scale)))
            h = min(gr, max(mins[i][1], math.floor(prefs[i][1] * scale)))
            if x + w > gc:
                x, y, rowh = 0, y + rowh, 0
                rows.append([])
            if y + h > gr:
                return None
            at[i] = [x, y, w, h]
            rows[-1].append(i)
            x += w
            rowh = max(rowh, h)
        return at, [r for r in rows if r]

    for k in range(20, -1, -1):
        got = pack(k / 20)
        if got is not None:
            return got
    raise LayoutError("the boxes do not all fit at their minimum sizes: remove a box or enlarge the grid")


def natural(doc: dict[str, Any], hints: Hints | None = None, ref: Ref | None = None,
            content: Content | None = None) -> tuple[list[list[int]], int]:
    """New ``at`` for every box (same order as ``boxes``) at the size its widget prefers, packed in rows in box
    order with the Problems box first (``content``: sizes the widgets' content asks for, per box index); returns it with the number of free cells left. When the preferred sizes do not
    all fit the boxes shrink together towards their minimums; LayoutError when even that does not fit."""
    gc, gr = grid_of(doc)
    if not _boxes(doc):
        return [], gc * gr
    at, _ = _natural_rows(doc, hints, ref, content)
    return at, gc * gr - sum(a[2] * a[3] for a in at)


def natural_fill(doc: dict[str, Any], hints: Hints | None = None, ref: Ref | None = None,
                 content: Content | None = None) -> tuple[list[list[int]], int]:
    """:func:`natural`, then the boxes grow to use the page, up to their widget's maximum and only along the axes it
    grows on: the free width of every row is shared out among its boxes, the free height among the rows, and what is
    still free afterwards is filled as :func:`fill_gaps` does."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    if not boxes:
        return [], gc * gr
    at, rows = _natural_rows(doc, hints, ref, content)
    widgets = [str(b.get("widget", "")) for b in boxes]
    maxs = [max_size(w, gc, gr, hints, ref) for w in widgets]
    grows = [spec_of(w, hints).grow for w in widgets]

    def can_w(i: int) -> bool:
        return grows[i] in ("both", "width") and at[i][2] < maxs[i][0]

    def tall(i: int, rowh: int) -> bool:  # box i would use a taller row
        return grows[i] in ("both", "height") and maxs[i][1] > rowh

    for row in rows:  # share out the free width of the row, one cell in turn
        free = gc - sum(at[i][2] for i in row)
        while free > 0 and any(can_w(i) for i in row):
            for i in row:
                if free > 0 and can_w(i):
                    at[i][2] += 1
                    free -= 1
        x = 0
        for i in row:
            at[i][0] = x
            x += at[i][2]
    heights = [max(at[i][3] for i in row) for row in rows]
    free = gr - sum(heights)
    while free > 0 and any(tall(i, heights[r]) for r, row in enumerate(rows) for i in row):
        for r, row in enumerate(rows):  # share out the free height among the rows that can use it, one cell in turn
            if free > 0 and any(tall(i, heights[r]) for i in row):
                heights[r] += 1
                free -= 1
    for r, row in enumerate(rows):  # every box that grows in height takes its row's height (up to its maximum)
        for i in row:
            if grows[i] in ("both", "height"):
                at[i][3] = max(at[i][3], min(maxs[i][1], heights[r]))
    y = 0
    for r, row in enumerate(rows):
        for i in row:
            at[i][1] = y
        y += heights[r]
    grown = fill_gaps({**doc, "boxes": [{**b, "at": a} for b, a in zip(boxes, at, strict=True)]}, hints, ref, True)
    return grown, gc * gr - sum(a[2] * a[3] for a in grown)


def fit_box(doc: dict[str, Any], i: int, hints: Hints | None = None, ref: Ref | None = None,
            gravity: bool = False) -> list[list[int]]:
    """Box ``i`` at its widget's preferred size (same top-left corner, moved left/up only as far as the grid needs);
    boxes in the way are pushed (:func:`push`)."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    if not 0 <= i < len(boxes):
        raise LayoutError("box: no such box")
    w, h = default_size(str(boxes[i].get("widget", "")), gc, gr, hints, ref)
    x, y = boxes[i]["at"][:2]
    return push(doc, i, [max(0, min(x, gc - w)), max(0, min(y, gr - h)), w, h], gravity=gravity, hints=hints, ref=ref,
                shrink_ok=True)


# ---- push and gravity (issue #91) ------------------------------------------------------------------------


DIRS = ("down", "right", "left", "up")
_EDGE_DIR = {"e": "right", "w": "left", "s": "down", "n": "up"}


def _resolve(at: list[list[int]], i: int, d: str, gc: int, gr: int, swap: bool = False) -> list[list[int]] | None:
    """Every box that overlaps a moved box is moved out of its way in direction ``d`` (``down`` | ``right`` | ``left`` |
    ``up``), cascading; ``i`` (the box being dragged) never moves. With ``swap`` (a move, not a resize) a box hit by
    ``i`` itself first tries the free space on the other side of ``i`` (above it for ``down``), so a box dragged past a
    neighbour trades places with it. None when a box would leave the grid or hit ``i``. The same code, step for step,
    is ``resolve`` in ``web/static/pagelayout.js`` (tests/fixtures/pagelayout_vectors.json runs through both)."""
    at = [list(a) for a in at]
    queue = [i]
    while queue:
        m = queue.pop(0)
        for j in range(len(at)):
            if j == m or not _overlap(at[m], at[j]):
                continue
            if j == i:
                return None
            if swap and m == i:
                c = list(at[j])
                if d == "down":
                    c[1] = at[i][1] - c[3]
                elif d == "right":
                    c[0] = at[i][0] - c[2]
                elif d == "left":
                    c[0] = at[i][0] + at[i][2]
                else:
                    c[1] = at[i][1] + at[i][3]
                if (c[0] >= 0 and c[1] >= 0 and c[0] + c[2] <= gc and c[1] + c[3] <= gr
                        and not any(k != j and _overlap(c, o) for k, o in enumerate(at))):
                    at[j] = c
                    continue
            if d == "down":
                at[j][1] = at[m][1] + at[m][3]
            elif d == "right":
                at[j][0] = at[m][0] + at[m][2]
            elif d == "left":
                at[j][0] = at[m][0] - at[j][2]
            else:
                at[j][1] = at[m][1] - at[j][3]
            if at[j][0] < 0 or at[j][1] < 0 or at[j][0] + at[j][2] > gc or at[j][1] + at[j][3] > gr:
                return None
            queue.append(j)
    return at


def _shrunk(a: list[int], b: list[int], d: str, mn: list[int]) -> list[int] | None:
    """Box ``b`` with the side facing the grown box ``a`` moved out of its way (its far edge stays); None when ``b`` is
    not on that side of ``a`` or would get smaller than ``mn``."""
    b = list(b)
    if d == "right" and b[0] >= a[0]:
        nx = a[0] + a[2]
        b[2], b[0] = b[0] + b[2] - nx, nx
    elif d == "left" and b[0] + b[2] <= a[0] + a[2]:
        b[2] = a[0] - b[0]
    elif d == "down" and b[1] >= a[1]:
        ny = a[1] + a[3]
        b[3], b[1] = b[1] + b[3] - ny, ny
    elif d == "up" and b[1] + b[3] <= a[1] + a[3]:
        b[3] = a[1] - b[1]
    else:
        return None
    if b[2] < max(1, mn[0]) or b[3] < max(1, mn[1]):
        return None
    return b


def _steal(at: list[list[int]], mins: list[list[int]], i: int, dirs: list[str]) -> list[list[int]] | None:
    """A resize on a full page: the boxes the grown box ``i`` runs into give up space on the side facing it (their far
    edge stays) down to their minimum size, instead of being pushed. Each box gives way in the first direction of
    ``dirs`` that works for it (a corner drag has two). None when one would get smaller than its minimum."""
    at = [list(a) for a in at]
    a = at[i]
    for j, b in enumerate(at):
        if j == i or not _overlap(a, b):
            continue
        for d in dirs:
            got = _shrunk(a, b, d, mins[j])
            if got is not None:
                at[j] = got
                break
        else:
            return None
    return at


def _swap(at: list[list[int]], i: int, a: list[int], gc: int, gr: int) -> list[list[int]] | None:
    """The box under the middle of the target ``a`` and box ``i`` trade places (each keeps its size, the top-left
    corners are exchanged); None when that overlaps something or leaves the grid."""
    for j, b in enumerate(at):
        if j == i or not (2 * b[0] <= 2 * a[0] + a[2] < 2 * (b[0] + b[2]) and 2 * b[1] <= 2 * a[1] + a[3] < 2 * (b[1] + b[3])):
            continue
        out = [list(x) for x in at]
        out[i] = [b[0], b[1], a[2], a[3]]
        out[j] = [at[i][0], at[i][1], b[2], b[3]]
        if all(x[0] >= 0 and x[1] >= 0 and x[0] + x[2] <= gc and x[1] + x[3] <= gr for x in (out[i], out[j])) and not any(
                _overlap(out[p], out[q]) for p in (i, j) for q in range(len(out)) if q != p):
            return out
        return None
    return None


def compact(at: list[list[int]], fixed: tuple[int, ...] = ()) -> list[list[int]]:
    """Gravity: every box floats up as far as it can, top row first; boxes in ``fixed`` stay where they are."""
    at = [list(a) for a in at]
    for k in sorted(range(len(at)), key=lambda k: (at[k][1], at[k][0])):
        if k in fixed:
            continue
        while at[k][1] > 0:
            up = [at[k][0], at[k][1] - 1, at[k][2], at[k][3]]
            if any(j != k and _overlap(up, o) for j, o in enumerate(at)):
                break
            at[k][1] -= 1
    return at


def solve(at: list[list[int]], mins: list[list[int]], i: int, a: list[int], gc: int, gr: int, *, edge: str = "",
          direction: str = "auto", gravity: bool = True, shrink_ok: bool = False) -> list[list[int]] | None:
    """Box ``i`` of the layout ``at`` moved or resized to ``a`` (``edge``: the edges being dragged, ``nsew``, empty for
    a move); ``mins`` are the boxes' minimum sizes in cells. Returns every box's new ``at`` or None when it cannot be done.
    Order: push the boxes in the way (a resize pushes towards its edge first, a move by the bigger change), on a full page
    a resize takes space from the neighbours on that edge down to their minimum, a move trades places with the box under
    its middle. With ``gravity`` every box, the moved one too, then floats up. The dragged box ends at ``a`` unless it
    traded places. Same code as ``solve`` in ``web/static/pagelayout.js``."""
    cur = at[i]
    if a[2] < 1 or a[3] < 1 or a[0] < 0 or a[1] < 0 or a[0] + a[2] > gc or a[1] + a[3] > gr:
        return None
    if not shrink_ok and ((a[2] < mins[i][0] and a[2] < cur[2]) or (a[3] < mins[i][1] and a[3] < cur[3])):
        return None
    dx, dy, dw, dh = a[0] - cur[0], a[1] - cur[1], a[2] - cur[2], a[3] - cur[3]
    move = dw == 0 and dh == 0
    base = [list(b) for b in at]
    base[i] = list(a)
    forced = direction in DIRS
    steals: list[str] = []
    if forced:
        pre, rest = [direction], []
    elif edge and not move:
        horiz = [_EDGE_DIR[c] for c in "ew" if c in edge]
        vert = [_EDGE_DIR[c] for c in "sn" if c in edge]
        steals = (horiz + vert) if abs(dw) >= abs(dh) else (vert + horiz)
        pre, rest = steals, [d for d in DIRS if d not in steals]
    else:
        primary = ("left" if dx < 0 else "right") if abs(dx) + abs(dw) > abs(dy) + abs(dh) else "down"
        pre, rest = [primary] + [d for d in DIRS if d != primary], []
    for d in pre:
        got = _resolve(base, i, d, gc, gr, swap=move)
        if got is not None:
            return compact(got) if gravity else got
    for ds in [[d] for d in steals] + ([steals] if len(steals) > 1 else []):
        got = _steal(base, mins, i, ds)
        if got is not None:
            return compact(got) if gravity else got
    for d in rest:
        got = _resolve(base, i, d, gc, gr, swap=move)
        if got is not None:
            return compact(got) if gravity else got
    if move and not forced:
        got = _swap(at, i, a, gc, gr)
        if got is not None:
            return compact(got) if gravity else got
    return None


def pack_up(doc: dict[str, Any]) -> list[list[int]]:
    """New ``at`` for every box with gravity applied once (:func:`compact`): each box floats up as far as it can,
    nothing else changes. Boxes that overlap or leave the grid are left alone."""
    gc, gr = grid_of(doc)
    at = [list(b["at"]) for b in _boxes(doc)]
    bad = {k for k, a in enumerate(at) if a[2] < 1 or a[3] < 1 or a[0] < 0 or a[1] < 0 or a[0] + a[2] > gc or a[1] + a[3] > gr
           or any(j != k and _overlap(a, o) for j, o in enumerate(at))}
    return compact(at, tuple(bad))


def push(doc: dict[str, Any], i: int, at: list[int], *, gravity: bool = False, direction: str = "auto",
         hints: Hints | None = None, ref: Ref | None = None, shrink_ok: bool = False, edge: str = "") -> list[list[int]]:
    """New ``at`` for every box (same order as ``boxes``) when box ``i`` is moved or resized to ``at`` (see
    :func:`solve`): the boxes in its way are pushed (down, sideways or up: ``direction``, ``auto`` picks by what changed
    and falls back to the others; ``edge`` tells which edges of a resize are dragged), on a full page they give up space
    or trade places, and with ``gravity`` all boxes then float up into the space left. LayoutError when ``at`` is outside
    the grid, below the widget's minimum (unless the box already was) or there is no room (nothing moves then)."""
    gc, gr = grid_of(doc)
    boxes = _boxes(doc)
    if not 0 <= i < len(boxes):
        raise LayoutError("box: no such box")
    if not (isinstance(at, list) and len(at) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in at)):
        raise LayoutError("at: four whole numbers [x, y, width, height]")
    if at[2] < 1 or at[3] < 1 or at[0] < 0 or at[1] < 0 or at[0] + at[2] > gc or at[1] + at[3] > gr:
        raise LayoutError(f"the box would leave the {gc}x{gr} grid")
    cur = [list(b["at"]) for b in boxes]
    mins = [list(min_size(str(b.get("widget", "")), gc, gr, hints, ref)) for b in boxes]
    mw, mh = mins[i]
    if not shrink_ok and ((at[2] < mw and at[2] < cur[i][2]) or (at[3] < mh and at[3] < cur[i][3])):
        raise LayoutError(f"the box would be smaller than its minimum ({mw}x{mh} cells)")
    got = solve(cur, mins, i, list(at), gc, gr, edge=edge, direction=direction, gravity=gravity, shrink_ok=shrink_ok)
    if got is None:
        raise LayoutError("no room: the other boxes cannot move out of the way (the page is full)")
    return got
