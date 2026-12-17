"""Console font preview (issue #146): a sample of a dashboard drawn on a cell grid the size of a console font's cell.

The server has no console (PSF) fonts, so letters and digits come from the bundled DejaVu Sans Mono, drawn without
anti-aliasing into the font's cell size, and the block, line and arrow glyphs are drawn cell-exact. It shows the
cell size, the grid and the palette faithfully; the letter shapes are an approximation of the real bitmap font and
the web interface says so. Pillow is imported lazily (the server runs text-only without it).
"""
from __future__ import annotations

import io
from functools import lru_cache
from typing import Any

from ttywall.core.dashboards import font_cell
from ttywall.render import themes as T

# standard panel resolutions the grid of a font is shown for
RESOLUTIONS = ((1920, 1080), (1280, 720))
DEFAULT_CELL = (8, 16)

# the sample: rows of (text, palette index) runs; 36 columns
_BORDER, _GREY, _WHITE, _RED, _AMBER, _GREEN, _CYAN = 7, 7, 15, 9, 11, 10, 14
_L, _R = 23, 12  # inner widths of the two panels


def _pad(*runs: tuple[str, int], width: int) -> tuple[tuple[str, int], ...]:
    used = sum(len(t) for t, _ in runs)
    return (*runs, (" " * (width - used), _GREY))


def _rule(left: str, mid: str, right: str, title_l: str = "", title_r: str = "") -> tuple[tuple[str, int], ...]:
    def seg(title: str, n: int) -> str:
        t = f"─ {title} " if title else ""
        return t + "─" * (n - len(t))
    return ((left + seg(title_l, _L) + mid + seg(title_r, _R) + right, _BORDER),)


_SAMPLE: tuple[tuple[tuple[str, int], ...], ...] = (
    _pad((" TTYWALL  page 1/3 OVERVIEW", _GREY), width=_L + _R + 3),
    _pad((" CRIT 1   WARN 2   OK 14", _WHITE), width=_L + _R + 3),
    _rule("┌", "┬", "┐", "PROBLEMS", "NODES"),
    (("│", _BORDER), *_pad((" ", _GREY), ("CRIT", _RED), (" node1 disk full", _GREY), width=_L), ("│", _BORDER),
     *_pad((" ", _GREY), ("▲ ", _GREEN), ("12 up", _GREY), width=_R), ("│", _BORDER)),
    (("│", _BORDER), *_pad((" ", _GREY), ("WARN", _AMBER), (" ups-rack on batt", _GREY), width=_L), ("│", _BORDER),
     *_pad((" ", _GREY), ("▼ ", _RED), ("1 down", _GREY), width=_R), ("│", _BORDER)),
    _rule("├", "┼", "┤"),
    (("│", _BORDER), *_pad((" ttywall 0123456789 ▲▼", _GREY), width=_L), ("│", _BORDER),
     *_pad((" ", _GREY), ("░▒▓█", _CYAN), ("▀▄▌▐", _CYAN), width=_R), ("│", _BORDER)),
    _rule("└", "┴", "┘"),
)
SAMPLE_COLS = max(sum(len(t) for t, _ in row) for row in _SAMPLE)
SAMPLE_ROWS = len(_SAMPLE)


def cell_of(name: str) -> tuple[int, int] | None:
    return font_cell(name)


def grids(cell: tuple[int, int]) -> dict[str, list[int]]:
    return {f"{w}x{h}": [w // cell[0], h // cell[1]] for w, h in RESOLUTIONS}


def _lines(d: Any, ch: str, x: int, y: int, cw: int, chh: int, fg: tuple[int, int, int]) -> bool:
    """Block, line and arrow glyphs, cell-exact. False for a glyph that is not one of them."""
    mx, my = x + cw // 2, y + chh // 2
    if ch == "█":
        d.rectangle((x, y, x + cw - 1, y + chh - 1), fill=fg)
    elif ch == "▀":
        d.rectangle((x, y, x + cw - 1, y + chh // 2 - 1), fill=fg)
    elif ch == "▄":
        d.rectangle((x, y + chh // 2, x + cw - 1, y + chh - 1), fill=fg)
    elif ch == "▌":
        d.rectangle((x, y, x + cw // 2 - 1, y + chh - 1), fill=fg)
    elif ch == "▐":
        d.rectangle((x + cw // 2, y, x + cw - 1, y + chh - 1), fill=fg)
    elif ch in "░▒▓":
        for yy in range(chh):
            for xx in range(cw):
                if (ch == "░" and xx % 2 == 0 and yy % 2 == 0) or (ch == "▒" and (xx + yy) % 2 == 0) \
                        or (ch == "▓" and not (xx % 2 and yy % 2)):
                    d.point((x + xx, y + yy), fill=fg)
    elif ch in "│─┼┌┐└┘├┤┬┴":
        up, down = ch in "│┼└┘├┤┴", ch in "│┼┌┐├┤┬"
        left, right = ch in "─┼┐┘┤┬┴", ch in "─┼┌└├┬┴"
        if up or down:
            d.line((mx, y if up else my, mx, y + chh - 1 if down else my), fill=fg)
        if left or right:
            d.line((x if left else mx, my, x + cw - 1 if right else mx, my), fill=fg)
    elif ch in "▲▼":
        pad = max(1, cw // 6)
        top, bot = y + chh // 4, y + chh - chh // 4 - 1
        pts = [(mx, top), (x + pad, bot), (x + cw - 1 - pad, bot)] if ch == "▲" else \
              [(mx, bot), (x + pad, top), (x + cw - 1 - pad, top)]
        d.polygon(pts, fill=fg)
    else:
        return False
    return True


def _rgb(hexcol: str) -> tuple[int, int, int]:
    h = hexcol.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def render_png(font_name: str, theme: T.Theme | None = None) -> bytes:
    """The sample at 1:1 (one image pixel per display pixel) in ``theme``'s palette, as PNG bytes."""
    return _render(font_name, (theme or T.DEFAULT).key, (theme or T.DEFAULT).palette)


@lru_cache(maxsize=128)
def _render(font_name: str, theme_key: tuple[str, str], palette: tuple[str, ...]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    from ttywall.render.gfx.scene import FONT_REGULAR

    cw, chh = font_cell(font_name) or DEFAULT_CELL
    size = max(6, min(round(chh * 0.78), int(cw / 0.602)))
    f = ImageFont.truetype(str(FONT_REGULAR), size)
    asc, desc = f.getmetrics()
    adv = f.getlength("M")
    pal = [_rgb(c) for c in palette]
    im = Image.new("RGB", (SAMPLE_COLS * cw, SAMPLE_ROWS * chh), pal[0])
    d = ImageDraw.Draw(im)
    d.fontmode = "1"  # no anti-aliasing: pixel-exact like a bitmap font
    for r, row in enumerate(_SAMPLE):
        col = 0
        for text, idx in row:
            fg = pal[idx % 16]
            for ch in text:
                x, y = col * cw, r * chh
                if ch != " " and not _lines(d, ch, x, y, cw, chh, fg):
                    d.text((x + int((cw - adv) // 2), y + (chh - asc - desc) // 2), ch, font=f, fill=fg, anchor="la")
                col += 1
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue()
