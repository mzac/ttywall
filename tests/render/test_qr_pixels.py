"""The ``qr`` box as a pixel box on graphics displays (#367): the interior is blank and listed in ``grid.pixel_marks``,
the picture decodes (also above version 27, which does not fit 240x67 text cells), the token never carries the
payload, ``pixels: off`` and text displays keep the cells."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.qrdecode import decode  # noqa: E402
from tests.render.test_layout import T0, info  # noqa: E402
from ttywall.core.state import Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.render import qrencode as Q  # noqa: E402
from ttywall.render import qrwidget as QW  # noqa: E402
from ttywall.render.gfx import qrpic  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

URL = "https://example.com/wall"


def store(options, at=(0, 0, 12, 12)):
    s = Store(clock=FakeClock(T0))
    s.pages = {"qrs": {"grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "qr", "at": list(at), "title": "LINK", "options": options}]}}
    return s


def render(s, cols=160, rows=45, pixels=True):
    return render_page(s, "qrs", cols, rows, LINUX_BLOCKS, 0, info(page_name="qrs", page_count=1, now=s.clock()),
                       pixels=PixelEnv() if pixels else None)


def modules_of(img, size):
    """Read the symbol back from the picture: the light quiet zone's bounding box, then one sample per module."""
    w, h = img.size
    px = img.load()
    light = [(x, y) for y in range(h) for x in range(w) if px[x, y] == qrpic.LIGHT]
    x0, x1 = min(p[0] for p in light), max(p[0] for p in light)
    y0 = min(p[1] for p in light)
    side = x1 - x0 + 1
    for quiet in (4, 2):
        m = side / (size + 2 * quiet)
        if m == int(m):
            m = int(m)
            q = x0 + quiet * m
            qy = y0 + quiet * m
            return [[px[q + x * m + m // 2, qy + y * m + m // 2] == qrpic.DARK for x in range(size)] for y in range(size)]
    raise AssertionError("no whole-pixel module size")


def test_pixel_box_is_blank_and_the_picture_decodes():
    g = render(store({"type": "url", "url": URL}))
    assert len(g.pixel_marks) == 1
    m = g.pixel_marks[0]
    for y in range(m.y, m.y + m.h):
        for x in range(m.x, m.x + m.w):
            assert g.get(x, y)[0] == 32
    assert m.token[0] == "qr" and len(m.token[1]) == 64   # a digest of the modules, not the payload
    img = m.widget.render_pixels(m.view, m.env, m.w * 8, m.h * 16, 0.0)
    assert img.size == (m.w * 8, m.h * 16) and img.mode == "RGB"
    code = Q.encode(URL, "M")
    assert decode(modules_of(img, code.size)) == URL.encode()


def test_a_code_above_version_27_fits_in_pixels():
    text = "https://example.com/" + "a" * 1200
    code = Q.encode(text, "M")
    assert code.version > 27
    s = store({"type": "text", "text": text})
    assert "qr: needs" in "\n".join(render(s, 240, 67, pixels=False).text_lines())   # too big for text cells
    g = render(s, 240, 67)
    m = g.pixel_marks[0]
    img = m.widget.render_pixels(m.view, m.env, m.w * 8, m.h * 16, 0.0)
    assert decode(modules_of(img, code.size)) == text.encode()


def test_wifi_password_never_in_token_or_caption(tmp_path):
    f = tmp_path / "pw"
    f.write_text("correct horse battery\n")
    g = render(store({"ssid": "example-guest", "password_file": str(f)}))
    m = g.pixel_marks[0]
    assert "correct horse" not in repr(m.token) and m.widget.caption == "example-guest"


def test_text_when_off_or_a_notice_or_no_pixels():
    assert render(store({"type": "url", "url": URL, "pixels": "off"})).pixel_marks == []
    assert render(store({"type": "url", "url": URL, "pixels": False})).pixel_marks == []
    assert render(store({"type": "url", "url": URL}), pixels=False).pixel_marks == []
    g = render(store({"type": "url"}))
    assert g.pixel_marks == [] and "qr: set url" in "\n".join(g.text_lines())


def test_token_changes_with_the_code_and_invert():
    a = render(store({"type": "url", "url": URL})).pixel_marks[0].token
    b = render(store({"type": "url", "url": URL + "x"})).pixel_marks[0].token
    c = render(store({"type": "url", "url": URL, "invert": True})).pixel_marks[0].token
    assert a == render(store({"type": "url", "url": URL})).pixel_marks[0].token
    assert len({a, b, c}) == 3


@pytest.mark.parametrize("w,h", [(1, 1), (20, 20), (32, 32), (64, 40), (400, 30)])
def test_any_picture_size_draws(w, h):
    code = Q.encode(URL, "M")
    img = qrpic.draw(w, h, code.modules, "example.com", False)
    assert img.size == (w, h)


def test_40x8_page_does_not_break():
    g = render(store({"type": "url", "url": URL}), 40, 8)
    assert g.cols == 40
