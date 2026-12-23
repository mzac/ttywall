"""True-colour pictures on the wire (docs/wire.md section 5, encodings 2 and 3): the picture goes in the client's own
framebuffer format (``rgb565z``: 2 bytes little-endian, ``xrgb8888z``: B, G, R, X), one zlib stream per message, so
the client only inflates and copies. The differ compares 4x4 block means against a tolerance: sensor noise does not
make a picture, a small object still does. No numpy: Pillow's point tables and channel arithmetic do the work."""
from __future__ import annotations

import functools
import struct
import zlib
from typing import Callable

from PIL import Image, ImageChops

from ttywall.render.gfx.differ import TILE, Rect, dirty_rects, rects_from_grid
from ttywall.render.gfx.encoder import (ENC_RGB565Z, ENC_XRGB8888Z, F_END, F_KEY, MAX_RAW, P_HDR, RECT,
                                        split_rects)

ENCODINGS = {"rgb565": ("rgb565z", ENC_RGB565Z, 2), "xrgb8888": ("xrgb8888z", ENC_XRGB8888Z, 4)}
NAMES = {v[0]: k for k, v in ENCODINGS.items()}   # wire name -> pixel format

_R565 = bytes((r >> 3) << 3 for r in range(256))
_G_LO = bytes(((g >> 2) & 7) << 5 for g in range(256))
_G_HI = bytes(g >> 5 for g in range(256))
_B565 = bytes(b >> 3 for b in range(256))


def truecolour_format(fmt: str) -> str | None:
    """The wire name of the true-colour encoding for a client pixel format, or None (indexed pictures only)."""
    e = ENCODINGS.get(fmt)
    return e[0] if e else None


def to_native(img: Image.Image, fmt: str) -> bytes:
    """Pixels of an RGB image in the client's framebuffer format (``rgb565`` or ``xrgb8888``), row after row."""
    if img.mode != "RGB":
        img = img.convert("RGB")
    if fmt == "xrgb8888":
        return img.tobytes("raw", "BGRX")
    if fmt == "rgb565":
        r, g, b = img.split()
        lo = ImageChops.add(g.point(_G_LO), b.point(_B565))
        hi = ImageChops.add(r.point(_R565), g.point(_G_HI))
        return Image.merge("LA", (lo, hi)).tobytes()
    raise ValueError(f"no true-colour encoding for {fmt!r}")


@functools.lru_cache(maxsize=16)
def _above_lut(tol: int) -> bytes:
    return bytes(255 if i > tol else 0 for i in range(256))


def _above(prev: Image.Image, cur: Image.Image, tol: int) -> Image.Image:
    """An L image, 255 where any channel differs by more than ``tol`` (0 and 255 only)."""
    d = ImageChops.difference(prev, cur)
    r, g, b = d.split()
    m = ImageChops.lighter(ImageChops.lighter(r, g), b)
    return m.point(_above_lut(tol))


def dirty_rects_tol(shown: Image.Image | None, cur: Image.Image, tol: int = 8, gap: int = 1) -> list[Rect]:
    """Changed area (16x16 tiles, as ``dirty_rects``) where the 4x4 block means differ by more than ``tol`` in any
    channel. ``tol`` 0 compares every pixel exactly."""
    w, h = cur.size
    if shown is None or shown.size != cur.size:
        return [(0, 0, w, h)] if w and h else []
    if tol <= 0:
        grid = _above(shown, cur, 0).reduce(TILE)
    else:
        q = 4
        grid = _above(shown.reduce(q), cur.reduce(q), tol).reduce(TILE // q)
    return rects_from_grid(grid.tobytes(), grid.size[0], grid.size[1], w, h, gap)


def clip_rects(rects: list[Rect], boxes: list[Rect]) -> list[Rect]:
    """The parts of ``rects`` inside ``boxes``: every result lies in ONE box (tiles are not aligned to the boxes)."""
    out: list[Rect] = []
    for x, y, w, h in rects:
        for bx, by, bw, bh in boxes:
            x0, y0, x1, y1 = max(x, bx), max(y, by), min(x + w, bx + bw), min(y + h, by + bh)
            if x1 > x0 and y1 > y0:
                out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def _native_rects(cur: Image.Image, grp: list[Rect], fmt: str, bpp: int,
                  post: "Callable[[Image.Image], Image.Image] | None" = None) -> list[bytes]:
    """The native pixels of each rectangle. Many small rectangles are cheaper converted as one box (every conversion
    has a fixed cost of tens of microseconds) and cut out of the result; a few, or scattered ones, one by one.
    ``post`` filters each piece before it is converted (night look, brightness)."""
    cut = post or (lambda im: im)
    if len(grp) >= 8:
        bx0 = min(r[0] for r in grp)
        by0 = min(r[1] for r in grp)
        bx1 = max(r[0] + r[2] for r in grp)
        by1 = max(r[1] + r[3] for r in grp)
        if (bx1 - bx0) * (by1 - by0) <= 3 * sum(r[2] * r[3] for r in grp):
            native = to_native(cut(cur.crop((bx0, by0, bx1, by1))), fmt)
            stride = (bx1 - bx0) * bpp
            out = []
            for x, y, w, h in grp:
                a = (y - by0) * stride + (x - bx0) * bpp
                n = w * bpp
                if w == bx1 - bx0:
                    out.append(native[a : a + h * stride])
                else:
                    out.append(b"".join([native[o : o + n] for o in range(a, a + h * stride, stride)]))
            return out
    return [to_native(cut(cur.crop((x, y, x + w, y + h))), fmt) for x, y, w, h in grp]


SMALL_PIXELS, SMALL_LEVEL = 24_000, 6


def encode_true(seq: int, cur: Image.Image, rects: list[Rect], key: bool, fmt: str, level: int = 1,
                post: "Callable[[Image.Image], Image.Image] | None" = None) -> list[bytes]:
    """``P`` payloads for ``rects`` of ``cur`` (RGB) in the pixel format ``fmt``."""
    _name, enc, bpp = ENCODINGS[fmt]
    msgs = []
    groups = split_rects(rects, MAX_RAW // bpp)
    for i, grp in enumerate(groups):
        flags = (F_END if i == len(groups) - 1 else 0) | (F_KEY if key else 0)
        # a few small rectangles (a ticking seconds digit): the better level costs microseconds and saves about a fifth
        # of the bytes, which is most of an idle display's traffic (#656); big pictures keep the cheap level
        small = sum(r[2] * r[3] for r in grp) <= SMALL_PIXELS
        co = zlib.compressobj(max(level, SMALL_LEVEL) if small and not key else level)
        parts = [P_HDR.pack(seq & 0xFFFFFFFF, flags, enc, len(grp))]
        parts += [RECT.pack(*r) for r in grp]
        for chunk in _native_rects(cur, grp, fmt, bpp, post):
            parts.append(co.compress(chunk))
        parts.append(co.flush())
        msgs.append(b"".join(parts))
    return msgs


class TrueColourEncoder:
    """Same surface as ``PictureEncoder`` (``reset``, ``key``, ``delta``, ``seq``) for RGB pictures. ``shown`` is
    what the client has: after a delta only the sent rectangles are pasted into it, so a slow drift adds up until
    it passes the tolerance."""

    def __init__(self, fmt: str, tol: int = 8, level: int = 1, clip: "list[Rect] | None" = None) -> None:
        if fmt not in ENCODINGS:
            raise ValueError(f"no true-colour encoding for {fmt!r}")
        self.fmt, self.tol, self.level = fmt, tol, level
        self.clip = [tuple(r) for r in clip] if clip else None   # a layer: pictures only exist inside these boxes
        self.post: "Callable[[Image.Image], Image.Image] | None" = None   # night look / brightness, on what is sent
        self.shown: Image.Image | None = None
        self._last: Image.Image | None = None
        self.seq = 0

    @property
    def name(self) -> str:
        return ENCODINGS[self.fmt][0]

    def reset(self) -> None:
        self.shown = self._last = None

    def key(self, cur: Image.Image) -> list[bytes]:
        return self._send(cur, list(self.clip) if self.clip else [(0, 0, *cur.size)], True)

    def delta(self, cur: Image.Image) -> list[bytes]:
        if self.shown is None or self.shown.size != cur.size:
            return self.key(cur)
        if cur is self._last:
            return []
        self._last = cur
        rects = dirty_rects_tol(self.shown, cur, self.tol)
        if self.clip:
            rects = clip_rects(rects, self.clip)
        if not rects:
            return []
        msgs = self._send(cur, rects, False, paste=True)
        return msgs

    def _send(self, cur: Image.Image, rects: list[Rect], key: bool, paste: bool = False) -> list[bytes]:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        if cur.mode != "RGB":
            cur = cur.convert("RGB")
        if key or self.shown is None:
            self.shown = cur.copy()
        elif paste:
            for x, y, w, h in rects:
                self.shown.paste(cur.crop((x, y, x + w, y + h)), (x, y))
        self._last = cur
        return encode_true(self.seq, cur, rects, key, self.fmt, self.level, self.post)
