"""A tiny terminal model: replays ANSI emitted by the differ onto a Grid."""

from __future__ import annotations

import re
import unicodedata

from ttywall.render.cells import ATTR_BOLD, Grid
from ttywall.render.term import TermProfile

_TOKEN = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])|\x1b\]P[0-9A-Fa-f]{7}|\x1b\][0-9;]*[^\x1b\x07]*(?:\x1b\\|\x07)|(.)", re.S)


class TermModel:
    def __init__(self, cols: int, rows: int, linux: bool) -> None:
        self.grid = Grid(cols, rows)
        self.linux = linux
        self.x = self.y = 0
        self.fg, self.bg, self.bold = 7, 0, False
        self.wrap = True
        self.linefeeds = 0
        self.wrapped = False  # set if a write ever needed autowrap

    def _sgr(self, params: list[int]) -> None:
        for p in params or [0]:
            if p == 0:
                self.fg, self.bg, self.bold = 7, 0, False
            elif p == 1:
                self.bold = True
            elif p == 22:
                self.bold = False
            elif 30 <= p <= 37:
                self.fg = p - 30
            elif 40 <= p <= 47:
                self.bg = p - 40
            elif 90 <= p <= 97:
                self.fg = p - 90 + 8
            elif 100 <= p <= 107:
                self.bg = p - 100 + 8
            else:
                raise AssertionError(f"unsupported SGR {p}")

    def feed(self, data: bytes) -> None:
        text = data.decode("utf-8")
        for m in _TOKEN.finditer(text):
            if m.group(2):
                self._csi(m.group(1), m.group(2))
            elif m.group(3) is not None:
                self._char(m.group(3))
            # OSC palette: ignored

    def _csi(self, params: str, final: str) -> None:
        if params.startswith("?"):
            if params == "?7":
                self.wrap = final == "h"
            return
        nums = [int(p) if p else 0 for p in params.split(";")] if params else []
        if final in "Hf":
            r = (nums[0] if nums and nums[0] else 1) - 1
            c = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
            assert 0 <= r < self.grid.rows and 0 <= c < self.grid.cols, (r, c)
            self.y, self.x = r, c
        elif final == "m":
            self._sgr(nums)
        elif final == "J":
            self.grid.clear()
        else:
            raise AssertionError(f"unsupported CSI {final}")

    @staticmethod
    def width(ch: str) -> int:
        """Like a real (xterm-ish) terminal's wcwidth: 0, 1 or 2 cells."""
        if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            return 0
        return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1

    def _char(self, ch: str) -> None:
        assert ch not in "\n\r\x08\t", "cursor-moving control char emitted"
        w = self.width(ch)
        if w == 0:
            return  # combines with the previous cell; the cursor does not move
        if w == 2:
            # a wide glyph covers two cells and moves the cursor by two
            self.grid.set(self.x, self.y, ch, self.fg, self.bg, self.bold)
            if self.x + 1 < self.grid.cols:
                self.grid.set(self.x + 1, self.y, " ", self.fg, self.bg, self.bold)
            self.x = min(self.x + 2, self.grid.cols - 1)
            return
        if self.x >= self.grid.cols:
            self.wrapped = True
            raise AssertionError("write past last column")
        if self.linux:
            self.grid.set(self.x, self.y, ch, self.fg & 7, self.bg & 7, self.bold)
        else:
            self.grid.set(self.x, self.y, ch, self.fg, self.bg, self.bold)
        if self.x < self.grid.cols - 1:
            self.x += 1
        # at the last column with wrap off the cursor sticks; the differ never
        # relies on it (it re-addresses), so a following write would overwrite it


def normalize(grid: Grid, profile: TermProfile) -> Grid:
    """What a terminal of this profile can actually show of ``grid``."""
    if not profile.name.startswith("linux"):
        return grid
    g = grid.copy()
    for i in range(len(g.fg)):
        if g.fg[i] >= 8 or g.attrs[i] & ATTR_BOLD:
            g.attrs[i] = ATTR_BOLD
        g.fg[i] &= 7
        g.bg[i] &= 7
    return g


def replay(profile: TermProfile, cols: int, rows: int, *chunks: bytes) -> Grid:
    m = TermModel(cols, rows, profile.name.startswith("linux"))
    for c in chunks:
        assert b"\n" not in c and b"\r" not in c
        m.feed(c)
    return m.grid
