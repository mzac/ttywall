"""Palettes of graphics pages (docs/architecture.md D26): 256 entries, 240 phosphor ramp steps + 16 accent entries
(amber, red, cyan, white; 4 levels each), and the folding of entries that look the same on the client's pixel format."""
from __future__ import annotations

import re
from dataclasses import dataclass

RAMP = 240           # palette 0..239 = phosphor ramp; 240..255 = accents
AMBER, RED, CYAN, WHITE = 240, 244, 248, 252   # first of 4 levels each (dim..bright)
KINDS = ("p7", "green", "amber")
TRUECOLOUR_NAMES = {"rgb565z": "rgb565", "xrgb8888z": "xrgb8888"}   # wire name -> pixel format (no Pillow needed)

_ENDS = {"p7": ((0.34, 1.0, 0.16), (0.80, 1.0, 0.92)),
         "green": ((0.10, 1.0, 0.25), (0.70, 1.0, 0.75)),
         "amber": ((1.0, 0.62, 0.04), (1.0, 0.93, 0.70))}


def palette(kind: str = "p7") -> bytes:
    """768 bytes RGB. Phosphor ramp: yellow-green afterglow with a blue-white flash at the top (P7-like), or green,
    or amber. The dim end uses the dominant primary only (on a 5/6/5 panel the other two would switch on in visible
    hue bands); the amber ramp adds a little of its second primary earlier, so it does not turn red-brown."""
    if kind not in _ENDS:
        raise ValueError(f"unknown phosphor {kind!r}")
    lo, hi = _ENDS[kind]
    dom = max(range(3), key=lambda c: lo[c])
    start, span = (0.12, 0.2) if kind == "amber" else (0.22, 0.3)
    pal = bytearray()
    for i in range(RAMP):
        v = i / (RAMP - 1)
        m = max(0.0, (v - 0.62) / 0.38) ** 1.5
        k = min(1.0, max(0.0, (v - start) / span))
        for c in range(3):
            x = lo[c] * (1 - m) + hi[c] * m
            pal.append(min(255, round(255 * v * (x if c == dom else x * k))))
    for base in ((255, 176, 0), (255, 48, 32), (64, 224, 255), (235, 245, 235)):
        for lv in (0.35, 0.55, 0.8, 1.0):
            pal += bytes(round(c * lv) for c in base)
    return bytes(pal)


@dataclass(frozen=True)
class PixelFormat:
    """Channel layout of the client's framebuffer: (offset, length) in bits per channel. Only the lengths matter
    for folding colours; the client builds its own conversion tables."""
    r: tuple[int, int]
    g: tuple[int, int]
    b: tuple[int, int]

    @staticmethod
    def parse(fmt: str) -> "PixelFormat":
        """``rgb565``, ``xrgb8888`` or ``bpp:r_off/len,g_off/len,b_off/len`` (wire.md graphics)."""
        if fmt == "rgb565":
            return PixelFormat((11, 5), (5, 6), (0, 5))
        if fmt == "xrgb8888":
            return PixelFormat((16, 8), (8, 8), (0, 8))
        m = re.fullmatch(r"(\d+):(\d+)/(\d+),(\d+)/(\d+),(\d+)/(\d+)", fmt)
        if not m:
            raise ValueError(f"bad pixel format {fmt!r}")
        v = [int(x) for x in m.groups()]
        if v[0] not in (16, 24, 32) or any(not 1 <= v[i] <= 8 for i in (2, 4, 6)):
            raise ValueError(f"unsupported pixel format {fmt!r}")
        return PixelFormat((v[1], v[2]), (v[3], v[4]), (v[5], v[6]))

    @property
    def lossless(self) -> bool:
        return self.r[1] == self.g[1] == self.b[1] == 8


def canon_lut(pal: bytes, fmt: str | PixelFormat | None) -> list[int] | None:
    """256 entries; indices whose colours are the same on the client's pixel format collapse to the first one, so a
    change the panel cannot show is never sent (240 -> 102 distinct on RGB565). None when nothing can fold."""
    pf = PixelFormat.parse(fmt) if isinstance(fmt, str) else fmt
    if pf is None or pf.lossless:
        return None
    lr, lg, lb = (8 - pf.r[1], 8 - pf.g[1], 8 - pf.b[1])
    seen: dict[tuple[int, int, int], int] = {}
    return [seen.setdefault((pal[3 * i] >> lr, pal[3 * i + 1] >> lg, pal[3 * i + 2] >> lb), i) for i in range(256)]
