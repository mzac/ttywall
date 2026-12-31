"""Cell grid and clipped canvas.

A cell is (codepoint, fg 0-15, bg 0-15, attrs). ``attrs`` bit 0 is bold; on
the linux console bold selects the bright variant of fg 0-7 (the differ decides
how to emit it). Storage is flat arrays indexed ``y * cols + x``.
"""

from __future__ import annotations

import unicodedata
from array import array
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from ttywall.render.term import UNICODE_GLYPHS, GlyphSet

ATTR_BOLD = 1
ATTR_PICTURE = 2  # part of a camera thumbnail (render/thumbnail.py): the web text mirror leaves it out
DEFAULT_FG = 7
DEFAULT_BG = 0
SPACE = 32

Cell = tuple[int, int, int, int]  # (codepoint, fg, bg, attrs)
Accent = tuple[int, int, bool]  # (fg, bg, bold)

PLACEHOLDER = "?"  # stands in for characters that would not take exactly one cell


@lru_cache(maxsize=8192)
def cell_char(ch: str) -> str:
    """Map one code point to what a cell may hold.

    Returns ``ch`` when it is a plain single-width character, ``" "`` for
    control characters, ``""`` for zero-width characters (combining marks,
    format characters such as ZWJ, variation selectors or bidi overrides) and
    ``PLACEHOLDER`` for wide/fullwidth characters (CJK, most emoji),
    surrogates, private-use and unassigned code points. Plugin text is
    untrusted: anything that is not exactly one cell wide would desync the
    differ's cursor model on a real terminal.
    """
    o = ord(ch)
    if o < 0x20 or 0x7F <= o < 0xA0:
        return " "
    if o < 0x7F:
        return ch
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf"):
        return ""
    if cat in ("Zl", "Zp"):
        return " "
    if cat in ("Cs", "Co", "Cn"):
        return PLACEHOLDER
    if 0x1160 <= o <= 0x11FF or 0xD7B0 <= o <= 0xD7FF:  # Hangul jamo vowels/finals: zero width
        return ""
    if unicodedata.east_asian_width(ch) in ("W", "F") or 0x1F1E6 <= o <= 0x1F1FF:
        return PLACEHOLDER
    return ch


def sanitize(s: str) -> str:
    """Make ``s`` one cell per character (see ``cell_char``); NFC first so
    composable combining marks survive as precomposed letters."""
    if s.isascii():
        if s.isprintable():
            return s
        return "".join(c if " " <= c < "\x7f" else " " for c in s)
    return "".join(map(cell_char, unicodedata.normalize("NFC", s)))


@dataclass
class BoxMark:
    """What the keyboard layer needs to know about one drawn box (17.8): where it is, and which item each of its
    rows shows. Filled in while the page is drawn; ``Canvas.row`` is the widget's side of it."""

    index: int  # position of the box in the page definition
    widget: str
    title: str  # as drawn on the top edge
    source: str  # source instance id, "" for the problems box
    x: int  # outer rectangle (cells of the whole grid)
    y: int
    w: int
    h: int
    ix: int = 0  # the canvas inside the border
    iy: int = 0
    iw: int = 0
    ih: int = 0
    rows: list = field(default_factory=list)  # (y, x, w, item_key) of the rows drawn now, in order
    keys: list = field(default_factory=list)  # item keys of every row of the box, in order (drawn or not)
    first: int = 0  # index in ``keys`` of the first drawn row (scroll offset)
    explicit: bool = False  # ``keys`` was given whole by the widget (a scrollable list), not collected row by row
    moves: dict | None = None  # a tail that scrolls back by line number (syslog): key action -> scroll value, 0 = live
    credits: tuple = ()  # ``core.credit.Credit`` of the sources shown (#805), for the details view


@dataclass
class PixelMark:
    """A pixel box of the page (docs/design/cameras.md 2.6): the cell rectangle of its interior (left blank in the grid)
    and what draws it. ``token`` says when the picture changes (``PixelBox.pixel_state``); ``env`` is the
    ``PixelEnv`` it was asked with."""

    index: int  # position of the box in the page definition
    widget: Any
    view: Any
    env: Any
    token: Any
    x: int  # interior, cells of the whole grid
    y: int
    w: int
    h: int


class Grid:
    __slots__ = ("cols", "rows", "cp", "fg", "bg", "attrs", "marks", "pixel_marks")

    def __init__(self, cols: int, rows: int) -> None:
        if cols < 0 or rows < 0:
            raise ValueError("negative grid size")
        self.cols = cols
        self.rows = rows
        n = cols * rows
        self.cp = array("I", [SPACE]) * n
        self.fg = bytearray([DEFAULT_FG]) * n
        self.bg = bytearray([DEFAULT_BG]) * n
        self.attrs = bytearray(n)
        self.marks: list[BoxMark] = []
        self.pixel_marks: list[PixelMark] = []

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.cols and 0 <= y < self.rows

    def set(
        self,
        x: int,
        y: int,
        ch: str | int,
        fg: int = DEFAULT_FG,
        bg: int = DEFAULT_BG,
        bold: bool = False,
    ) -> None:
        """Set one cell; out-of-bounds writes are silently ignored."""
        if 0 <= x < self.cols and 0 <= y < self.rows:
            i = y * self.cols + x
            self.cp[i] = ch if isinstance(ch, int) else ord(ch)
            self.fg[i] = fg
            self.bg[i] = bg
            self.attrs[i] = ATTR_BOLD if bold else 0

    def set_run(self, x: int, y: int, s: str, fg: int, bg: int, bold: bool) -> None:
        """Write the characters of ``s`` (already one cell each, fully inside the grid) from (x, y)."""
        n = len(s)
        a = y * self.cols + x
        b = a + n
        self.cp[a:b] = array("I", map(ord, s))
        self.fg[a:b] = bytes([fg]) * n
        self.bg[a:b] = bytes([bg]) * n
        self.attrs[a:b] = bytes([ATTR_BOLD if bold else 0]) * n

    def get(self, x: int, y: int) -> Cell:
        if not (0 <= x < self.cols and 0 <= y < self.rows):
            raise IndexError((x, y))
        i = y * self.cols + x
        return (self.cp[i], self.fg[i], self.bg[i], self.attrs[i])

    def fill(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        ch: str | int = " ",
        fg: int = DEFAULT_FG,
        bg: int = DEFAULT_BG,
        bold: bool = False,
    ) -> None:
        x0, y0 = max(x, 0), max(y, 0)
        x1, y1 = min(x + w, self.cols), min(y + h, self.rows)
        if x1 <= x0 or y1 <= y0:
            return
        code = ch if isinstance(ch, int) else ord(ch)
        n = x1 - x0
        for yy in range(y0, y1):
            a = yy * self.cols + x0
            b = a + n
            self.cp[a:b] = array("I", [code]) * n
            self.fg[a:b] = bytes([fg]) * n
            self.bg[a:b] = bytes([bg]) * n
            self.attrs[a:b] = bytes([ATTR_BOLD if bold else 0]) * n

    def clear(self) -> None:
        self.fill(0, 0, self.cols, self.rows)

    def copy(self) -> "Grid":
        g = Grid.__new__(Grid)
        g.cols, g.rows = self.cols, self.rows
        g.cp = array("I", self.cp)
        g.fg = bytearray(self.fg)
        g.bg = bytearray(self.bg)
        g.attrs = bytearray(self.attrs)
        g.pixel_marks = self.pixel_marks
        g.marks = self.marks  # read-only for the layer; shared with the cached grid it was copied from
        return g

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Grid):
            return NotImplemented
        return (
            self.cols == other.cols
            and self.rows == other.rows
            and self.cp == other.cp
            and self.fg == other.fg
            and self.bg == other.bg
            and self.attrs == other.attrs
        )

    __hash__ = None  # type: ignore[assignment]

    def row_text(self, y: int) -> str:
        a = y * self.cols
        return "".join(map(chr, self.cp[a : a + self.cols]))

    def text_lines(self) -> list[str]:
        """Plain text of every row (for golden tests and debugging)."""
        return [self.row_text(y) for y in range(self.rows)]

    def __repr__(self) -> str:
        return f"Grid({self.cols}x{self.rows})"


class Canvas:
    """A clipped rectangular window onto a Grid. Coordinates are local."""

    def __init__(
        self,
        grid: Grid,
        x: int = 0,
        y: int = 0,
        w: int | None = None,
        h: int | None = None,
        glyphs: GlyphSet = UNICODE_GLYPHS,
        marker: BoxMark | None = None,
        scroll: int = 0,
    ) -> None:
        self.grid = grid
        self.glyphs = glyphs
        self.marker = marker  # set by the layout for a box whose rows can be selected (17.8)
        self.scroll = scroll  # first row to draw, for widgets that can scroll (shared ``table``/``problems``)
        # clip the window to the grid
        x0, y0 = max(x, 0), max(y, 0)
        x1 = min(x + (grid.cols - x if w is None else w), grid.cols)
        y1 = min(y + (grid.rows - y if h is None else h), grid.rows)
        self.x, self.y = x0, y0
        self.w = max(0, x1 - x0)
        self.h = max(0, y1 - y0)

    def sub(self, x: int, y: int, w: int, h: int) -> "Canvas":
        """Child canvas (local coords), clipped to this one."""
        x0, y0 = max(x, 0), max(y, 0)
        x1, y1 = min(x + w, self.w), min(y + h, self.h)
        return Canvas(
            self.grid, self.x + x0, self.y + y0, max(0, x1 - x0), max(0, y1 - y0), self.glyphs,
            self.marker, self.scroll,
        )

    def row(self, y: int, item_key: str) -> None:
        """Say that row ``y`` (local) of this canvas shows the item ``item_key``: the keyboard can select it
        (docs/architecture.md 17.8, an optional addition to plugin API 1). A no-op when nothing is listening."""
        m = self.marker
        if m is None or not (0 <= y < self.h):
            return
        item_key = str(item_key)[:200]
        m.rows.append((self.y + y, self.x, self.w, item_key))
        if not m.explicit:
            m.keys.append(item_key)

    def put(
        self, x: int, y: int, ch: str | int, fg: int = DEFAULT_FG, bg: int = DEFAULT_BG, bold: bool = False
    ) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            if isinstance(ch, int):
                ch = chr(ch) if 0 <= ch <= 0x10FFFF else PLACEHOLDER
            if ch >= "\x7f" or ch < " ":
                ch = cell_char(ch) or " "
            self.grid.set(self.x + x, self.y + y, ch, fg, bg, bold)

    def put_picture(self, x: int, y: int, ch: str, fg: int, bg: int) -> None:
        """One cell of a camera thumbnail."""
        if 0 <= x < self.w and 0 <= y < self.h:
            self.grid.set(self.x + x, self.y + y, ch, fg, bg)
            gx, gy = self.x + x, self.y + y
            if 0 <= gx < self.grid.cols and 0 <= gy < self.grid.rows:
                self.grid.attrs[gy * self.grid.cols + gx] |= ATTR_PICTURE

    def get(self, x: int, y: int) -> Cell:
        if not (0 <= x < self.w and 0 <= y < self.h):
            raise IndexError((x, y))
        return self.grid.get(self.x + x, self.y + y)

    def fill(
        self,
        x: int = 0,
        y: int = 0,
        w: int | None = None,
        h: int | None = None,
        ch: str | int = " ",
        fg: int = DEFAULT_FG,
        bg: int = DEFAULT_BG,
        bold: bool = False,
    ) -> None:
        w = self.w - x if w is None else w
        h = self.h - y if h is None else h
        x0, y0 = max(x, 0), max(y, 0)
        x1, y1 = min(x + w, self.w), min(y + h, self.h)
        if x1 > x0 and y1 > y0:
            self.grid.fill(self.x + x0, self.y + y0, x1 - x0, y1 - y0, ch, fg, bg, bold)

    def text(
        self,
        x: int,
        y: int,
        s: str,
        fg: int = DEFAULT_FG,
        bg: int = DEFAULT_BG,
        bold: bool = False,
        max_w: int | None = None,
    ) -> int:
        """Write ``s`` at (x, y), truncating at the canvas edge (or ``max_w``
        cells). Returns the number of cells written. Newlines are not
        interpreted; the text is passed through ``sanitize`` first (control
        characters become spaces, zero-width ones are dropped, wide ones
        become ``PLACEHOLDER``) so every character is exactly one cell."""
        if not (0 <= y < self.h):
            return 0
        s = sanitize(s)
        end = self.w if max_w is None else min(self.w, x + max_w)
        lo = max(x, 0)
        hi = min(end, x + len(s))
        if hi <= lo:
            return 0
        self.grid.set_run(self.x + lo, self.y + y, s[lo - x : hi - x], fg, bg, bold)
        return hi - lo

    def text_ellipsis(
        self, x: int, y: int, s: str, max_w: int, fg: int = DEFAULT_FG, bg: int = DEFAULT_BG, bold: bool = False
    ) -> int:
        """Like text() but shows the profile's ellipsis when ``s`` is cut."""
        if max_w <= 0:
            return 0
        s = sanitize(s)
        if len(s) > max_w:
            s = s[: max(0, max_w - 1)] + self.glyphs.ellipsis
        return self.text(x, y, s, fg, bg, bold, max_w=max_w)

    def hline(
        self,
        x: int,
        y: int,
        w: int,
        style: str = "single",
        fg: int = DEFAULT_FG,
        bg: int = DEFAULT_BG,
        bold: bool = False,
    ) -> None:
        self._run(x, y, w, 1, self.glyphs.box(style).h, fg, bg, bold)

    def vline(
        self,
        x: int,
        y: int,
        h: int,
        style: str = "single",
        fg: int = DEFAULT_FG,
        bg: int = DEFAULT_BG,
        bold: bool = False,
    ) -> None:
        self._run(x, y, 1, h, self.glyphs.box(style).v, fg, bg, bold)

    def _run(self, x: int, y: int, w: int, h: int, ch: str | int, fg: int, bg: int, bold: bool) -> None:
        """A rectangle of one character, clipped, with the same character mapping as ``put``."""
        if isinstance(ch, int):
            ch = chr(ch) if 0 <= ch <= 0x10FFFF else PLACEHOLDER
        if ch >= "\x7f" or ch < " ":
            ch = cell_char(ch) or " "
        self.fill(x, y, w, h, ch, fg, bg, bold)

    def box(
        self,
        style: str = "single",
        title_left: str = "",
        title_right: str = "",
        fg: int = DEFAULT_FG,
        bg: int = DEFAULT_BG,
        bold: bool = False,
        title_fg: int | None = None,
        title_bold: bool | None = None,
        accent: Accent | None = None,
    ) -> "Canvas":
        """Draw a border on the canvas edge and return the inner canvas.

        ``accent`` (fg, bg, bold), when given, colours the four corners and the
        title segments; flashing alternates only the accent so a phase change
        costs a few dozen cells instead of the whole border.

        Titles sit on the top edge with one space of padding each side, the
        left one starting at column 2, the right one ending at width-3; the
        right title is dropped when the two would collide, the left one is
        truncated first. Canvases smaller than 2x2 get no border (the inner
        canvas is then the canvas itself)."""
        if self.w < 2 or self.h < 2:
            return self
        c = self.glyphs.box(style)
        w, h = self.w, self.h
        cf, cb, cbold = accent if accent is not None else (fg, bg, bold)
        self.put(0, 0, c.tl, cf, cb, cbold)
        self.put(w - 1, 0, c.tr, cf, cb, cbold)
        self.put(0, h - 1, c.bl, cf, cb, cbold)
        self.put(w - 1, h - 1, c.br, cf, cb, cbold)
        self.hline(1, 0, w - 2, style, fg, bg, bold)
        self.hline(1, h - 1, w - 2, style, fg, bg, bold)
        self.vline(0, 1, h - 2, style, fg, bg, bold)
        self.vline(w - 1, 1, h - 2, style, fg, bg, bold)
        tf = fg if title_fg is None else title_fg
        tb = bold if title_bold is None else title_bold
        tbg = bg
        if accent is not None:
            tf, tbg, tb = accent
        avail = w - 4  # columns 2 .. w-3
        if avail > 0:
            title_left, title_right = sanitize(title_left), sanitize(title_right)
            right = f" {title_right} " if title_right else ""
            left = f" {title_left} " if title_left else ""
            if len(right) > avail:
                right = right[: avail - 1] + " " if avail >= 2 else ""
            room_left = avail - len(right) - (1 if right and left else 0)
            if len(left) > room_left:
                left = (left[: room_left - 1] + " ") if room_left >= 2 else ""
            if left:
                self.text(2, 0, left, tf, tbg, tb)
            if right:
                self.text(w - 2 - len(right), 0, right, tf, tbg, tb)
        return self.sub(1, 1, w - 2, h - 2)
