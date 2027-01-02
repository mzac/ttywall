"""Big numbers (``big_number``), reusable by any widget.

The console cannot mix font sizes (docs/architecture.md 17.4), so a widget gets a bigger number by drawing it
with characters. Digits are seven-segment shapes whose SIZE follows ``scale``; the stroke stays thin (``thin``,
``line``) or grows with the size (``bold``, the default on fonts with half blocks, so a digit seen from across the
room is a filled shape, not an outline). Styles:

- ``thin`` (needs ``glyphs.half_blocks``: xterm, ``linux-blocks``): strokes one "pixel" thick, a pixel being one
  cell wide and half a row high (square on an 8x16 font), drawn with ▀ ▄ █; at ``scale`` k a digit is k+2 pixels
  wide and 2k+3 high.
- ``bold`` (also needs half blocks): the ``thin`` shapes with strokes that grow with the size (about a quarter of
  the digit width), so a big digit reads as a filled shape, not an outline, from across the room.
- ``line``: box-drawing lines (``┌─┐ ├─┤ └─┘``; ``+-|`` in the ASCII set), one cell thick, a digit k+2 cells
  wide and k+2 rows high. Every console font has these glyphs.
- ``double``: the same with double lines (``╔═╗ ╠═╣ ╚═╝``); single lines on a console font that has the double
  lines but not their junctions.
- ``solid``: the original 3x5 pixel font scaled up as whole blocks (chunky).
- ``auto`` (default): ``bold`` where half blocks exist, else ``solid`` where the font has the full block (the stock
  Linux console font), else ``line`` (7-bit ASCII).

Only ``0-9 : . -`` and space are drawn; anything else is blank, so untrusted text never reaches the grid.
"""

from __future__ import annotations

from ttywall.render.cells import Canvas
from ttywall.render.term import GlyphSet

STYLES = ("auto", "bold", "thin", "line", "double", "solid")
MAX_SCALE = 32

# ---- segment shapes ----------------------------------------------------------------------------------------------

#        a
#      f   b
#        g
#      e   c
#        d
_SEGMENTS: dict[str, str] = {
    "0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc",
    "7": "abc", "8": "abcdefg", "9": "abcdfg", "-": "g",
}


def _digit(ch: str, pw: int, ph: int, t: int) -> list[list[bool]]:
    """A ``pw`` x ``ph`` bitmap of a digit with strokes ``t`` thick (horizontal segments span the full width, so
    corners are filled where two segments meet)."""
    g = [[False] * pw for _ in range(ph)]
    segs = _SEGMENTS.get(ch, "")
    mid = (ph - t) // 2

    def fill(x0: int, y0: int, x1: int, y1: int) -> None:
        for y in range(max(0, y0), min(ph, y1)):
            for x in range(max(0, x0), min(pw, x1)):
                g[y][x] = True

    if ch == "1":  # a centred bar: a seven-segment 1 (right bar only) leaves a hole and pushes the text right
        c0 = (pw - t) // 2
        fill(c0, 0, c0 + t, ph)
        return g
    if "a" in segs:
        fill(0, 0, pw, t)
    if "g" in segs:
        fill(0, mid, pw, mid + t)
    if "d" in segs:
        fill(0, ph - t, pw, ph)
    if "f" in segs:
        fill(0, 0, t, mid + t)
    if "b" in segs:
        fill(pw - t, 0, pw, mid + t)
    if "e" in segs:
        fill(0, mid, t, ph)
    if "c" in segs:
        fill(pw - t, mid, pw, ph)
    return g


def _colon(ph: int, t: int, dot: bool = False) -> list[list[bool]]:
    g = [[False] * t for _ in range(ph)]
    rows = [ph - t] if dot else [max(0, ph // 3 - t // 2), max(0, (2 * ph) // 3 - (t + 1) // 2)]
    for r in rows:
        for y in range(r, min(ph, r + t)):
            for x in range(t):
                g[y][x] = True
    return g


def _bitmap(text: str, pw: int, ph: int, t: int, gap: int) -> list[list[bool]]:
    rows: list[list[bool]] = [[] for _ in range(ph)]
    for n, ch in enumerate(text):
        if ch == ":":
            part = _colon(ph, t)
        elif ch == ".":
            part = _colon(ph, t, dot=True)
        elif ch == " ":
            part = [[False] * max(1, pw // 2) for _ in range(ph)]
        else:
            part = _digit(ch if ch in _SEGMENTS else "", pw, ph, t)
        for r in range(ph):
            if n:
                rows[r].extend([False] * gap)
            rows[r].extend(part[r])
    return rows


def _style(style: str, glyphs: GlyphSet) -> str:
    if style == "auto" or style not in STYLES:
        if glyphs.half_blocks:
            return "bold"
        # a stock console font has the full block (U+2588, measured on a Pi with Terminus Uni2) but no half blocks:
        # solid filled digits there; only the ASCII set, with no full block, keeps the line drawing
        return "solid" if glyphs.shades[-1] == "█" else "line"
    if style in ("thin", "bold") and not glyphs.half_blocks:
        return "line"  # no half blocks in this font: the nearest thin look
    return style


def _geometry(style: str, scale: int) -> tuple[int, int, int, int]:
    """(digit width, digit height, stroke, gap) in pixels for ``thin``, in cells for the line styles."""
    k = max(1, scale)
    if style == "thin":
        return k + 2, 2 * k + 3, 1 if k < 16 else 2, 1 if k < 3 else 2
    if style == "bold":
        t = max(1, (k + 3) // 4)
        return k + 2, 2 * k + 3, t, 1 if k < 3 else max(2, t)
    return k + 2, k + 2, 1, 1


# ---- the solid (chunky) font of the first version ----------------------------------------------------------------

_SOLID: dict[str, tuple[str, ...]] = {
    "0": ("###", "#.#", "#.#", "#.#", "###"), "1": (".#.", "##.", ".#.", ".#.", "###"),
    "2": ("###", "..#", "###", "#..", "###"), "3": ("###", "..#", "###", "..#", "###"),
    "4": ("#.#", "#.#", "###", "..#", "..#"), "5": ("###", "#..", "###", "..#", "###"),
    "6": ("###", "#..", "###", "#.#", "###"), "7": ("###", "..#", ".#.", ".#.", ".#."),
    "8": ("###", "#.#", "###", "#.#", "###"), "9": ("###", "#.#", "###", "..#", "###"),
    ":": (".", "#", ".", "#", "."), ".": (".", ".", ".", ".", "#"), "-": ("...", "...", "###", "...", "..."),
    " ": ("..", "..", "..", "..", ".."),
}
ROWS = 5


def _solid_pixels(text: str) -> list[list[bool]]:
    rows: list[list[bool]] = [[] for _ in range(ROWS)]
    for n, ch in enumerate(text):
        g = _SOLID.get(ch, _SOLID[" "])
        for r in range(ROWS):
            if n:
                rows[r].append(False)
            rows[r].extend(c == "#" for c in g[r])
    return rows


# ---- public API (plugin API 1.1; ``style`` added in 1.2) ---------------------------------------------------------


def big_size(text: str, glyphs: GlyphSet, scale: int = 1, style: str = "auto") -> tuple[int, int]:
    """(width, height) in cells of ``text`` drawn at ``scale`` in ``style``."""
    if not text:
        return 0, 0
    st = _style(style, glyphs)
    k = max(1, scale)
    if st == "solid":
        pw = len(_solid_pixels(text)[0])
        return (pw * k, (ROWS * k + 1) // 2) if glyphs.half_blocks else (pw * k * 2, ROWS * k)
    pw, ph, t, gap = _geometry(st, k)
    # the width of ``_bitmap`` without drawing it (fit_scale asks for every scale on every render)
    w = sum(t if ch in ":." else max(1, pw // 2) if ch == " " else pw for ch in text) + gap * (len(text) - 1)
    return (w, (ph + 1) // 2) if st in ("thin", "bold") else (w, ph)


def fit_scale(text: str, w: int, h: int, glyphs: GlyphSet, max_scale: int = MAX_SCALE, style: str = "auto") -> int:
    """The largest scale at which ``text`` fits in ``w`` x ``h`` cells; 0 when even scale 1 does not fit."""
    best = 0
    for k in range(1, max_scale + 1):
        bw, bh = big_size(text, glyphs, k, style)
        if bw > w or bh > h:
            break
        best = k
    return best


def fit_best(text: str, w: int, h: int, glyphs: GlyphSet, max_scale: int = MAX_SCALE,
             style: str = "auto") -> tuple[int, str]:
    """``(scale, style)`` to draw ``text`` in ``w`` x ``h`` cells. With ``style="auto"`` on a font without half
    blocks the solid digits (5 rows tall at least) are used when they fit, else the smaller line digits; pass both
    to ``big_size`` / ``big_number``. Scale 0: nothing fits."""
    st = _style(style, glyphs)
    k = fit_scale(text, w, h, glyphs, max_scale, st)
    if not k and style == "auto" and st == "solid":
        k2 = fit_scale(text, w, h, glyphs, max_scale, "line")
        if k2:
            return k2, "line"
    return k, st


_LINES = {  # (up, down, left, right) -> glyph, per line set
    "single": {(0, 0, 1, 1): "─", (1, 1, 0, 0): "│", (0, 1, 0, 1): "┌", (0, 1, 1, 0): "┐", (1, 0, 0, 1): "└",
               (1, 0, 1, 0): "┘", (1, 1, 0, 1): "├", (1, 1, 1, 0): "┤", (0, 1, 1, 1): "┬", (1, 0, 1, 1): "┴",
               (1, 1, 1, 1): "┼"},
    "double": {(0, 0, 1, 1): "═", (1, 1, 0, 0): "║", (0, 1, 0, 1): "╔", (0, 1, 1, 0): "╗", (1, 0, 0, 1): "╚",
               (1, 0, 1, 0): "╝", (1, 1, 0, 1): "╠", (1, 1, 1, 0): "╣", (0, 1, 1, 1): "╦", (1, 0, 1, 1): "╩",
               (1, 1, 1, 1): "╬"},
}


def _line_glyph(up: bool, down: bool, left: bool, right: bool, table: dict, ascii_set: bool) -> str:
    if ascii_set:
        if (up or down) and (left or right):
            return "+"
        return "|" if up or down else "-" if left or right else "o"
    key = (int(up), int(down), int(left), int(right))
    if key in table:
        return table[key]
    if left or right:
        return table[(0, 0, 1, 1)]
    if up or down:
        return table[(1, 1, 0, 0)]
    return ""  # an isolated point (colon, decimal dot): the caller uses the font's bullet


def big_number(canvas: Canvas, x: int, y: int, text: str, fg: int, scale: int = 1, bg: int = 0,
               style: str = "auto") -> tuple[int, int]:
    """Draw ``text`` as big digits with its top-left cell at (x, y), returning its (width, height) in cells.
    Draws ``0-9 : . -`` and space (other characters are blank), clipped to the canvas; ``fit_scale`` chooses
    ``scale`` (pass the same ``style``)."""
    if not text:
        return 0, 0
    st = _style(style, canvas.glyphs)
    k = max(1, scale)
    w, h = big_size(text, canvas.glyphs, k, st)
    full = canvas.glyphs.shades[-1]  # █ (or # in the ASCII set)
    if st == "solid":
        px = _solid_pixels(text)
        if canvas.glyphs.half_blocks:
            for cy in range(h):
                r0, r1 = (2 * cy) // k, (2 * cy + 1) // k
                for cx in range(w):
                    c = cx // k
                    top, bot = px[r0][c], (px[r1][c] if r1 < ROWS else False)
                    ch = full if top and bot else "▀" if top else "▄" if bot else " "
                    if ch != " " or bg:
                        canvas.put(x + cx, y + cy, ch, fg, bg)
        else:
            for cy in range(h):
                for cx in range(w):
                    if px[cy // k][cx // (2 * k)]:
                        canvas.put(x + cx, y + cy, full, fg, bg)
        return w, h
    pw, ph, t, gap = _geometry(st, k)
    px = _bitmap(text, pw, ph, t, gap)
    if st in ("thin", "bold"):
        for cy in range(h):
            top_row, bot_row = px[2 * cy], (px[2 * cy + 1] if 2 * cy + 1 < ph else None)
            for cx in range(w):
                top, bot = top_row[cx], bool(bot_row and bot_row[cx])
                ch = full if top and bot else "▀" if top else "▄" if bot else " "
                if ch != " " or bg:
                    canvas.put(x + cx, y + cy, ch, fg, bg)
        return w, h
    ascii_set = canvas.glyphs.single.h == "-"
    table = _LINES["double" if st == "double" and canvas.glyphs.double_joints else "single"]
    # line styles: connections come from the segments (not from neighbouring cells), so the top and middle bars
    # of a small digit never fuse into tees
    flags = [[[False, False, False, False] for _ in range(w)] for _ in range(ph)]  # up, down, left, right
    dots: list[tuple[int, int]] = []

    def hline(row: int, x0: int, x1: int) -> None:
        for cx in range(x0, x1 + 1):
            if cx > x0:
                flags[row][cx][2] = True
            if cx < x1:
                flags[row][cx][3] = True
            flags[row][cx][2] |= x0 == x1

    def vline(col: int, y0: int, y1: int) -> None:
        for cy in range(y0, y1 + 1):
            if cy > y0:
                flags[cy][col][0] = True
            if cy < y1:
                flags[cy][col][1] = True

    mid = (ph - 1) // 2
    ox = 0
    for n, ch in enumerate(text):
        if n:
            ox += gap
        if ch in (":", "."):
            rows = [ph - 1] if ch == "." else ([mid] if ph < 5 else [ph // 3, (2 * ph) // 3])
            dots += [(ox, r) for r in rows]
            ox += 1
            continue
        if ch == " ":
            ox += max(1, pw // 2)
            continue
        segs, r = _SEGMENTS.get(ch, ""), ox + pw - 1
        if ch == "1":  # centred, like the pixel styles
            vline(ox + (pw - 1) // 2, 0, ph - 1)
            ox += pw
            continue
        if "a" in segs:
            hline(0, ox, r)
        if "g" in segs:
            hline(mid, ox, r)
        if "d" in segs:
            hline(ph - 1, ox, r)
        if "f" in segs:
            vline(ox, 0, mid)
        if "b" in segs:
            vline(r, 0, mid)
        if "e" in segs:
            vline(ox, mid, ph - 1)
        if "c" in segs:
            vline(r, mid, ph - 1)
        ox += pw
    for cy in range(ph):
        for cx in range(w):
            u, d, lf, rt = flags[cy][cx]
            if u or d or lf or rt:
                canvas.put(x + cx, y + cy, _line_glyph(u, d, lf, rt, table, ascii_set), fg, bg)
            elif bg:
                canvas.put(x + cx, y + cy, " ", fg, bg)
    for cx, cy in dots:
        canvas.put(x + cx, y + cy, ":" if ph < 5 and len([d for d in dots if d[0] == cx]) == 1 and text.count(":")
                   else ("." if ascii_set else canvas.glyphs.bullet), fg, bg)
    return w, h
