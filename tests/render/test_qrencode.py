"""The QR encoder (#132): spec vectors, capacity tables, and a round trip through a test-only decoder."""

from __future__ import annotations

import pytest

from tests.render.qrdecode import decode
from ttywall.render import qrencode as Q


def test_reed_solomon_known_vector():
    # the well-known 1-M "HELLO WORLD" example: data codewords and the 10 error correction codewords
    data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
    assert Q.rs_remainder(data, 10) == [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]


def test_format_information_known_words():
    assert Q.format_bits("M", 0) == 0b101010000010010
    assert Q.format_bits("L", 0) == 0b111011111000100
    assert Q.format_bits("H", 7) == 0b000100000111011
    assert Q.version_bits(7) == 0x07C94  # the standard's table: version 7
    assert Q.version_bits(10) == 0x0A4D3


def test_byte_capacities_match_the_standard():
    assert [Q.byte_capacity(v, "L") for v in range(1, 11)] == [17, 32, 53, 78, 106, 134, 154, 192, 230, 271]
    assert [Q.byte_capacity(v, "M") for v in range(1, 11)] == [14, 26, 42, 62, 84, 106, 122, 152, 180, 213]
    assert [Q.byte_capacity(v, "Q") for v in range(1, 11)] == [11, 20, 32, 46, 60, 74, 86, 108, 130, 151]
    assert [Q.byte_capacity(v, "H") for v in range(1, 11)] == [7, 14, 24, 34, 44, 58, 64, 84, 98, 119]


def test_alignment_positions():
    assert Q.alignment_positions(1) == []
    assert Q.alignment_positions(2) == [6, 18]
    assert Q.alignment_positions(7) == [6, 22, 38]
    assert Q.alignment_positions(10) == [6, 28, 50]


def test_structure():
    c = Q.encode("hello", "M")
    assert c.version == 1 and c.size == 21
    m = c.modules
    assert all(m[6][i] == (i % 2 == 0) for i in range(8, 13))  # timing
    assert m[0][:7] == (True,) * 7 and m[6][:7] == (True,) * 7 and m[1][1] is False  # finder
    assert m[13][8] is True  # the dark module


@pytest.mark.parametrize("ecl", Q.ECLS)
@pytest.mark.parametrize("n", [1, 7, 17, 18, 40, 100, 119, 600])
def test_round_trip(ecl, n):
    text = ("ttywall QR \u00e9 " * 60).encode()[:n]
    if n > Q.byte_capacity(Q.MAX_VERSION, ecl):
        with pytest.raises(Q.QrError):
            Q.encode(text, ecl)
        return
    c = Q.encode(text, ecl)
    assert c.ecl == ecl and 1 <= c.version <= Q.MAX_VERSION
    assert decode(c.modules) == text
    assert c.version == min(v for v in range(1, Q.MAX_VERSION + 1) if Q.byte_capacity(v, ecl) >= n)  # smallest version


@pytest.mark.parametrize("n", [271, 151, 213])
def test_largest_payloads(n):
    ecl = {271: "L", 151: "Q", 213: "M"}[n]
    text = bytes((i * 7 + 3) % 256 for i in range(n))
    c = Q.encode(text, ecl)
    assert c.version == 10 and decode(c.modules) == text


def test_every_version_decodes():
    seen = set()
    for ecl in Q.ECLS:
        for v in range(1, Q.MAX_VERSION + 1):
            text = bytes((i * 31 + v) % 251 for i in range(Q.byte_capacity(v, ecl)))
            c = Q.encode(text, ecl)
            assert c.version == v and decode(c.modules) == text
            seen.add(c.mask)
    assert len(seen) >= 4  # the mask search really picks different masks


def test_too_long_and_bad_level():
    with pytest.raises(Q.QrError):
        Q.encode(b"x" * 2954, "L")
    with pytest.raises(Q.QrError):
        Q.encode("x", "Z")


def test_format_information_survives_a_damaged_copy():
    c = Q.encode("damage", "Q")
    m = [list(r) for r in c.modules]
    for i in range(6):
        m[i][8] = not m[i][8]  # spoil the first copy
    assert decode(m) == b"damage"


def test_big_versions_known_capacities():
    # ISO/IEC 18004: version 40 holds 3706 codewords and 2953 / 2331 / 1663 / 1273 bytes
    assert Q._TOTAL_CODEWORDS[39] == 3706 and Q._TOTAL_CODEWORDS[9] == 346
    assert [Q.byte_capacity(40, e) for e in "LMQH"] == [2953, 2331, 1663, 1273]
    assert Q.byte_capacity(11, "L") == 321
