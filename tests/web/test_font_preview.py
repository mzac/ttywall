"""Issue #146: console font previews (cell-exact sample drawn with the bundled font)."""

from __future__ import annotations

import io

import pytest

pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

from tests.web.test_m11 import call, wenv  # noqa: E402,F401
from ttywall.render import fontpreview as FP  # noqa: E402
from ttywall.render import themes as T  # noqa: E402


def _img(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


@pytest.mark.parametrize("name, cell", [("Uni2-Terminus16", (8, 16)), ("Uni2-Terminus32x16", (16, 32)),
                                        ("Uni2-Terminus24x12", (12, 24))])
def test_preview_has_the_size_of_the_grid_and_a_solid_block_cell(name, cell):
    im = _img(FP.render_png(name))
    assert im.size == (FP.SAMPLE_COLS * cell[0], FP.SAMPLE_ROWS * cell[1])
    # row 6, column 29 is the full block of the sample: every pixel of the cell is the cyan of the palette
    col, row = 29, 6
    want = tuple(int(T.DEFAULT.palette[14][i:i + 2], 16) for i in (0, 2, 4))
    px = {im.getpixel((col * cell[0] + x, row * cell[1] + y)) for x in range(cell[0]) for y in range(cell[1])}
    assert px == {want}
    # the cell next to it is the half-tone of the same colour: no anti-aliasing, only palette colours
    colours = {c for _, c in im.getcolors(10000)}
    assert colours <= {tuple(int(p[i:i + 2], 16) for i in (0, 2, 4)) for p in T.DEFAULT.palette}


def test_theme_changes_the_picture_and_grids():
    a, b = FP.render_png("Uni2-Terminus16"), FP.render_png("Uni2-Terminus16", T.BUILTIN["amber"])
    assert a != b
    assert FP.grids((8, 16)) == {"1920x1080": [240, 67], "1280x720": [160, 45]}


async def test_endpoint_png_cached_and_unknown_404(wenv):
    e = wenv
    r = await e.client.get("/api/v1/fonts/Uni2-Terminus16/preview.png?theme=amber", headers=e.hdr())
    assert r.status == 200 and r.headers["Content-Type"] == "image/png" and "max-age" in r.headers["Cache-Control"]
    assert (await r.read()).startswith(b"\x89PNG")
    assert r.headers["X-Cell"] == "8x16"
    for bad in ("nosuchfont", "..%2Fetc", "Uni2-Terminus5"):
        r = await e.client.get(f"/api/v1/fonts/{bad}/preview.png", headers=e.hdr())
        assert r.status == 404, bad


# ---- PSF parsing and the bundled Terminus set -------------------------------------------------------------------

def _glyph_rows(w, h, fn):
    bpr = (w + 7) // 8
    out = bytearray()
    for y in range(h):
        bits = 0
        for x in range(w):
            if fn(x, y):
                bits |= 1 << (bpr * 8 - 1 - x)
        out += bits.to_bytes(bpr, "big")
    return bytes(out)


def test_psf1_parse_with_unicode_table():
    import struct
    h = 4
    glyphs = [bytes([i] * h) for i in range(256)]
    table = b""
    for i in range(256):
        cps = [0x41, 0x391] if i == 1 else ([0x2588, 0xFFFE, 0x41, 0x300] if i == 2 else [])
        table += b"".join(struct.pack("<H", c) for c in cps) + b"\xff\xff"
    f = FP.read_psf(b"\x36\x04\x02" + bytes([h]) + b"".join(glyphs) + table)
    assert (f.w, f.h, f.bpr, len(f.glyphs)) == (8, 4, 1, 256)
    assert f.cmap[0x41] == 1 and f.cmap[0x391] == 1 and f.cmap[0x2588] == 2  # the sequence after 0xFFFE is not a map
    assert f.bitmap(0x2588) == bytes([2] * h) and f.bitmap(0x42) is None
    nouni = FP.read_psf(b"\x36\x04\x00" + bytes([h]) + b"".join(glyphs))
    assert nouni.bitmap(0x41) == bytes([0x41] * h)


def test_psf2_parse_gzip_and_pixels():
    import gzip
    import struct
    w, h, n = 10, 3, 2
    g0 = _glyph_rows(w, h, lambda x, y: x == y)
    g1 = _glyph_rows(w, h, lambda x, y: x == 9)
    data = b"\x72\xb5\x4a\x86" + struct.pack("<IIIIIII", 0, 32, 1, n, len(g0), h, w) + g0 + g1
    data += "a".encode() + b"\xff" + "b\u2502".encode() + b"\xfe" + "xy".encode() + b"\xff"
    f = FP.read_psf(gzip.compress(data))
    assert (f.w, f.h, f.bpr) == (10, 3, 2) and f.cmap == {ord("a"): 0, ord("b"): 1, 0x2502: 1}
    assert [f.pixel(f.bitmap(ord("a")), x, 1) for x in range(w)] == [x == 1 for x in range(w)]
    assert f.pixel(f.bitmap(0x2502), 9, 2) and not f.pixel(f.bitmap(0x2502), 8, 2)
    for bad in (b"", b"nope", data[:20], data[:40]):
        with pytest.raises(ValueError):
            FP.read_psf(bad)


def test_bundled_terminus_set_and_licence():
    names = sorted(p.name for p in FP.CONSOLE_DIR.glob("*.psf.gz"))
    assert "Uni2-Terminus16.psf.gz" in names and "Uni2-TerminusBold32x16.psf.gz" in names
    assert all(n.startswith("Uni2-Terminus") for n in names)  # only fonts whose licence (OFL-1.1) is shipped
    lic = (FP.CONSOLE_DIR / "LICENSE-Terminus.txt").read_text()
    assert "SIL OPEN FONT LICENSE Version 1.1" in lic and "Terminus Font" in lic
    for n in names:  # every bundled font parses and has the cell its name says
        f = FP.load_psf(n.removesuffix(".psf.gz"))
        from ttywall.core.dashboards import font_cell
        assert (f.w, f.h) == font_cell(n.removesuffix(".psf.gz")), n
    assert FP.bundled("../console/Uni2-Terminus16") is None and FP.bundled("Uni2-VGA16") is None


def _cell(im, col, row, cw, ch):
    return [[im.getpixel((col * cw + x, row * ch + y)) for x in range(cw)] for y in range(ch)]


def test_bundled_font_preview_is_pixel_exact():
    f = FP.load_psf("Uni2-Terminus16")
    im = _img(FP.render_png("Uni2-Terminus16"))
    pal = [tuple(int(p[i:i + 2], 16) for i in (0, 2, 4)) for p in T.DEFAULT.palette]
    bg = pal[0]
    # row 0, column 1 is the "T" of TTYWALL in grey (palette 7): exactly the font's bitmap
    g = f.bitmap(ord("T"))
    want = [[pal[7] if f.pixel(g, x, y) else bg for x in range(8)] for y in range(16)]
    assert _cell(im, 1, 0, 8, 16) == want
    # row 6, column 30 is ▀, which Terminus lacks: drawn as the client patches it in (top half lit)
    assert 0x2580 not in f.cmap
    assert _cell(im, 30, 6, 8, 16) == [[pal[14] if y < 8 else bg for _ in range(8)] for y in range(16)]


async def test_endpoint_says_exact_or_approximation(wenv):
    e = wenv
    r = await e.client.get("/api/v1/fonts/Uni2-Terminus24x12/preview.png", headers=e.hdr())
    assert r.status == 200 and r.headers["X-Preview"].startswith("exact") and r.headers["X-Cell"] == "12x24"
    assert _img(await r.read()).size == (FP.SAMPLE_COLS * 12, FP.SAMPLE_ROWS * 24)
    r = await e.client.get("/api/v1/fonts/Uni2-VGA16/preview.png", headers=e.hdr())
    assert r.status == 200 and r.headers["X-Preview"].startswith("approximation")
    from ttywall.web.api_layout import font_options
    opts = font_options({"fonts": ["Uni2-Terminus16", "Uni2-VGA16"], "caps": ["font"]}, {}, 240, 67)["options"]
    assert [o["preview_exact"] for o in opts] == [True, False]
