"""Test-only QR decoder (byte mode, versions 1-10): the check that what the widget draws scans.

Reads a module matrix the way a scanner does: the format information (nearest of the 32 valid words), the version
(from the size), unmasking, the zigzag read of the data modules, de-interleaving, a Reed-Solomon check of every block
and the byte-mode payload. It shares only the Reed-Solomon arithmetic and the capacity tables with the encoder; the
function-module map and the placement are written out again here from the standard.
"""

from __future__ import annotations

from ttywall.render import qrencode as Q


def _function_map(version: int) -> list[list[bool]]:
    n = version * 4 + 17
    f = [[False] * n for _ in range(n)]

    def box(x0: int, y0: int, w: int, h: int) -> None:
        for y in range(max(0, y0), min(n, y0 + h)):
            for x in range(max(0, x0), min(n, x0 + w)):
                f[y][x] = True

    box(0, 0, 9, 9)           # top-left finder, separator, format
    box(n - 8, 0, 8, 9)       # top-right
    box(0, n - 8, 9, 8)       # bottom-left
    for i in range(n):
        f[6][i] = f[i][6] = True
    pos = Q.alignment_positions(version)
    for i, cy in enumerate(pos):
        for j, cx in enumerate(pos):
            if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                continue
            box(cx - 2, cy - 2, 5, 5)
    if version >= 7:
        box(n - 11, 0, 3, 6)
        box(0, n - 11, 6, 3)
    return f


def _read_format(m: list[list[bool]]) -> tuple[str, int]:
    n = len(m)
    bits = 0
    # the first copy, around the top-left finder, least significant bit first as written by the standard
    xs = [(8, i) for i in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(14 - i, 8) for i in range(9, 15)]
    for i, (x, y) in enumerate(xs):
        bits |= int(m[y][x]) << i
    second = 0
    ys = [(n - 1 - i, 8) for i in range(8)] + [(8, n - 15 + i) for i in range(8, 15)]
    for i, (x, y) in enumerate(ys):
        second |= int(m[y][x]) << i
    best = None
    for ecl in Q.ECLS:
        for mask in range(8):
            w = Q.format_bits(ecl, mask)
            d = min(bin(w ^ bits).count("1"), bin(w ^ second).count("1"))
            if best is None or d < best[0]:
                best = (d, ecl, mask)
    assert best is not None and best[0] <= 3, "format information unreadable"
    return best[1], best[2]


def decode(m: list[list[bool]] | tuple) -> bytes:
    m = [list(r) for r in m]
    n = len(m)
    assert n >= 21 and (n - 17) % 4 == 0 and all(len(r) == n for r in m), "not a QR symbol size"
    version = (n - 17) // 4
    ecl, mask = _read_format(m)
    func = _function_map(version)
    bits: list[int] = []
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        up = ((right + 1) & 2) == 0
        for vert in range(n):
            y = n - 1 - vert if up else vert
            for x in (right, right - 1):
                if not func[y][x]:
                    bits.append(int(m[y][x] ^ Q.mask_bit(mask, x, y)))
        right -= 2
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits) - 7, 8)]
    total = Q._TOTAL_CODEWORDS[version - 1]
    cw = cw[:total]
    nb, ecc = Q._BLOCKS[ecl][version - 1], Q._ECC_PER_BLOCK[ecl][version - 1]
    short = total // nb - ecc
    nshort = nb - total % nb
    sizes = [short + (0 if i < nshort else 1) for i in range(nb)]
    blocks: list[list[int]] = [[] for _ in range(nb)]
    k = 0
    for i in range(short + 1):
        for b in range(nb):
            if i < sizes[b]:
                blocks[b].append(cw[k])
                k += 1
    eccs: list[list[int]] = [[] for _ in range(nb)]
    for i in range(ecc):
        for b in range(nb):
            eccs[b].append(cw[k])
            k += 1
    data: list[int] = []
    for b in range(nb):
        assert Q.rs_remainder(blocks[b], ecc) == eccs[b], "Reed-Solomon check failed"
        data += blocks[b]
    stream = "".join(f"{c:08b}" for c in data)
    assert stream[:4] == "0100", "not byte mode"
    cb = 8 if version < 10 else 16
    length = int(stream[4:4 + cb], 2)
    body = stream[4 + cb:4 + cb + 8 * length]
    return bytes(int(body[i:i + 8], 2) for i in range(0, len(body), 8))
