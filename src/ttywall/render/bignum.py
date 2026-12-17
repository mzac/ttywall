"""Big block-character numbers (``big_number``), reusable by any widget.

A 3x5 pixel font for ``0-9 : . -`` and space, scaled by an integer factor ``k``. Which cell glyphs draw a pixel
depends on the profile (docs/architecture.md 17.4, 17.7):

- ``glyphs.half_blocks`` (xterm, ``linux-blocks``): ▀ ▄ █, a pixel is ``k`` cells wide and ``k`` half rows high
  (square pixels, so the digits are 3 rows tall at k=1);
- otherwise (stock ``linux`` console font, which has only █, no half blocks; and the ASCII set, which uses ``#``):
  a pixel is ``2k`` cells wide and ``k`` rows high (a cell is about twice as high as it is wide).

The console cannot mix font sizes, so this is how a widget gets a bigger number than the font allows.
"""

from __future__ import annotations

from ttywall.render.cells import Canvas
from ttywall.render.term import GlyphSet

_FONT: dict[str, tuple[str, ...]] = {
    "0": ("###", "#.#", "#.#", "#.#", "###"),
    "1": (".#.", "##.", ".#.", ".#.", "###"),
    "2": ("###", "..#", "###", "#..", "###"),
    "3": ("###", "..#", "###", "..#", "###"),
    "4": ("#.#", "#.#", "###", "..#", "..#"),
    "5": ("###", "#..", "###", "..#", "###"),
    "6": ("###", "#..", "###", "#.#", "###"),
    "7": ("###", "..#", ".#.", ".#.", ".#."),
    "8": ("###", "#.#", "###", "#.#", "###"),
    "9": ("###", "#.#", "###", "..#", "###"),
    ":": (".", "#", ".", "#", "."),
    ".": (".", ".", ".", ".", "#"),
    "-": ("...", "...", "###", "...", "..."),
    " ": ("..", "..", "..", "..", ".."),
}
ROWS = 5  # pixel rows of every glyph
MAX_SCALE = 32


def _pixels(text: str) -> list[list[bool]]:
    """The pixel matrix of ``text``: ROWS rows, one blank pixel column between glyphs. Unknown characters are blank."""
    rows: list[list[bool]] = [[] for _ in range(ROWS)]
    for n, ch in enumerate(text):
        g = _FONT.get(ch, _FONT[" "])
        for r in range(ROWS):
            if n:
                rows[r].append(False)
            rows[r].extend(c == "#" for c in g[r])
    return rows


def big_size(text: str, glyphs: GlyphSet, scale: int = 1) -> tuple[int, int]:
    """(width, height) in cells of ``text`` drawn at ``scale``."""
    pw = len(_pixels(text)[0]) if text else 0
    if glyphs.half_blocks:
        return pw * scale, (ROWS * scale + 1) // 2
    return pw * scale * 2, ROWS * scale


def fit_scale(text: str, w: int, h: int, glyphs: GlyphSet, max_scale: int = MAX_SCALE) -> int:
    """The largest scale at which ``text`` fits in ``w`` x ``h`` cells; 0 when even scale 1 does not fit."""
    best = 0
    for k in range(1, max_scale + 1):
        bw, bh = big_size(text, glyphs, k)
        if bw > w or bh > h:
            break
        best = k
    return best


def big_number(canvas: Canvas, x: int, y: int, text: str, fg: int, scale: int = 1, bg: int = 0) -> tuple[int, int]:
    """Draw ``text`` as big block digits with its top-left cell at (x, y), returning its (width, height) in cells.
    Draws ``0-9 : . -`` and space (other characters are blank), clipped to the canvas; ``fit_scale`` chooses
    ``scale``."""
    scale = max(1, scale)
    px = _pixels(text)
    w, h = big_size(text, canvas.glyphs, scale)
    if not px[0]:
        return 0, 0
    full = canvas.glyphs.shades[-1]  # █ (or # in the ASCII set)
    if canvas.glyphs.half_blocks:
        for cy in range(h):
            r0, r1 = (2 * cy) // scale, (2 * cy + 1) // scale
            for cx in range(w):
                c = cx // scale
                top, bot = px[r0][c], (px[r1][c] if r1 < ROWS else False)
                ch = full if top and bot else "▀" if top else "▄" if bot else " "
                if ch != " " or bg:
                    canvas.put(x + cx, y + cy, ch, fg, bg)
    else:
        for cy in range(h):
            r = cy // scale
            for cx in range(w):
                if px[r][cx // (2 * scale)]:
                    canvas.put(x + cx, y + cy, full, fg, bg)
    return w, h
