"""The console font patch (client ``patch_font``): block elements put into unused legacy slots of a PSF font."""

from __future__ import annotations

import gzip
import struct

import pytest

BLOCKS = "▀▄▌▐▓▁▂▃▅▆▇"
LEGACY = "☺☻↕↨∟☼⌐⌠⌡⇔⇕⇐⇑⇓⌂"


def _table(n: int) -> list[list[int]]:
    """A stock-like map: ASCII, a few box characters, the CP437 leftovers each in their own slot, one shared slot
    (┌ and ╔ drawn alike, as Uni2-Terminus does)."""
    t: list[list[int]] = [[] for _ in range(n)]
    for i in range(32, 127):
        t[i] = [i]
    for i, ch in enumerate(LEGACY):
        t[1 + i] = [ord(ch)]
    t[199] = [ord("─"), ord("═")]
    t[200] = [ord("┌"), ord("╔")]
    t[201] = [ord("░")]
    t[202] = [ord("█")]
    t[203] = [ord("↓"), ord("▼"), ord("▾")]
    return t


def psf1(h: int = 16) -> bytes:
    n = 512
    out = bytearray(b"\x36\x04" + bytes([0x03, h]))
    out += bytes(n * h)
    for cps in _table(n):
        for c in cps:
            out += struct.pack("<H", c)
        out += b"\xff\xff"
    return gzip.compress(bytes(out))


def psf2(w: int = 10, h: int = 20) -> bytes:
    n, bpr = 512, (w + 7) // 8
    out = bytearray(b"\x72\xb5\x4a\x86" + struct.pack("<IIIIIII", 0, 32, 1, n, bpr * h, h, w))
    out += bytes(n * bpr * h)
    for cps in _table(n):
        out += "".join(chr(c) for c in cps).encode() + b"\xff"
    return bytes(out)


def _map(tt, data: bytes) -> dict[int, int]:
    f = tt._psf_read(data)
    return {c: i for i, cps in enumerate(f["table"]) for c in cps}, f


@pytest.mark.parametrize("make", [psf1, psf2], ids=["psf1", "psf2"])
def test_patch_adds_every_block(tt, make):
    data, ok = tt.patch_font(make())
    assert ok
    m, f = _map(tt, data)
    for ch in BLOCKS:
        assert ord(ch) in m, ch
    # each block got a slot of its own, taken from a legacy symbol
    slots = {m[ord(ch)] for ch in BLOCKS}
    assert len(slots) == len(BLOCKS)
    assert all(1 <= s <= len(LEGACY) for s in slots)
    # what ttywall draws with is untouched
    for ch in "A─┌╔░█":
        assert ord(ch) in m
    # ▼ moved off the arrow's glyph
    assert m[ord("▼")] != m[ord("↓")]


@pytest.mark.parametrize("make,w,h", [(psf1, 8, 16), (psf2, 10, 20)], ids=["8x16", "10x20"])
def test_block_shapes(tt, make, w, h):
    data, _ = tt.patch_font(make())
    m, f = _map(tt, data)
    bpr = f["bpr"]

    def rows(ch):
        g = f["glyphs"][m[ord(ch)]]
        return [int.from_bytes(g[y * bpr:(y + 1) * bpr], "big") >> (bpr * 8 - w) for y in range(h)]

    full = (1 << w) - 1
    upper = rows("▀")
    assert upper[: h // 2] == [full] * (h // 2) and upper[h // 2:] == [0] * (h - h // 2)
    assert rows("▄") == [0] * (h // 2) + [full] * (h - h // 2)
    left = rows("▌")[0]
    assert bin(left).count("1") == w // 2 and left >> (w - w // 2) == (1 << (w // 2)) - 1
    # eighths grow from the bottom, monotonically
    heights = [sum(1 for r in rows(ch) if r == full) for ch in "▁▂▃▅▆▇"]
    assert heights == sorted(heights) and heights[0] >= 1 and heights[-1] < h
    assert all(r in (0, full) for r in rows("▁"))


def test_font_without_room_reports_no_blocks(tt):
    raw = bytearray(gzip.decompress(psf1()))
    # drop the legacy slots: nothing can be given up
    out = bytearray(raw[: 4 + 512 * 16])
    for i, cps in enumerate(_table(512)):
        for c in cps:
            if chr(c) not in LEGACY:
                out += struct.pack("<H", c)
        out += b"\xff\xff"
    _, ok = tt.patch_font(bytes(out))
    assert ok is False


def test_not_a_font(tt):
    with pytest.raises(ValueError):
        tt.patch_font(b"not a font at all")
    no_table = b"\x36\x04\x01\x10" + bytes(512 * 16)
    with pytest.raises(ValueError):
        tt.patch_font(no_table)


def test_patched_font_file_and_system_font(tt, tmp_path, monkeypatch):
    fonts = tmp_path / "consolefonts"
    fonts.mkdir()
    (fonts / "Uni2-Terminus16.psf.gz").write_bytes(psf1())
    (fonts / "Uni2-Terminus32x16.psf.gz").write_bytes(psf1(32))
    monkeypatch.setattr(tt, "FONT_DIR", str(fonts))
    monkeypatch.setattr(tt.font_file, "__defaults__", (str(fonts),))
    state = tmp_path / "state"
    path, ok = tt.patched_font("Uni2-Terminus16", str(state))
    assert ok and path == str(state / "fonts" / "Uni2-Terminus16.psf")
    before = (state / "fonts" / "Uni2-Terminus16.psf").stat().st_mtime_ns
    assert tt.patched_font("Uni2-Terminus16", str(state)) == (path, True)
    assert (state / "fonts" / "Uni2-Terminus16.psf").stat().st_mtime_ns == before  # not rewritten
    assert tt.patched_font("Missing-Font16", str(state)) == ("", False)
    conf = tmp_path / "console-setup"
    conf.write_text('CODESET="Uni2"\nFONTFACE="Terminus"\nFONTSIZE="8x16"\n')
    assert tt.system_font(str(conf)) == "Uni2-Terminus16"
    conf.write_text('CODESET="Uni2"\nFONTFACE="Terminus"\nFONTSIZE="16x32"\n')
    assert tt.system_font(str(conf)) == "Uni2-Terminus32x16"
    conf.write_text('CODESET="Uni2"\nFONTFACE="Nope"\nFONTSIZE="8x16"\n')
    assert tt.system_font(str(conf)) == ""
