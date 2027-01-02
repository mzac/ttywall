"""A tiny TrueType font made here, so that the tests need no CJK font: every letter asked for is a filled square with a
hole (unlike a missing letter, which has no ink)."""
from __future__ import annotations

import struct

UNITS = 1000


def _glyph(x0: int, y0: int, x1: int, y1: int) -> bytes:
    """Two contours: a square and a hole in it."""
    inner = 200
    outer = [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
    hole = [(x0 + inner, y0 + inner), (x1 - inner, y0 + inner), (x1 - inner, y1 - inner), (x0 + inner, y1 - inner)]
    points = outer + hole
    out = struct.pack(">hhhhh", 2, x0, y0, x1, y1) + struct.pack(">HHH", 3, 7, 0) + bytes([1] * len(points))
    for axis in (0, 1):
        last = 0
        for p in points:
            out += struct.pack(">h", p[axis] - last)
            last = p[axis]
    return out + b"\0" * (-len(out) % 4)


def _format4(mapping: dict[int, int]) -> bytes:
    codes = sorted(mapping) + [0xFFFF]
    n = len(codes)
    search = 2 * (1 << (n.bit_length() - 1))
    deltas = [(mapping.get(c, 0) - c) & 0xFFFF if c != 0xFFFF else 1 for c in codes]
    body = struct.pack(f">{n}H", *codes) + b"\0\0" + struct.pack(f">{n}H", *codes)
    body += struct.pack(f">{n}H", *deltas) + struct.pack(f">{n}H", *([0] * n))
    head = struct.pack(">HHHHHHH", 4, 14 + len(body), 0, n * 2, search, search.bit_length() - 2, n * 2 - search)
    return struct.pack(">HHHHI", 0, 1, 3, 1, 12) + head + body


def build(chars: str) -> bytes:
    glyphs = [b""] + [_glyph(50, -50, 950, 850) for _ in chars]
    offsets = [0]
    for g in glyphs:
        offsets.append(offsets[-1] + len(g))
    n = len(glyphs)
    name = "Tiny".encode("utf-16-be")
    tables = {
        b"cmap": _format4({ord(c): i for i, c in enumerate(chars, 1)}),
        b"glyf": b"".join(glyphs),
        b"head": struct.pack(">IIIIHHqqhhhhHHhhh", 0x10000, 0x10000, 0, 0x5F0F3CF5, 3, UNITS, 0, 0, 0, -200, 1000,
                             900, 0, 8, 2, 1, 0),
        b"hhea": struct.pack(">IhhhHhhhhhhhhhhhH", 0x10000, 900, -200, 0, UNITS, 0, 0, 1000, 1, 0, 0, 0, 0, 0, 0, 0, n),
        b"hmtx": b"".join(struct.pack(">Hh", UNITS, 50) for _ in range(n)),
        b"loca": struct.pack(f">{n + 1}I", *offsets),
        b"maxp": struct.pack(">IHHHHHHHHHHHHHH", 0x10000, n, 8, 2, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0),
        b"name": struct.pack(">HHHHHHHHH", 0, 1, 18, 3, 1, 0x409, 1, len(name), 0) + name,
        b"post": struct.pack(">IIhhIIIII", 0x30000, 0, -100, 50, 0, 0, 0, 0, 0),
    }
    at = 12 + 16 * len(tables)
    directory, data = b"", b""
    for tag, body in sorted(tables.items()):
        directory += struct.pack(">4sIII", tag, 0, at + len(data), len(body))
        data += body + b"\0" * (-len(body) % 4)
    return struct.pack(">IHHHH", 0x10000, len(tables), 128, 3, len(tables) * 16 - 128) + directory + data
