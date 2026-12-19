"""The core ``qr`` widget (#132): payloads, drawing on every glyph profile, decoding the drawn grid, secrets."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.qrdecode import decode
from tests.render.test_layout import T0, check_golden, info
from ttywall.core.pageoptions import check_pages
from ttywall.core.state import Store
from ttywall.render import qrencode as Q
from ttywall.render import qrwidget as QW
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM, XTERM_ASCII

PW = "p@ss;w0rd:\"x\\y"  # every character the Wi-Fi format must escape
WIFI = {"type": "wifi", "ssid": "guest;net", "security": "WPA"}


@pytest.fixture
def wifi(tmp_path):
    f = tmp_path / "pw"
    f.write_text(PW + "\n")
    return {**WIFI, "password_file": str(f)}


def draw(options, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    QW.draw_qr(Canvas(g, glyphs=profile.glyphs), options)
    return g


def pixels(g, half):
    """The colour of every module-sized pixel the grid shows: rows of colours (None: not a QR cell)."""
    out = []
    for y in range(g.rows):
        top, bot = [], []
        for x in range(g.cols):
            ch, fg, bg = chr(g.cp[y * g.cols + x]), g.fg[y * g.cols + x], g.bg[y * g.cols + x]
            if ch not in " ▀█#":  # the caption
                top.append(None)
                bot.append(None)
            elif half:
                top.append(fg if ch == "▀" else bg)
                bot.append(bg)
            else:
                top.append(fg if ch != " " else bg)
        out.append(top)
        if half:
            out.append(bot)
    if not half:  # two cells per module: keep every second column, starting at the first QR cell
        first = min(x for r in out for x, c in enumerate(r) if c == W.C_GREY)
        out = [r[first % 2::2] for r in out]
    return out


def read_modules(g, half, invert=False):
    """Find the symbol in the drawn grid and return its modules (True = dark), the way a scanner would."""
    px = pixels(g, half)
    paper = W.C_BLACK if invert else W.C_GREY
    ink = W.C_GREY if invert else W.C_BLACK
    pts = [(x, y) for y, r in enumerate(px) for x, c in enumerate(r) if c == (ink if invert else paper)]
    if not invert:  # quiet zone is paper: its bounding box is the symbol plus the quiet zone
        x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
        y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
        side = x1 - x0 + 1
        dark = [(x, y) for y, r in enumerate(px) for x, c in enumerate(r) if c == ink and x0 <= x <= x1 and y0 <= y <= y1]
        qx, qy = min(p[0] for p in dark), min(p[1] for p in dark)
        n = max(p[0] for p in dark) - qx + 1
        return [[px[qy + y][qx + x] == ink for x in range(n)] for y in range(n)], side
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    n = x1 - x0 + 1
    return [[px[y0 + y][x0 + x] == W.C_GREY for x in range(n)] for y in range(n)], n


@pytest.mark.parametrize("profile,half", [(LINUX_BLOCKS, True), (XTERM, True), (LINUX, False), (XTERM_ASCII, False)])
@pytest.mark.parametrize("invert", [False, True])
def test_drawn_grid_decodes(wifi, profile, half, invert):
    g = draw({**wifi, "invert": invert}, 80, 40, profile)
    mods, _ = read_modules(g, half, invert)
    want = f"WIFI:T:WPA;S:guest\\;net;P:{'p@ss\\;w0rd\\:\\\"x\\\\y'};;"
    assert decode(mods) == want.encode()


def test_wifi_payload_escapes_and_flags(wifi):
    text, caption, pw = QW.payload({**wifi, "hidden": True})
    assert text == 'WIFI:T:WPA;S:guest\\;net;P:p@ss\\;w0rd\\:\\"x\\\\y;H:true;;' and caption == "guest;net" and pw == PW
    text, _, pw = QW.payload({"type": "wifi", "ssid": "open", "security": "nopass"})
    assert text == "WIFI:T:nopass;S:open;;" and pw is None


def test_password_from_env(monkeypatch):
    monkeypatch.setenv("QR_TEST_PW", "secret-1")
    text, _, _ = QW.payload({"ssid": "n", "password_env": "QR_TEST_PW"})
    assert text == "WIFI:T:WPA;S:n;P:secret-1;;"


def test_url_text_vcard_payloads():
    assert QW.payload({"type": "url", "url": " https://example.com/view "})[0] == "https://example.com/view"
    assert QW.payload({"type": "text", "text": "hello\nworld"})[0] == "hello\nworld"
    v = QW.payload({"type": "vcard", "name": "A; B", "phone": "+1 555 0100", "email": "a@example.com"})[0]
    assert v.startswith("BEGIN:VCARD\nVERSION:3.0\nFN:A\\; B") and "TEL:+1 555 0100" in v and v.endswith("END:VCARD")


def test_caption_shows_ssid_never_the_password(wifi):
    g = draw(wifi, 60, 30)
    text = "\n".join(g.text_lines())
    assert "guest;net" in text and PW not in text and "p@ss" not in text
    # a caption that carries the password is replaced by the SSID
    g = draw({**wifi, "caption": f"join with {PW}"}, 60, 30)
    assert "p@ss" not in "\n".join(g.text_lines())
    g = draw({**wifi, "caption": "Guest Wi-Fi"}, 60, 30)
    assert "Guest Wi-Fi" in "\n".join(g.text_lines())


def test_notices_never_carry_secrets(tmp_path):
    assert "set ssid" in "\n".join(draw({"type": "wifi"}, 40, 3).text_lines())
    assert "password" in "\n".join(draw({"ssid": "n"}, 50, 3).text_lines())
    missing = {"ssid": "n", "password_file": str(tmp_path / "nope")}
    out = "\n".join(draw(missing, 50, 3).text_lines())
    assert "not readable" in out and str(tmp_path) not in out


def test_quiet_zone_is_four_modules_when_it_fits():
    g = draw({"type": "url", "url": "https://example.com/"}, 60, 30)
    px = pixels(g, True)
    greys = [(x, y) for y, r in enumerate(px) for x, c in enumerate(r) if c == W.C_GREY]
    x0, y0 = min(p[0] for p in greys), min(p[1] for p in greys)
    x1, y1 = max(p[0] for p in greys), max(p[1] for p in greys)
    inks = [(x, y) for y, r in enumerate(px) for x, c in enumerate(r)
            if c == W.C_BLACK and x0 <= x <= x1 and y0 <= y <= y1]
    assert min(p[0] for p in inks) - x0 == 4 and min(p[1] for p in inks) - y0 == 4


def test_half_block_uses_two_modules_per_row_and_fallback_two_cells():
    opts = {"type": "url", "url": "https://example.com/"}  # version 2: 25 modules + 8
    gh, gf = draw(opts, 80, 40, LINUX_BLOCKS), draw(opts, 80, 40, LINUX)
    rows = lambda g: sum(1 for t in g.text_lines() if t.strip() or True and False)  # noqa: E731
    used_h = {y for y in range(40) for x in range(80) if g_bg(gh, x, y) == W.C_GREY or g_cp(gh, x, y) == "▀"}
    used_f = {y for y in range(40) for x in range(80) if g_cp(gf, x, y) == "█"}
    assert len(used_h) == 17 and len(used_f) == 33
    assert "▀" in "".join(gh.text_lines()) and "▀" not in "".join(gf.text_lines())


def g_bg(g, x, y):
    return g.bg[y * g.cols + x]


def g_cp(g, x, y):
    return chr(g.cp[y * g.cols + x])


def test_small_box_says_what_it_needs():
    out = "\n".join(draw({"type": "url", "url": "https://example.com/"}, 38, 6).text_lines())
    assert "qr: needs 29x15" in out
    assert "needs 58x29" in "\n".join(draw({"type": "url", "url": "https://example.com/"}, 38, 6, LINUX).text_lines())


def test_quiet_zone_shrinks_to_two_before_giving_up():
    g = draw({"type": "url", "url": "https://example.com/"}, 25 + 4, 15)  # 29 wide only fits 2+2 modules
    mods, _ = read_modules(g, True)
    assert decode(mods) == b"https://example.com/"


def test_caption_dropped_when_the_code_just_fits():
    g = draw({"type": "url", "url": "https://example.com/"}, 29, 15)
    assert "example" not in "\n".join(g.text_lines())
    mods, _ = read_modules(g, True)
    assert decode(mods) == b"https://example.com/"


def test_options_are_checked():
    page = lambda **o: {"p": {"grid": {"cols": 2, "rows": 2}, "boxes": [{"widget": "qr", "at": [0, 0, 2, 2], "options": o}]}}  # noqa: E731
    assert check_pages(page(ssid="n", password_file="/run/secrets/wifi", ecc="Q"), {}) == []
    assert "ecc" in check_pages(page(ecc="X"), {})[0]
    assert "unknown option" in check_pages(page(password="plain"), {})[0]  # no literal password option
    assert "type" in check_pages(page(type="barcode"), {})[0]


def test_too_much_data_is_a_notice():
    out = "\n".join(draw({"type": "text", "text": "x" * 3000}, 60, 30).text_lines())
    assert "too much data" in out


def test_web_refs_only_stay_as_they_were():
    box = lambda **o: {"p": {"boxes": [{"widget": "qr", "options": o}]}}  # noqa: E731
    assert QW.web_ref_errors(box(ssid="n")) == []
    assert QW.web_ref_errors(box(password_file="/etc/x"))
    assert QW.web_ref_errors(box(password_env="HOME"), box(password_env="OTHER"))
    assert QW.web_ref_errors(box(password_file="/run/s", ssid="a"), box(password_file="/run/s")) == []


# ---- goldens on a whole page (LOOK at them when regenerating) -----------------------------------------------

def _page(tmp_path):
    f = tmp_path / "pw"
    f.write_text("correct horse battery\n")
    return {"qrs": {"title": "Guest", "grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "qr", "at": [0, 0, 6, 12], "title": "GUEST WI-FI", "options": {
            "ssid": "example-guest", "password_file": str(f), "ecc": "Q"}},
        {"widget": "qr", "at": [6, 0, 6, 12], "title": "STATUS", "options": {
            "type": "url", "url": "https://ttywall.example.net/view", "invert": True}}]}}


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_golden(cols, rows, tmp_path):
    s = Store(clock=FakeClock(T0))
    s.pages = _page(tmp_path)
    g = render_page(s, "qrs", cols, rows, LINUX_BLOCKS, 0, info(page_name="qrs", page_count=1, now=s.clock()))
    text = "\n".join(g.text_lines())
    assert "correct horse" not in text
    check_golden(f"qr_{cols}x{rows}", g)


def test_stored_password_secret_is_used_and_missing_one_says_so():
    try:
        QW.set_secret_lookup({"qr_abcd1234": PW}.get)
        opts = {"type": "wifi", "ssid": "guest", "password_secret": "qr_abcd1234"}
        assert QW.payload(opts)[0].startswith("WIFI:T:WPA;S:guest;P:p@ss\\;w0rd")
        out = "\n".join(draw({**opts, "password_secret": "qr_other999"}, 50, 3).text_lines())
        assert "set the password" in out and "qr_other999" not in out

        def broken(_name):
            raise ValueError("cannot decrypt")

        QW.set_secret_lookup(broken)
        assert "entered again" in "\n".join(draw(opts, 50, 3).text_lines())
    finally:
        QW.set_secret_lookup(None)


@pytest.mark.parametrize("profile,half,size", [(LINUX_BLOCKS, True, (100, 60)), (LINUX, False, (140, 70))])
def test_scale_makes_modules_bigger_and_still_decodes(profile, half, size):
    url = {"type": "url", "url": "https://example.com/"}  # version 2, 25 modules
    for scale in (2,) if not half else (2, 3):
        mods, _ = read_modules(draw({**url, "scale": scale}, *size, profile), half)
        big = [row[::scale] for row in mods[::scale]]
        assert len(mods) == 25 * scale and decode(big) == b"https://example.com/"
    mods, _ = read_modules(draw({**url, "scale": "auto"}, *size, profile), half)
    assert len(mods) >= 50  # bigger than the plain code
    # a scale that does not fit falls back to a smaller one; a box that fits nothing still says what it needs
    mods, _ = read_modules(draw({**url, "scale": 8}, 70, 40, profile), half)
    k = len(mods) // 25  # the biggest scale that fits, not 8
    assert k in (1, 2) and decode([r[::k] for r in mods[::k]]) == b"https://example.com/"
    assert "needs" in "\n".join(draw({**url, "scale": 3}, 10, 5, profile).text_lines())


def test_big_codes_above_version_ten_draw_and_decode():
    text = "https://example.com/" + "a" * 330  # 350 bytes: version 14 at level M
    code = Q.encode(text, "M")
    assert code.version > 10
    g = draw({"type": "text", "text": text, "caption": ""}, 160, 60)
    mods, _ = read_modules(g, True)
    assert decode(mods) == text.encode()
    assert "needs" in "\n".join(draw({"type": "text", "text": text}, 60, 30).text_lines())
