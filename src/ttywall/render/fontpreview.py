"""Console font preview (issue #146): a sample of a dashboard drawn on a cell grid the size of a console font's cell.

The console-setup Terminus fonts (``Uni2-Terminus*``, OFL-1.1, ``render/fonts/console/``) are bundled: for them the
sample is drawn from the PSF bitmaps themselves, pixel-exact, with the glyphs the display client patches into the
font on the device (block elements, its own ``▼ ▶``) drawn the way the client draws them. Any other font has no
bitmaps on the server: then letters come from the bundled DejaVu Sans Mono without anti-aliasing in the font's cell
size (an approximation, labelled as such), block, line and arrow glyphs cell-exact. Pillow is imported lazily.
"""
from __future__ import annotations

import gzip
import io
import os
import struct
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from ttywall.core.dashboards import FONT_NAME, font_cell
from ttywall.render import themes as T

# standard panel resolutions the grid of a font is shown for
RESOLUTIONS = ((1920, 1080), (1280, 720))
DEFAULT_CELL = (8, 16)
CONSOLE_DIR = Path(__file__).parent / "fonts" / "console"

# ---- PSF1 / PSF2 (the Linux console's bitmap font formats) -----------------------------------------------------

PSF1_MAGIC, PSF2_MAGIC = b"\x36\x04", b"\x72\xb5\x4a\x86"


@dataclass(frozen=True)
class PsfFont:
    w: int
    h: int
    bpr: int  # bytes per glyph row
    glyphs: tuple[bytes, ...]
    cmap: dict[int, int]  # code point -> glyph index (from the font's unicode table; identity for the first 256 without)

    def bitmap(self, cp: int) -> bytes | None:
        i = self.cmap.get(cp)
        return None if i is None else self.glyphs[i]

    def pixel(self, glyph: bytes, x: int, y: int) -> bool:
        return bool(glyph[y * self.bpr + x // 8] & (0x80 >> (x % 8)))


def read_psf(data: bytes) -> PsfFont:
    """Parse a PSF1 or PSF2 font (gzip-compressed or not). ValueError for anything else."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    cmap: dict[int, int] = {}
    if data[:2] == PSF1_MAGIC:
        mode, h = data[2], data[3]
        n, w, bpr, off = (512 if mode & 1 else 256), 8, 1, 4
        size = h
        glyphs = tuple(data[off + i * size: off + (i + 1) * size] for i in range(n))
        if len(glyphs[-1]) != size:
            raise ValueError("truncated PSF1 font")
        if mode & 2:  # unicode table: per glyph, UCS-2 code points, 0xFFFE starts sequences, 0xFFFF ends the glyph
            t = data[off + n * size:]
            i, seq = 0, False
            for (v,) in struct.iter_unpack("<H", t[: len(t) // 2 * 2]):
                if i >= n:
                    break
                if v == 0xFFFF:
                    i, seq = i + 1, False
                elif v == 0xFFFE:
                    seq = True
                elif not seq:
                    cmap.setdefault(v, i)
        else:
            cmap = {c: c for c in range(min(n, 256))}
        return PsfFont(w, h, bpr, glyphs, cmap)
    if data[:4] == PSF2_MAGIC:
        if len(data) < 32:
            raise ValueError("truncated PSF2 header")
        _, hs, flags, n, size, h, w = struct.unpack("<IIIIIII", data[4:32])
        bpr = (w + 7) // 8
        if not (0 < w <= 64 and 0 < h <= 128 and 0 < n <= 65536 and size == bpr * h):
            raise ValueError("bad PSF2 header")
        glyphs = tuple(data[hs + i * size: hs + (i + 1) * size] for i in range(n))
        if len(glyphs[-1]) != size:
            raise ValueError("truncated PSF2 font")
        if flags & 1:  # unicode table: per glyph, UTF-8, 0xFE starts sequences, 0xFF ends the glyph
            for i, chunk in enumerate(data[hs + n * size:].split(b"\xff")[:n]):
                for c in chunk.split(b"\xfe")[0].decode("utf-8", "ignore"):
                    cmap.setdefault(ord(c), i)
        else:
            cmap = {c: c for c in range(min(n, 256))}
        return PsfFont(w, h, bpr, glyphs, cmap)
    raise ValueError("not a PSF font")


def bundled(name: str) -> Path | None:
    """The bundled PSF file of console font ``name``, or None (only the console-setup Terminus set is bundled)."""
    if not isinstance(name, str) or not FONT_NAME.match(name):
        return None
    base = os.path.realpath(CONSOLE_DIR)
    full = os.path.realpath(os.path.join(base, name + ".psf.gz"))
    if not full.startswith(base + os.sep):  # never outside the bundled font directory
        return None
    p = Path(full)
    return p if p.is_file() else None


@lru_cache(maxsize=32)
def load_psf(name: str) -> PsfFont | None:
    p = bundled(name)
    return read_psf(p.read_bytes()) if p else None


def is_exact(name: str) -> bool:
    """True when the preview of ``name`` is drawn from the font's own bitmaps."""
    return bundled(name) is not None


# Glyphs the display client adds to the font on the device (client/ttywall-tty, patch_font) when the font lacks them;
# ▼ and ▶ it always redraws. Same shapes as the client's _block_glyph.
_CLIENT_BLOCKS = (0x2580, 0x2584, 0x258C, 0x2590, 0x2593, 0x2581, 0x2582, 0x2583, 0x2585, 0x2586, 0x2587)
_CLIENT_ALWAYS = (0x25BC, 0x25B6)


def _client_shape(cp: int, w: int, h: int) -> Callable[[int, int], bool] | None:
    if 0x2581 <= cp <= 0x2587:
        top = h - round(h * (cp - 0x2580) / 8)
        return lambda x, y: y >= top
    mx, my = w // 2, h // 2
    return {
        0x2580: lambda x, y: y < my,
        0x2584: lambda x, y: y >= my,
        0x258C: lambda x, y: x < mx,
        0x2590: lambda x, y: x >= mx,
        0x2593: lambda x, y: (x + 2 * y) % 4 != 0,
        0x25BC: lambda x, y: h // 4 <= y < h * 3 // 4 and abs(2 * x + 1 - w) <= (h * 3 // 4 - y) * w // (h // 2),
        0x25B6: lambda x, y: h // 4 <= y < h * 3 // 4 and x < w - 1 and
        abs(2 * y + 1 - h) <= (w - 1 - x) * (h // 2) // max(1, w - 1),
    }.get(cp)


# the box lines the client makes from the light ones (patch_font, #543); the junctions of the double lines, which not
# every font has room for, are not drawn here
_CLIENT_HEAVY = {0x2501: 0x2500, 0x2503: 0x2502, 0x250F: 0x250C, 0x2513: 0x2510, 0x2517: 0x2514, 0x251B: 0x2518}
_CLIENT_DASHED = {0x254C: 0x2500, 0x254E: 0x2502}
_CLIENT_ARMS = {0x2550: (0x2500, "lr"), 0x2551: (0x2502, "ud"), 0x2554: (0x250C, "dr"), 0x2557: (0x2510, "dl"),
                0x255A: (0x2514, "ur"), 0x255D: (0x2518, "ul"), 0x256D: (0x250C, "dr"), 0x256E: (0x2510, "dl"),
                0x2570: (0x2514, "ur"), 0x256F: (0x2518, "ul")}


def _client_arms(font: PsfFont, cp: int) -> Callable[[int, int], bool] | None:
    """The client's ``_arm_shape``: a rounded or double box character around the light ``│`` and ``─``."""
    light, arms = _CLIENT_ARMS.get(cp, (0, ""))
    own, across, down = font.bitmap(cp), font.bitmap(0x2500), font.bitmap(0x2502)
    if not arms or across is None or down is None or own not in (None, font.bitmap(light)):
        return None
    rows = [y for y in range(font.h) if font.pixel(across, 0, y)]
    cols = [x for x in range(font.w) if font.pixel(down, x, 0)]
    if not rows or not cols:
        return None
    w, h, x0, y0, tx, ty = font.w, font.h, cols[0], rows[0], len(cols), len(rows)
    if cp >= 0x256D:
        cx, cy = x0 + tx / 2, y0 + ty / 2
        r = max(1.0, min(cx, w - cx, cy, h - cy) - 0.5)
        sx, sy = 1 if "r" in arms else -1, 1 if "d" in arms else -1

        def curve(x: int, y: int) -> bool:
            dx, dy = (x + 0.5 - cx) * sx, (y + 0.5 - cy) * sy
            if dx < r and dy < r:
                return abs(((r - dx) ** 2 + (r - dy) ** 2) ** 0.5 - r) * 2 <= max(tx, ty)
            return x in cols if dy >= r else y in rows

        return curve
    ox = max(1, min(tx, x0, w - x0 - tx))
    oy = max(1, min(ty, y0, h - y0 - ty))

    def inside(x: int, y: int, xa: int, xb: int, ya: int, yb: int) -> bool:
        if xa <= x < xb:
            return ya <= y < yb or ("u" in arms and y < ya) or ("d" in arms and y >= yb)
        return ya <= y < yb and (("l" in arms and x < xa) or ("r" in arms and x >= xb))

    return lambda x, y: inside(x, y, x0 - ox, x0 + tx + ox, y0 - oy, y0 + ty + oy) and \
        not inside(x, y, x0 - ox + tx, x0 + ox, y0 - oy + ty, y0 + oy)


def _client_border(font: PsfFont, cp: int) -> Callable[[int, int], bool] | None:
    base = _CLIENT_HEAVY.get(cp) or _CLIENT_DASHED.get(cp)
    light = font.bitmap(base) if base else None
    if light is None or font.bitmap(cp) not in (None, light):
        return None
    if cp in _CLIENT_HEAVY:
        n = 1 + max(1, font.w // 8)
        return lambda x, y: any(font.pixel(light, max(0, x - dx), max(0, y - dy)) for dx in range(n) for dy in range(n))
    across = cp == 0x254C
    period = max(2, (font.w if across else font.h) // 2)
    return lambda x, y: font.pixel(light, x, y) and (x if across else y) % period < period - max(1, period // 2)


def glyph_pixels(font: PsfFont, ch: str) -> Callable[[int, int], bool]:
    """The lit pixels of ``ch`` as the display shows it: the client's patched glyph, else the font's, else the font's
    replacement glyph (U+FFFD, else ``?``)."""
    cp = ord(ch)
    shape = _client_shape(cp, font.w, font.h)
    if shape and (cp in _CLIENT_ALWAYS or (cp in _CLIENT_BLOCKS and cp not in font.cmap)):
        return shape
    border = _client_border(font, cp) or _client_arms(font, cp)
    if border:
        return border
    g = font.bitmap(cp) or font.bitmap(0xFFFD) or font.bitmap(ord("?"))
    if g is None:
        return lambda x, y: False
    return lambda x, y: font.pixel(g, x, y)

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

    psf = load_psf(font_name)
    if psf is not None:
        return _render_psf(psf, palette)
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


def _render_psf(font: PsfFont, palette: tuple[str, ...]) -> bytes:
    from PIL import Image

    cw, chh = font.w, font.h
    pal = [_rgb(c) for c in palette]
    im = Image.new("RGB", (SAMPLE_COLS * cw, SAMPLE_ROWS * chh), pal[0])
    px = im.load()
    for r, row in enumerate(_SAMPLE):
        col = 0
        for text, idx in row:
            fg = pal[idx % 16]
            for ch in text:
                if ch != " ":
                    lit = glyph_pixels(font, ch)
                    x0, y0 = col * cw, r * chh
                    for y in range(chh):
                        for x in range(cw):
                            if lit(x, y):
                                px[x0 + x, y0 + y] = fg
                col += 1
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue()


# ---- a whole cell grid (the page editor's graphics preview, #243) ------------------------------------------------


@lru_cache(maxsize=4096)
def _mask(name: str, cell: tuple[int, int], ch: str) -> Any:
    """The lit pixels of ``ch`` in cell ``cell`` as an "L" image: the bitmaps of the bundled font ``name``, else the
    approximation of ``render_png``."""
    from PIL import Image, ImageDraw, ImageFont

    cw, chh = cell
    im = Image.new("L", cell, 0)
    psf = load_psf(name) if name else None
    if psf is not None:
        lit = glyph_pixels(psf, ch)
        im.putdata([255 if x < psf.w and y < psf.h and lit(x, y) else 0 for y in range(chh) for x in range(cw)])
        return im
    from ttywall.render.gfx.scene import FONT_REGULAR

    d = ImageDraw.Draw(im)
    d.fontmode = "1"
    if not _lines(d, ch, 0, 0, cw, chh, 255):
        f = ImageFont.truetype(str(FONT_REGULAR), max(6, min(round(chh * 0.78), int(cw / 0.602))))
        asc, desc = f.getmetrics()
        d.text((int((cw - f.getlength("M")) // 2), (chh - asc - desc) // 2), ch, font=f, fill=255, anchor="la")
    return im


def draw_grid(grid: Any, font_name: str, cell: tuple[int, int], palette: tuple[str, ...]) -> Any:
    """``grid`` (``render.cells.Grid``, already in the theme's slots) as the Linux console shows it: bold takes the
    bright variant of colours 0-7, backgrounds are the first eight."""
    from PIL import Image

    cw, chh = cell
    pal = [_rgb(c) for c in palette]
    im = Image.new("RGB", (max(1, grid.cols * cw), max(1, grid.rows * chh)), pal[0])
    for y in range(grid.rows):
        for x in range(grid.cols):
            i = y * grid.cols + x
            fg, bg = grid.fg[i] % 16, grid.bg[i] % 16
            if grid.attrs[i] & 1 and fg < 8:
                fg += 8
            bg %= 8
            box = (x * cw, y * chh, (x + 1) * cw, (y + 1) * chh)
            if bg:
                im.paste(pal[bg], box)
            cp = grid.cp[i]
            if cp != 32 and cp >= 32:
                im.paste(pal[fg], box, _mask(font_name, cell, chr(cp)))
    return im
