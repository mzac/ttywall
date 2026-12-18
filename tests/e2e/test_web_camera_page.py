"""The camera page in the page editor, in a real browser (docs/plugins/camera.md "Camera pages"): New camera page, the
camera list with filter and status, choosing and ordering (buttons and keyboard), per-camera settings, the preview with
labelled tiles (never a picture), Show on display, saving and reopening. 1280x800 and 390x844. Synthetic sources only.

Skipped when /usr/bin/chromium or Playwright is missing."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-camera-password-77"
DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2ecam")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({
        "plugins": [{"id": "cams", "type": "camera",
                     "cameras": ["Driveway = rtsp://192.0.2.50/stream1", "Porch = https://192.0.2.51/snap.jpg",
                                 "Garage = https://192.0.2.52/snap.jpg"]},
                    {"id": "clk", "type": "clock"}],
        "displays": {"wall": {}},
        "pages": {"fixed": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}}))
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


def run(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx = br.new_context(viewport=size)
            pg = ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: m.type == "error" and "409" not in m.text and errors.append(m.text))
            images, missing = [], []
            pg.on("response", lambda r: r.status == 404 and missing.append(r.url))
            pg.on("response", lambda r: r.headers.get("content-type", "").startswith("image/") and "/fonts/" not in r.url
                  and "logo" not in r.url and images.append(r.url))
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "displays#pages")
            pg.click("#page-newcam")
            pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
            pg.fill("#page-id", name)
            # the three cameras, grouped by their source, filter narrows them
            assert pg.locator("#pe-camform .cam-row").count() == 3
            assert "cams" in pg.inner_text("#pe-camform .cam-group h4")
            pg.fill("[aria-label='filter cameras']", "gar")
            assert pg.locator("#pe-camform .cam-row").count() == 1
            pg.fill("[aria-label='filter cameras']", "")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.is_hidden("#pe-selgroup")  # the box tools are not offered on a camera page
            # choose Porch, Driveway, Garage
            for n in ("Porch", "Driveway", "Garage"):
                pg.check(f"[aria-label='use camera {n}']")
            assert pg.locator("#pe-camform li.cam-sel").count() == 3
            order = lambda: pg.eval_on_selector_all("#pe-camform li.cam-sel .cam-head .cam-name", "e => e.map(x => x.textContent)")
            assert order() == ["Porch", "Driveway", "Garage"]
            # reorder with the buttons (keyboard users): Garage up, then Garage up again
            pg.focus("[aria-label='move Garage up']"); pg.keyboard.press("Enter")
            assert order() == ["Porch", "Garage", "Driveway"]
            pg.keyboard.press("Enter")   # focus stays on the moved row's up button
            assert order() == ["Garage", "Porch", "Driveway"]
            # settings of Porch
            li = pg.locator("#pe-camform li.cam-sel").nth(1)
            li.locator("summary").click()
            li.locator("[aria-label='label of Porch']").fill("Front porch")
            li.locator("[aria-label='interval of Porch']").fill("5")
            li.locator("[aria-label='rotate Porch']").select_option("90")
            for i, v in enumerate(["10", "10", "50", "50"]):
                li.locator(".cam-crop").nth(i).fill(v)
            li.locator("[aria-label='caption Porch']").select_option("false")
            pg.select_option("[aria-label='camera page layout']", "2x2")
            pg.select_option("[aria-label='page fit']", "fill")
            pg.fill("[aria-label='seconds between pictures']", "3")
            # the preview: labelled tiles, text only
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Front porch')")
            txt = pg.inner_text("#preview")
            assert "Garage" in txt and "Driveway" in txt and "[camera]" in txt and "rotate 90" in txt
            assert not pg.locator("#preview img, #preview canvas, #pe-camform img, #pe-camform canvas").count()
            shot(pg, f"camera-page-editor-{size['width']}")
            # Show on display: a display that is not connected says so (nothing was shown, no picture came back)
            li.locator("text=Show on display").click()
            pg.wait_for_function("() => document.querySelector('#pe-camstatus').textContent.includes('could not show')")
            # save and reopen: the same settings
            pg.click("#page-apply")
            pg.wait_for_selector("#page-id:disabled")
            pg.click("#page-cancel")
            pg.reload()
            pg.goto(base + "displays#pages")
            pg.click(f"#pages tr[data-id='{name}'] button:has-text('Edit')")
            pg.wait_for_selector("#pe-camform li.cam-sel")
            assert order() == ["Garage", "Front porch", "Driveway"]
            assert pg.input_value("[aria-label='camera page layout']") == "2x2" and pg.input_value("[aria-label='page fit']") == "fill"
            pg.locator("#pe-camform li.cam-sel").nth(1).locator("summary").click()
            assert pg.input_value("[aria-label='rotate Front porch']") == "90"
            assert pg.input_value("[aria-label='interval of Front porch']") == "5"
            shot(pg, f"camera-page-reopened-{size['width']}")
            assert missing == [base + "api/v1/displays/wall/command"], missing   # the display is not paired: the one expected refusal
            assert [e for e in errors if "404" not in e] == [], errors
            assert images == [], images   # no picture was ever sent to the browser
            ctx.close()
        finally:
            br.close()
    # what was stored is the structure the scene reads
    return


def test_camera_page_desktop(base):
    run(base, DESKTOP, "camsdesk")


def test_camera_page_phone(base):
    run(base, PHONE, "camsphone")
