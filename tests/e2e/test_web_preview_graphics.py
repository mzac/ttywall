"""#243: the page editor's Graphics preview in a real browser: the picture shows, the box outlines line up with what is
drawn in it (text page and custom camera page) at 1280x800 and 390x844, dragging works on the picture, switching
back to Text restores the cells. Camera addresses are documentation addresses: nothing is fetched.

Skipped when /usr/bin/chromium or Playwright is missing."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.helpers import settle
from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port, shot

pytest.importorskip("PIL")
pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-preview-password-24"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2epreview")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [
        {"id": "clk", "type": "clock"},
        {"id": "cams", "type": "camera", "cameras": ["Door = https://192.0.2.51/snap.jpg"]}]}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--config", str(cfg), "--data-dir", str(tmp / "data")], cwd=ROOT, env=env, stdout=log,
                            stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(url + "livez", timeout=1).read()
            break
        except OSError:
            time.sleep(0.05)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield url
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def sign_in(br, base, size):
    ctx = br.new_context(viewport=size, has_touch=size["width"] < 500, is_mobile=size["width"] < 500)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and pg.errors.append(m.text))
    pg.goto(base + "login")
    pg.fill("#username", "admin"); pg.fill("#password", PW)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    pg.goto(base + "pages")
    return ctx, pg


def graphics_shown(pg, info):
    pg.wait_for_function("(t) => { const i = document.querySelector('#preview-img'); return !!i && i.complete && "
                         "i.naturalWidth > 0 && document.querySelector('#prev-info').textContent.includes(t) && "
                         "!document.querySelector('#pe-stage').classList.contains('pv-stale'); }", arg=info)
    settle(pg)


def rects(pg, selector):
    """(picture rect, [overlay box rects]) in page pixels."""
    return pg.evaluate("""(sel) => {
      const r = (e) => { const b = e.getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; };
      return [r(document.querySelector('#preview-img')), [...document.querySelectorAll(sel)].map(r)];
    }""", selector)


def in_picture(img, box, w=1920, h=1080):
    """The box's rect in the picture's own pixels."""
    k = img[2] / w
    return [(box[0] - img[0]) / k, (box[1] - img[1]) / k, box[2] / k, box[3] / k]


def near(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


@pytest.mark.parametrize("size", [{"width": 1280, "height": 800}, {"width": 390, "height": 844}], ids=["desktop", "phone"])
def test_text_page_with_pixel_boxes(base, size):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = sign_in(br, base, size)
            pg.click("#page-new")
            pg.click("#page-newboxes")
            pg.wait_for_selector("#preview span")
            pg.fill("#page-id", f"pic{size['width']}")
            pg.select_option("#pe-pick", "0")
            for _ in range(6):                                        # the problems box fills the page: make room
                pg.click("#pe-narrower")
            pg.select_option("#pe-newwidget", "clk.clock")
            pg.click("#box-add")                                      # the pixel clock next to it
            pg.wait_for_function("() => document.querySelectorAll('#pe-overlay .pe-b').length === 2")
            assert pg.input_value("#prev-mode") == "text" and pg.is_hidden("#preview-img")
            pg.select_option("#prev-mode", "graphics")
            graphics_shown(pg, "1920x1080 pixels")
            assert pg.is_hidden("#preview") and pg.is_hidden("#prev-size") and pg.is_visible("#prev-screen")
            boxes = pg.evaluate("() => [...document.querySelectorAll('#page-boxes tbody tr.box')].map(r => "
                                "[...r.querySelectorAll('input[type=number]')].map(i => +i.value))")
            img, over = rects(pg, "#pe-overlay .pe-b")
            assert len(over) == 2
            for at, o in zip(boxes, over):
                # 240x67 cells of 8x16: the page is rows 1..65, a 12x12 grid cut by the renderer's own arithmetic
                x0, x1 = at[0] * 240 // 12, (at[0] + at[2]) * 240 // 12
                y0, y1 = 1 + at[1] * 65 // 12, 1 + (at[1] + at[3]) * 65 // 12
                assert near(in_picture(img, o), [x0 * 8, y0 * 16, (x1 - x0) * 8, (y1 - y0) * 16], 6), (at, o, img)
            assert img[2] <= size["width"]
            pg.locator("#pe-fit").scroll_into_view_if_needed()
            shot(pg, f"preview-graphics-boxes-{size['width']}")
            if size["width"] > 500:                                   # drag on the picture: one box down, still lined up
                before = boxes[1]
                b = pg.locator("#pe-overlay .pe-b").nth(1).bounding_box()
                x, y = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
                stage = pg.locator("#pe-stage").bounding_box()
                pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x, y + stage["height"] / 2, steps=8); pg.mouse.up()
                graphics_shown(pg, "1920x1080 pixels")
                at = pg.evaluate("() => [...document.querySelectorAll('#page-boxes tbody tr.box')[1]"
                                 ".querySelectorAll('input[type=number]')].map(i => +i.value)")
                assert at[1] > before[1] + 3 and at[0] == before[0], (before, at)
                img, over = rects(pg, "#pe-overlay .pe-b")
                y0 = 1 + at[1] * 65 // 12
                assert abs(in_picture(img, over[1])[1] - y0 * 16) <= 6
            pg.select_option("#prev-screen", "800x480")
            graphics_shown(pg, "800x480 pixels")
            img, over = rects(pg, "#pe-overlay .pe-b")
            assert abs(img[2] / img[3] - 800 / 480) < 0.02
            pg.select_option("#prev-mode", "text")
            pg.wait_for_selector("#preview:not([hidden]) span")
            assert pg.is_hidden("#preview-img") and pg.is_visible("#prev-size")
            assert not pg.errors, pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", [{"width": 1280, "height": 800}, {"width": 390, "height": 844}], ids=["desktop", "phone"])
def test_custom_camera_page(base, size):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = sign_in(br, base, size)
            pg.click("#page-new")
            pg.click("#page-newcam")
            pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
            pg.fill("#page-id", f"cam{size['width']}")
            pg.check("[aria-label='use camera Door']")
            pg.select_option("[aria-label='camera page layout']", "custom")
            pg.select_option("#prev-mode", "graphics")
            graphics_shown(pg, "camera placeholders")
            img, over = rects(pg, "#pe-stage .cam-ov .pe-b")
            assert len(over) == 1
            # the camera scene's picture area: 4 px in from the sides, 28 px header above, 4 px below
            area = [4, 28, 1912, 1048]
            x, y, w, h = in_picture(img, over[0])
            assert x >= area[0] - 3 and y >= area[1] - 3 and x + w <= area[0] + area[2] + 3 and y + h <= area[1] + area[3] + 3
            ov = pg.evaluate("() => { const b = document.querySelector('#pe-stage .cam-ov').getBoundingClientRect(); "
                             "return [b.left, b.top, b.width, b.height]; }")
            assert near(in_picture(img, ov), area, 4), in_picture(img, ov)
            pg.locator("#pe-fit").scroll_into_view_if_needed()
            shot(pg, f"preview-graphics-cameras-{size['width']}")
            assert not pg.errors, pg.errors
            ctx.close()
        finally:
            br.close()
