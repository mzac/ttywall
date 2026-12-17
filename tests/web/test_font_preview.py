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
