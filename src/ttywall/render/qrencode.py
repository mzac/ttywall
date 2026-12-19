"""A small QR code encoder (ISO/IEC 18004), pure Python, no dependency (issue #132).

Byte mode only (UTF-8), versions 1-40 (up to 2953 bytes at level L, 1273 at level H), error correction L/M/Q/H, all
eight masks tried and the one with the lowest penalty chosen. ``encode(text, ecl)`` returns a :class:`QrCode`
whose ``modules`` is a list of rows of booleans (True = dark), without the quiet zone.
Algorithm and tables follow the standard (checked in tests/render/test_qrencode.py with a test-only decoder).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

MAX_VERSION = 40
ECLS = ("L", "M", "Q", "H")
_FORMAT_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}
# Per level and version 1..40 (ISO/IEC 18004 table 9): error correction codewords per block, number of blocks.
_ECC_PER_BLOCK = {
    "L": (7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28,
          28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "M": (10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26,
          26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28),
    "Q": (13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30,
          28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "H": (17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28,
          30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
}
_BLOCKS = {
    "L": (1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8,
          8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25),
    "M": (1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16,
          17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49),
    "Q": (1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20,
          23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68),
    "H": (1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25,
          25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81),
}


def _raw_codewords(version: int) -> int:
    """Whole codewords in the symbol after the function patterns (the remainder bits are left out)."""
    n = (16 * version + 128) * version + 64
    if version >= 2:
        a = version // 7 + 2
        n -= (25 * a - 10) * a - 55
        if version >= 7:
            n -= 36
    return n // 8


_TOTAL_CODEWORDS = tuple(_raw_codewords(v) for v in range(1, 41))


class QrError(ValueError):
    pass


@dataclass(frozen=True)
class QrCode:
    version: int
    ecl: str
    mask: int
    modules: tuple[tuple[bool, ...], ...]

    @property
    def size(self) -> int:
        return len(self.modules)


def data_codewords(version: int, ecl: str) -> int:
    return _TOTAL_CODEWORDS[version - 1] - _ECC_PER_BLOCK[ecl][version - 1] * _BLOCKS[ecl][version - 1]


def byte_capacity(version: int, ecl: str) -> int:
    """Bytes that fit in byte mode: data bits minus the 4-bit mode and the length field (8 bits, 16 from version 10)."""
    return (data_codewords(version, ecl) * 8 - 4 - (8 if version < 10 else 16)) // 8


# ---- Reed-Solomon over GF(256), polynomial 0x11D ---------------------------------------------

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gmul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


@lru_cache(maxsize=None)
def _generator(degree: int) -> tuple[int, ...]:
    """Coefficients (highest power first, leading 1 omitted) of the product of (x - a^i), i < degree."""
    poly = [1]
    for i in range(degree):
        nxt = poly + [0]
        for j, c in enumerate(poly):
            nxt[j + 1] ^= _gmul(c, _EXP[i])
        poly = nxt
    return tuple(poly[1:])


def rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = _generator(degree)
    rem = [0] * degree
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for i, c in enumerate(gen):
                rem[i] ^= _gmul(c, f)
    return rem


# ---- bitstream ---------------------------------------------------------------------------------


def _bits(value: int, n: int) -> list[int]:
    return [(value >> (n - 1 - i)) & 1 for i in range(n)]


def _data_codewords(payload: bytes, version: int, ecl: str) -> list[int]:
    cap = data_codewords(version, ecl) * 8
    bits = _bits(0b0100, 4) + _bits(len(payload), 8 if version < 10 else 16)
    for b in payload:
        bits += _bits(b, 8)
    bits += [0] * min(4, cap - len(bits))
    bits += [0] * (-len(bits) % 8)
    out = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    while len(out) < cap // 8:
        out.append(pad[(len(out) - len(bits) // 8) % 2])
    return out


def _interleave(data: list[int], version: int, ecl: str) -> list[int]:
    nblocks, ecc = _BLOCKS[ecl][version - 1], _ECC_PER_BLOCK[ecl][version - 1]
    total = _TOTAL_CODEWORDS[version - 1]
    short = total // nblocks - ecc  # data codewords of a short block; the last blocks have one more
    nshort = nblocks - total % nblocks
    blocks, eccs, k = [], [], 0
    for i in range(nblocks):
        n = short + (0 if i < nshort else 1)
        d = data[k:k + n]
        k += n
        blocks.append(d)
        eccs.append(rs_remainder(d, ecc))
    out = []
    for i in range(short + 1):
        for b in blocks:
            if i < len(b):
                out.append(b[i])
    for i in range(ecc):
        for e in eccs:
            out.append(e[i])
    return out


# ---- matrix --------------------------------------------------------------------------------------


def alignment_positions(version: int) -> list[int]:
    if version == 1:
        return []
    n = version // 7 + 2
    step = (version * 8 + n * 3 + 5) // (n * 4 - 4) * 2
    size = version * 4 + 17
    return [6] + [size - 7 - (n - 2 - i) * step for i in range(n - 1)]


def format_bits(ecl: str, mask: int) -> int:
    data = (_FORMAT_BITS[ecl] << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


class _Matrix:
    def __init__(self, version: int, ecl: str) -> None:
        self.version, self.ecl = version, ecl
        self.size = n = version * 4 + 17
        self.m = [[False] * n for _ in range(n)]
        self.func = [[False] * n for _ in range(n)]
        self._patterns()
        self.draw_format(0)  # reserve the area

    def _set(self, x: int, y: int, dark: bool) -> None:
        self.m[y][x] = dark
        self.func[y][x] = True

    def _patterns(self) -> None:
        n = self.size
        for i in range(n):
            self._set(6, i, i % 2 == 0)
            self._set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < n and 0 <= y < n:
                        self._set(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = alignment_positions(self.version)
        for i, cy in enumerate(pos):
            for j, cx in enumerate(pos):
                if (i == 0 and j == 0) or (i == 0 and j == len(pos) - 1) or (i == len(pos) - 1 and j == 0):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self._set(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
        if self.version >= 7:
            bits = version_bits(self.version)
            for i in range(18):
                bit = bool((bits >> i) & 1)
                a, b = n - 11 + i % 3, i // 3
                self._set(a, b, bit)
                self._set(b, a, bit)

    def draw_format(self, mask: int) -> None:
        bits, n = format_bits(self.ecl, mask), self.size
        bit = lambda i: bool((bits >> i) & 1)  # noqa: E731
        for i in range(6):
            self._set(8, i, bit(i))
        self._set(8, 7, bit(6))
        self._set(8, 8, bit(7))
        self._set(7, 8, bit(8))
        for i in range(9, 15):
            self._set(14 - i, 8, bit(i))
        for i in range(8):
            self._set(n - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self._set(8, n - 15 + i, bit(i))
        self._set(8, n - 8, True)  # the always-dark module

    def place(self, codewords: list[int]) -> None:
        n, i, total = self.size, 0, len(codewords) * 8
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    y = n - 1 - vert if ((right + 1) & 2) == 0 else vert
                    if not self.func[y][x] and i < total:
                        self.m[y][x] = bool((codewords[i >> 3] >> (7 - (i & 7))) & 1)
                        i += 1
            right -= 2

    def apply_mask(self, mask: int) -> None:
        for y in range(self.size):
            for x in range(self.size):
                if not self.func[y][x] and mask_bit(mask, x, y):
                    self.m[y][x] = not self.m[y][x]


def mask_bit(mask: int, x: int, y: int) -> bool:
    return (
        (x + y) % 2 == 0, y % 2 == 0, x % 3 == 0, (x + y) % 3 == 0, (x // 3 + y // 2) % 2 == 0,
        x * y % 2 + x * y % 3 == 0, (x * y % 2 + x * y % 3) % 2 == 0, ((x + y) % 2 + x * y % 3) % 2 == 0,
    )[mask]


def _penalty(m: list[list[bool]]) -> int:
    n = len(m)
    score = 0
    lines = [row for row in m] + [[m[y][x] for y in range(n)] for x in range(n)]
    pat1, pat2 = "10111010000", "00001011101"
    for line in lines:
        run = 1
        for i in range(1, n):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + run - 5
                run = 1
        if run >= 5:
            score += 3 + run - 5
        s = "".join("1" if v else "0" for v in line)
        for pat in (pat1, pat2):
            k = s.find(pat)
            while k >= 0:
                score += 40
                k = s.find(pat, k + 1)
    for y in range(n - 1):
        for x in range(n - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(sum(r) for r in m)
    k = -(-abs(dark * 20 - n * n * 10) // (n * n)) - 1
    return score + 10 * max(0, k)


@lru_cache(maxsize=64)
def _encode(payload: bytes, ecl: str) -> QrCode:
    version = next((v for v in range(1, MAX_VERSION + 1) if len(payload) <= byte_capacity(v, ecl)), 0)
    if not version:
        raise QrError(f"too much data for a QR code here: {len(payload)} bytes, at most "
                      f"{byte_capacity(MAX_VERSION, ecl)} at level {ecl}")
    codewords = _interleave(_data_codewords(payload, version, ecl), version, ecl)
    base = _Matrix(version, ecl)
    base.place(codewords)
    best: tuple[int, int, list[list[bool]]] | None = None
    for mask in range(8):
        base.apply_mask(mask)
        base.draw_format(mask)
        pen = _penalty(base.m)
        if best is None or pen < best[0]:
            best = (pen, mask, [row[:] for row in base.m])
        base.apply_mask(mask)  # undo (the format area is a function module: untouched)
    assert best is not None
    return QrCode(version, ecl, best[1], tuple(tuple(r) for r in best[2]))


def encode(text: str | bytes, ecl: str = "M") -> QrCode:
    """The QR code of ``text`` (UTF-8) at error correction level ``ecl`` (L, M, Q or H)."""
    if ecl not in ECLS:
        raise QrError(f"error correction level {ecl!r}: use L, M, Q or H")
    payload = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    return _encode(payload, ecl)
