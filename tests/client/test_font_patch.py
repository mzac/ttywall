"""The console font patch (client ``patch_font``): block elements put into unused legacy slots of a PSF font."""

from __future__ import annotations

import gzip
import struct

import pytest

from ttywall.render import fontpreview

CONSOLE_DIR = fontpreview.CONSOLE_DIR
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


# ---- heavy, dashed, rounded and double borders (#543) ----

HEAVY, DASHED = "━┃┏┓┗┛", "╌╎"
ROUNDED, DOUBLE, JOINTS = "╭╮╰╯", "═║╔╗╚╝", "╠╣╦╩╬"
# the fonts with enough slots that share a bitmap for the double junctions too
WITH_JOINTS = {"Uni2-Terminus12x6", "Uni2-Terminus14", "Uni2-Terminus18x10", "Uni2-TerminusBold14",
               "Uni2-TerminusBold18x10", "Uni2-TerminusBoldVGA14"}


@pytest.mark.parametrize("path", sorted(CONSOLE_DIR.glob("*.psf.gz")), ids=lambda p: p.name)
def test_borders_fit_every_bundled_font_without_losing_a_character(tt, path):
    raw = path.read_bytes()
    before, old = _map(tt, raw)
    assert tt.font_borders(raw) == []  # stock: drawn with the light glyphs
    data, ok = tt.patch_font(raw)
    after, new = _map(tt, data)
    joints = path.name.removesuffix(".psf.gz") in WITH_JOINTS
    assert ok and tt.font_borders(data) == ["heavy", "dashed", "rounded", "double"] + ["joints"] * joints
    assert set(before) - set(after) <= set(tt.DONORS)  # nothing else is gone ...
    changed = set(tt.BLOCKS + tt.EXTRA) | {0x25BE, 0x25B8} | {cp for s in tt.BORDERS.values() for cp in s}
    for cp in set(before) & set(after) - changed:  # ... or looks different
        assert new["glyphs"][after[cp]] == old["glyphs"][before[cp]], hex(cp)
    own = HEAVY + DASHED + ROUNDED + DOUBLE + JOINTS * joints
    for ch in own:
        assert new["table"][after[ord(ch)]] == [ord(ch)], ch
    assert tt.patch_font(data)[0] == data


@pytest.mark.parametrize("name", ["Uni2-Terminus16", "Uni2-Terminus12x6", "Uni2-TerminusBold32x16"])
def test_border_shapes_join_the_neighbouring_cells(tt, name):
    f = fontpreview.read_psf((CONSOLE_DIR / f"{name}.psf.gz").read_bytes())
    data, _ = tt.patch_font((CONSOLE_DIR / f"{name}.psf.gz").read_bytes())
    g = fontpreview.read_psf(data)

    def px(font, ch):
        b = font.bitmap(ord(ch))
        return {(x, y) for y in range(font.h) for x in range(font.w) if font.pixel(b, x, y)}

    def right(s):
        return {y for x, y in s if x == g.w - 1}

    def bottom(s):
        return {x for x, y in s if y == g.h - 1}

    assert px(g, "─") < px(g, "━") and px(g, "│") < px(g, "┃")
    assert px(g, "╌") < px(g, "─") and px(g, "╎") < px(g, "│")
    assert right(px(g, "┏")) == {y for x, y in px(g, "━") if x == 0}
    assert right(px(g, "━")) == {y for x, y in px(g, "┓") if x == 0}
    assert bottom(px(g, "┏")) == {x for x, y in px(g, "┃") if y == 0}
    assert bottom(px(g, "┃")) == {x for x, y in px(g, "┗") if y == 0}
    for ch in HEAVY + DASHED + ROUNDED + DOUBLE:  # the preview draws what the client loads
        lit = fontpreview.glyph_pixels(f, ch)
        assert {(x, y) for y in range(f.h) for x in range(f.w) if lit(x, y)} == px(g, ch), ch


@pytest.mark.parametrize("path", sorted(CONSOLE_DIR.glob("*.psf.gz")), ids=lambda p: p.name)
def test_rounded_and_double_shapes_join_the_neighbouring_cells(tt, path):
    g = fontpreview.read_psf(tt.patch_font(path.read_bytes())[0])

    def px(ch):
        b = g.bitmap(ord(ch))
        return {(x, y) for y in range(g.h) for x in range(g.w) if g.pixel(b, x, y)}

    def edge(ch, side):
        at = {"l": (0, 0), "r": (0, g.w - 1), "u": (1, 0), "d": (1, g.h - 1)}[side]
        return {p[1 - at[0]] for p in px(ch) if p[at[0]] == at[1]}

    # two lines, clear of the single one
    assert len(edge("═", "l")) == 2 * len(edge("─", "l")) and len(edge("║", "u")) == 2 * len(edge("│", "u"))
    assert not edge("═", "l") & edge("─", "l") and not edge("║", "u") & edge("│", "u")
    # a rounded corner meets the single lines and leaves the sharp corner out
    for ch, sides in (("╭", "rd"), ("╮", "ld"), ("╰", "ru"), ("╯", "lu")):
        assert len(px(ch)) and px(ch) != px({"╭": "┌", "╮": "┐", "╰": "└", "╯": "┘"}[ch])
        for s in "lrud":
            assert edge(ch, s) == (edge("─" if s in "lr" else "│", s) if s in sides else set()), (ch, s)
    # every double character meets ═ and ║ on its arms, and nothing leaves the cell elsewhere
    chars = [("╔", "rd"), ("╗", "ld"), ("╚", "ru"), ("╝", "lu")]
    if path.name.removesuffix(".psf.gz") in WITH_JOINTS:
        chars += [("╠", "udr"), ("╣", "udl"), ("╦", "lrd"), ("╩", "lru"), ("╬", "lrud")]
    for ch, sides in chars:
        for s in "lrud":
            assert edge(ch, s) == (edge("═" if s in "lr" else "║", s) if s in sides else set()), (ch, s)


def test_borders_left_out_whole_when_there_is_no_room(tt):
    f = tt._psf_read(psf1())
    for i, g in enumerate(f["glyphs"]):  # every slot its own bitmap: only the legacy symbols can go
        g[0:2] = i.to_bytes(2, "big")
        f["table"][i] = f["table"][i] or [0xE000 + i]
    f["table"][300] = [ord("│")]
    f["glyphs"][199] = bytearray(7) + b"\xff" + bytearray(8)  # real lines for the dashes to cut
    f["glyphs"][300] = bytearray(b"\x10" * 16)
    data, ok = tt.patch_font(tt._psf_write(f))
    assert ok and tt.font_borders(data) == ["dashed"]  # 15 legacy slots - 13 for blocks and triangles = 2
    assert ord("┏") not in _map(tt, data)[0]


def test_spare_slots_keep_the_erase_slot_and_the_characters_of_donors(tt):
    """Slot 32 is what the kernel erases with; a donor that looks like another character must not take it along."""
    f = tt._psf_read(psf1())
    for i, g in enumerate(f["glyphs"]):
        g[0:2] = i.to_bytes(2, "big")
        f["table"][i] = f["table"][i] or [0xE000 + i]
    f["glyphs"][0] = f["glyphs"][32] = bytearray(16)
    assert 32 not in [i for i, _ in tt._spare_slots(f, [])]
    f["glyphs"][400] = bytearray(f["glyphs"][5])
    assert (400, 5) in tt._spare_slots(f, [])
    assert tt._spare_slots(f, [5]) == []
