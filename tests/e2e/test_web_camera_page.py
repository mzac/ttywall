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

from tests.e2e.helpers import settle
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
                  and "logo" not in r.url
                  and "/static/preview-" not in r.url and images.append(r.url))   # the "New page" chooser's example pictures
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "pages")
            pg.click("#page-new")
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
            pg.goto(base + "pages")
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


# ---- layout custom: drag and resize the camera boxes ---------------------------------------------------------------

def box_rect(pg, name):
    return pg.evaluate("""(n) => { const b = Array.from(document.querySelectorAll('#pe-stage .cam-ov .pe-b')).find(x => x.getAttribute('aria-label').startsWith('camera ' + n + ','));
        const r = b.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; }""", name)


def cell_centre(pg, c, r, w, h):
    s = pg.evaluate("""() => { const r = document.querySelector('#pe-stage').getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; }""")
    cols, rows = int(pg.input_value("[aria-label='camera grid columns']")), int(pg.input_value("[aria-label='camera grid rows']"))
    return s["x"] + s["w"] * (c + w / 2) / cols, s["y"] + s["h"] * (r + h / 2) / rows


CAM_BOXES = "#pe-stage .cam-ov .pe-b"


def drag(pg, x0, y0, x1, y1):
    pg.mouse.move(x0, y0)
    pg.mouse.down()
    steps = 12
    for i in range(1, steps + 1):
        pg.mouse.move(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
    pg.mouse.up()
    settle(pg, CAM_BOXES)  # the boxes slide to the drop and again on the server's answer: read them only at rest


def stored_at(pg, name):
    import yaml as _y
    doc = _y.safe_load(pg.evaluate("async () => await (await fetch('api/v1/config/export')).text()"))
    g = doc["pages"][name]["graphics"]
    return g, {(c["camera"] if isinstance(c, dict) else c): (c.get("at") if isinstance(c, dict) else None) for c in g["cameras"]}


def run_custom(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx = br.new_context(viewport=size)
            pg = ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: m.type == "error" and "409" not in m.text and errors.append(m.text))
            images = []
            pg.on("response", lambda r: r.headers.get("content-type", "").startswith("image/") and "/fonts/" not in r.url
                  and "logo" not in r.url
                  and "/static/preview-" not in r.url and images.append(r.url))   # the "New page" chooser's example pictures
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "pages")
            pg.click("#page-new")
            pg.click("#page-newcam")
            pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
            pg.fill("#page-id", name)
            for n in ("Driveway", "Porch", "Garage"):
                pg.check(f"[aria-label='use camera {n}']")
            assert pg.is_hidden("#pe-stage .cam-ov")
            pg.select_option("[aria-label='camera page layout']", "custom")
            pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
            assert pg.locator("#pe-stage .cam-ov .pe-b").count() == 3
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Driveway')")
            assert pg.evaluate(UNLABELLED) == []
            # the auto layout of three cameras (2 x 2 cells of 6 x 4) is where they start: nothing jumped
            assert pg.input_value("[aria-label='camera grid columns']") == "12" and pg.input_value("[aria-label='camera grid rows']") == "8"
            d0, p0, g0 = (box_rect(pg, n) for n in ("Driveway", "Porch", "Garage"))
            assert abs(d0["w"] - p0["w"]) < 2 and abs(p0["x"] - (d0["x"] + d0["w"])) < 2 and abs(g0["y"] - (d0["y"] + d0["h"])) < 2
            assert not pg.locator("#pe-stage .cam-ov img, #pe-stage .cam-ov canvas").count()
            # the labelled boxes carry the status dot (no picture)
            assert "Porch" in pg.inner_text("#pe-stage .cam-ov") and pg.locator("#pe-stage .cam-ov .cam-dot").count() == 3
            shot(pg, f"camera-custom-start-{size['width']}")
            # move Porch to the empty lower right (6, 4)
            pg.locator("#pe-stage .cam-ov").scroll_into_view_if_needed()
            c = box_rect(pg, "Porch")
            x1, y1 = cell_centre(pg, 6, 4, 6, 4)
            pg.mouse.click(c["x"] + c["w"] / 2, c["y"] + c["h"] / 2)     # select first (a touch screen needs it)
            c = box_rect(pg, "Porch")
            drag(pg, c["x"] + c["w"] / 2, c["y"] + c["h"] / 2, x1, y1)
            assert "column 7, row 5, 6 by 4" in pg.get_attribute("#pe-stage .cam-ov .pe-b.sel", "aria-label")
            # resize Driveway wider by two cells with its east handle
            dr = box_rect(pg, "Driveway")
            pg.mouse.click(dr["x"] + dr["w"] / 2, dr["y"] + dr["h"] / 2)
            h = pg.locator("#pe-stage .cam-ov .pe-b.sel .pe-h[data-z=e]").bounding_box()
            cw = pg.evaluate("() => document.querySelector('#pe-stage').getBoundingClientRect().width") / 12
            drag(pg, h["x"] + h["width"] / 2, h["y"] + h["height"] / 2, h["x"] + h["width"] / 2 + 2 * cw, h["y"] + h["height"] / 2)
            assert "6 by 4" not in pg.get_attribute("#pe-stage .cam-ov .pe-b.sel", "aria-label")
            assert "column 1, row 1, 8 by 4 cells" in pg.get_attribute("#pe-stage .cam-ov .pe-b.sel", "aria-label")
            # keyboard: Garage one cell right, then one cell narrower with Shift
            pg.focus("#pe-stage .cam-ov .pe-b[aria-label^='camera Garage,']")
            pg.keyboard.press("ArrowDown")                               # at the bottom already: refused, said
            assert "edge of the grid" in pg.inner_text("#pe-camstatus")
            pg.keyboard.press("Shift+ArrowLeft")
            assert "column 1, row 5, 5 by 4 cells" in pg.get_attribute("#pe-stage .cam-ov .pe-b.sel", "aria-label")
            shot(pg, f"camera-custom-edited-{size['width']}")
            # the preview of the server draws labelled placeholders at the places
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Driveway')")
            assert "[camera]" in pg.inner_text("#preview")
            # a grid of 12 x 6 does not fit the lower row at row 5..8: the boxes are brought in
            pg.fill("[aria-label='camera grid rows']", "6"); pg.keyboard.press("Tab")
            assert pg.input_value("[aria-label='camera grid rows']") == "6"
            assert all("row 5" not in (b or "") or "by 4" not in b for b in pg.eval_on_selector_all("#pe-stage .cam-ov .pe-b", "e => e.map(x => x.getAttribute('aria-label'))"))
            pg.fill("[aria-label='camera grid rows']", "8"); pg.keyboard.press("Tab")
            # save and reload: the YAML has layout custom, the grid and every at
            pg.click("#page-apply")
            pg.wait_for_selector("#page-id:disabled")
            g, ats = stored_at(pg, name)
            assert g["layout"] == "custom" and g["grid"] == [12, 8]
            assert set(ats) == {"cams/Driveway", "cams/Porch", "cams/Garage"} and all(len(a) == 4 for a in ats.values())
            boxes = list(ats.values())
            for i, a in enumerate(boxes):
                for b in boxes[i + 1:]:
                    assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]
            assert ats["cams/Driveway"][2] == 8 and ats["cams/Porch"][:2] != [6, 0]
            pg.click("#page-cancel")
            pg.reload()
            pg.goto(base + "pages")
            pg.click(f"#pages tr[data-id='{name}'] button:has-text('Edit')")
            pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
            assert pg.input_value("[aria-label='camera page layout']") == "custom"
            assert pg.locator("#pe-stage .cam-ov .pe-b").count() == 3
            assert box_rect(pg, "Driveway")["w"] > box_rect(pg, "Porch")["w"] * 1.2
            # switching back to a preset: positions and grid are not written
            shot(pg, f"camera-custom-reopened-{size['width']}")
            pg.select_option("[aria-label='camera page layout']", "2x2")
            assert pg.is_hidden("#pe-stage .cam-ov")
            pg.click("#page-apply")
            pg.wait_for_selector("#page-id:disabled")
            g, ats = stored_at(pg, name)
            assert g["layout"] == "2x2" and "grid" not in g and all(a is None for a in ats.values())
            assert [e for e in errors if "404" not in e] == [], errors
            assert images == [], images
            ctx.close()
        finally:
            br.close()


def test_custom_layout_desktop(base):
    run_custom(base, DESKTOP, "customdesk")


def test_custom_layout_phone(base):
    run_custom(base, PHONE, "customphone")


def test_custom_layout_full_grid_add_and_grid_scale(base):
    """A custom page whose boxes fill the grid (two cameras from auto: 2 x 1) still takes a third camera: the largest
    box gives up half. A finer grid keeps every box's share of the screen. The list is numbered row by row."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = br.new_context(viewport=DESKTOP).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "pages")
            pg.click("#page-new")
            pg.click("#page-newcam")
            pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
            pg.fill("#page-id", "fullgrid")
            for n in ("Porch", "Driveway"):
                pg.check(f"[aria-label='use camera {n}']")
            pg.select_option("[aria-label='camera page layout']", "custom")
            pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
            labels = lambda: pg.eval_on_selector_all("#pe-stage .cam-ov .pe-b", "e => e.map(x => x.getAttribute('aria-label'))")
            assert any("column 1, row 1, 6 by 8" in x for x in labels()) and any("column 7, row 1, 6 by 8" in x for x in labels())
            pg.check("[aria-label='use camera Garage']")
            assert pg.locator("#pe-stage .cam-ov .pe-b").count() == 3
            assert "takes half of the place" in pg.inner_text("#pe-camstatus")
            assert any("Garage, column 1, row 5, 6 by 4" in x for x in labels()), labels()   # the box is taller than wide on screen: split across
            # numbered row by row (as the display picks them), no reorder buttons
            names = pg.eval_on_selector_all("#pe-camform li.cam-sel .cam-name", "e => e.map(x => x.textContent)")
            assert names == ["Porch", "Driveway", "Garage"]
            assert pg.locator("#pe-camform li.cam-sel .cam-up:visible").count() == 0
            # a grid twice as fine: same shares (cells doubled)
            pg.fill("[aria-label='camera grid columns']", "24"); pg.keyboard.press("Tab")
            assert any("Garage, column 1, row 5, 12 by 4" in x for x in labels()), labels()
            pg.fill("[aria-label='camera grid columns']", "99"); pg.keyboard.press("Tab")
            assert pg.input_value("[aria-label='camera grid columns']") == "24"    # at most 24, the field says so
            shot(pg, "camera-custom-fullgrid-1280")
            assert errors == [], errors
        finally:
            br.close()


def test_custom_layout_undo_redo_where_and_overlay(base):
    """#173: the boxes are drawn over the server's preview, undo and redo (buttons and keys) cover add, remove, move and
    layout, and a new camera can take a chosen half of the selected camera."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size in (DESKTOP, PHONE):
                pg = br.new_context(viewport=size).new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", PW)
                pg.keyboard.press("Enter")
                pg.wait_for_url(lambda u: not u.endswith("/login"))
                pg.goto(base + "pages")
                pg.click("#page-new")
                pg.click("#page-newcam")
                pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
                pg.fill("#page-id", "undopage")
                pg.check("[aria-label='use camera Porch']")
                pg.select_option("[aria-label='camera page layout']", "custom")
                pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
                boxes = lambda: [b.replace(", selected", "") for b in pg.eval_on_selector_all("#pe-stage .cam-ov .pe-b", "e => e.map(x => x.getAttribute('aria-label'))")]
                # over the preview: the same rectangle, and the preview shows the placeholder, no picture
                pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Porch')")
                pv, ov = (pg.evaluate("s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }", s)
                          for s in ("#preview", "#pe-stage .cam-ov"))
                # the page's area: the preview's width, without its header and footer rows (where the tiles are)
                row = pv[3] / 67
                want = [pv[0], pv[1] + row, pv[2], pv[3] - 2 * row]
                assert all(abs(a - b) < 2 for a, b in zip(want, ov)), (want, ov)
                assert not pg.locator("#pe-stage img, #pe-stage canvas").count()
                # add Driveway: second half; undo takes it away, redo brings it back
                pg.check("[aria-label='use camera Driveway']")
                assert len(boxes()) == 2
                pg.click("#pe-camform >> button:has-text('Undo')")
                assert len(boxes()) == 1 and not pg.is_checked("[aria-label='use camera Driveway']")
                pg.click("#pe-camform >> button:has-text('Redo')")
                assert len(boxes()) == 2 and pg.is_checked("[aria-label='use camera Driveway']")
                # the first half goes to the new camera when asked
                pg.click("#pe-camform >> button:has-text('Undo')")
                pg.select_option("[aria-label='which half the new camera takes']", "first")
                pg.check("[aria-label='use camera Driveway']")
                assert any("Driveway, column 1, row 1, 6 by 8" in b for b in boxes()), boxes()
                assert any("Porch, column 7, row 1, 6 by 8" in b for b in boxes()), boxes()
                # a camera added to a chosen (selected) box, while there is free room elsewhere
                pg.locator("#pe-stage .cam-ov .pe-b[aria-label^='camera Porch,']").focus()
                pg.select_option("[aria-label='where a new camera goes']", "selected")
                pg.select_option("[aria-label='which half the new camera takes']", "second")
                pg.check("[aria-label='use camera Garage']")
                assert any("Porch, column 7, row 1, 3 by 8" in b or "Porch, column 7, row 1, 6 by 4" in b for b in boxes()), boxes()
                # keyboard: Ctrl+Z (focus on a box) undoes, Ctrl+Y redoes; move a box, undo puts it back
                pg.locator("#pe-stage .cam-ov .pe-b[aria-label^='camera Garage,']").focus()
                before = boxes()
                pg.keyboard.press("Shift+ArrowLeft")
                assert boxes() != before
                pg.keyboard.press("Control+z")
                assert boxes() == before, (boxes(), before)
                pg.keyboard.press("Control+y")
                assert boxes() != before
                after = boxes()
                pg.keyboard.press("Control+z")
                assert boxes() == before
                pg.keyboard.press("Control+Shift+z")
                assert boxes() == after
                pg.keyboard.press("Control+z")
                assert boxes() == before
                # a bounded history: the Undo button is disabled again once all is undone
                for _ in range(60):
                    if pg.is_disabled("#pe-camform >> button:has-text('Undo')"):
                        break
                    pg.click("#pe-camform >> button:has-text('Undo')")
                assert pg.is_disabled("#pe-camform >> button:has-text('Undo')")
                shot(pg, f"camera-custom-overlay-{size['width']}")
                assert errors == [], errors
                pg.context.close()
        finally:
            br.close()


def test_custom_layout_drop_new_camera_on_spot(base):
    """#252: a camera dragged from the list lands on the chosen cell (others make room), the Place button does the
    same from the keyboard, and undo takes it away."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size in (DESKTOP, PHONE):
                pg = br.new_context(viewport=size).new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", PW)
                pg.keyboard.press("Enter")
                pg.wait_for_url(lambda u: not u.endswith("/login"))
                pg.goto(base + "pages")
                pg.click("#page-new")
                pg.click("#page-newcam")
                pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
                pg.fill("#page-id", "droppage")
                pg.check("[aria-label='use camera Porch']")
                pg.select_option("[aria-label='camera page layout']", "custom")
                pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
                boxes = lambda: [b.replace(", selected", "") for b in pg.eval_on_selector_all("#pe-stage .cam-ov .pe-b", "e => e.map(x => x.getAttribute('aria-label'))")]
                assert "6 by 8" not in boxes()[0] and "12 by 8" in boxes()[0], boxes()
                row = pg.locator("#pe-camform .cam-row", has=pg.locator("[aria-label='use camera Driveway']"))
                ov = pg.locator("#pe-stage .cam-ov")
                pg.wait_for_function("() => document.querySelector('#pe-stage .cam-ov').getBoundingClientRect().width > 50")
                # synthetic drag events (the real pointer path needs both the list and the grid on screen at once)
                pg.evaluate("""([rowSel, fx, fy]) => {
                    const row = document.querySelector(rowSel).closest('label'), ov = document.querySelector('#pe-stage .cam-ov'), r = ov.getBoundingClientRect();
                    const dt = new DataTransfer(), at = (t, type) => t.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, clientX: r.left + r.width * fx, clientY: r.top + r.height * fy }));
                    at(row, 'dragstart'); at(ov, 'dragover');
                    window.__ph = !document.querySelector('#pe-stage .pe-ph').hidden;
                    window.__dim = document.querySelector('#pe-stage').classList.contains('dragging');
                    at(ov, 'drop'); at(row, 'dragend');
                    window.__stale = document.querySelector('#pe-stage').classList.contains('pv-stale');
                }""", ["[aria-label='use camera Driveway']", 0.9, 0.9])
                assert pg.evaluate("window.__ph") is True
                # #334: the preview's tiles are dimmed while the camera is dragged in, and normal again after the drop
                assert pg.evaluate("window.__dim") is True
                assert pg.evaluate("document.querySelector('#pe-stage').classList.contains('dragging')") is False
                # ... and stay dimmed until the preview for the new layout is drawn
                assert pg.evaluate("window.__stale") is True
                pg.wait_for_function("() => !document.querySelector('#pe-stage').classList.contains('pv-stale')")
                assert len(boxes()) == 2, boxes()
                d = [b for b in boxes() if b.startswith("camera Driveway")][0]
                assert "column 9, row 7, 4 by 2" in d, d
                pg.click("#pe-camform >> button:has-text('Undo')")
                assert len(boxes()) == 1 and not pg.is_checked("[aria-label='use camera Driveway']")
                # keyboard: Place, arrow keys, Enter
                pg.focus("[aria-label='place Garage on the grid']")
                pg.keyboard.press("Enter")
                for _ in range(3):
                    pg.keyboard.press("ArrowRight")
                pg.keyboard.press("ArrowDown")
                assert pg.locator("#pe-stage .pe-ph:not([hidden])").count() == 1
                shot(pg, f"camera-drop-place-{size['width']}")
                pg.keyboard.press("Enter")
                assert len(boxes()) == 2, boxes()
                assert any(b.startswith("camera Garage, column 1, row 1, 6 by 8") for b in boxes()), boxes()
                pg.click("#pe-camform >> button:has-text('Undo')")
                assert len(boxes()) == 1
                # pointer or touch: Place, then a click on a grid cell drops it there
                pg.click("[aria-label='place Garage on the grid']")
                assert pg.locator("#pe-stage .pe-ph:not([hidden])").count() == 1
                ov.scroll_into_view_if_needed()
                r = ov.bounding_box()
                pg.mouse.click(r["x"] + r["width"] * 0.04, r["y"] + r["height"] * 0.06)
                assert len(boxes()) == 2, boxes()
                g = [b for b in boxes() if b.startswith("camera Garage")][0]
                assert "column 1, row 1, 4 by 2" in g, g
                assert pg.locator("#pe-stage .pe-ph:not([hidden])").count() == 0
                assert errors == [], errors
        finally:
            br.close()


def test_custom_layout_tiles_follow_drag(base):
    """#358: while a box is dragged over another, the other box (the tile) moves along live."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size in (DESKTOP, PHONE):
                pg = br.new_context(viewport=size).new_page()
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", PW)
                pg.keyboard.press("Enter")
                pg.wait_for_url(lambda u: not u.endswith("/login"))
                pg.goto(base + "pages")
                pg.click("#page-new")
                pg.click("#page-newcam")
                pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
                pg.fill("#page-id", "followpage")
                pg.check("[aria-label='use camera Porch']")
                pg.check("[aria-label='use camera Driveway']")
                pg.select_option("[aria-label='camera page layout']", "custom")
                pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
                pg.wait_for_function("() => document.querySelectorAll('#pe-stage .cam-ov .pe-b').length == 2")
                pg.wait_for_function("() => document.querySelector('#pe-stage .cam-ov').getBoundingClientRect().width > 50")
                bx = lambda i: pg.evaluate("i => { const r = document.querySelectorAll('#pe-stage .cam-ov .pe-b')[i].getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }", i)
                pg.locator('#pe-stage .cam-ov').scroll_into_view_if_needed()
                a, b = bx(0), bx(1)
                pg.mouse.move(a[0] + a[2] / 2, a[1] + a[3] / 2)
                pg.mouse.down()
                steps = 12
                tx, ty = b[0] + b[2] / 2, b[1] + b[3] / 2
                pg.mouse.move(tx, ty, steps=steps)
                settle(pg, '#pe-stage .cam-ov .pe-b')  # the other tile slid aside: read it at rest
                assert pg.evaluate("document.querySelector('#pe-stage').classList.contains('dragging')") is True
                moved = bx(1)
                shot(pg, f"camera-tiles-follow-{size['width']}")
                pg.mouse.up()
                assert moved != b, (moved, b)
        finally:
            br.close()


def test_custom_layout_tiles_follow_drag_in(base):
    """#358: a camera dragged in from the list moves the boxes already on the grid live; leaving the grid puts them back."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size in (DESKTOP, PHONE):
                pg = br.new_context(viewport=size).new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", PW)
                pg.keyboard.press("Enter")
                pg.wait_for_url(lambda u: not u.endswith("/login"))
                pg.goto(base + "pages")
                pg.click("#page-new")
                pg.click("#page-newcam")
                pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
                pg.fill("#page-id", "followin")
                pg.check("[aria-label='use camera Porch']")
                pg.select_option("[aria-label='camera page layout']", "custom")
                pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
                pg.wait_for_function("() => document.querySelector('#pe-stage .cam-ov').getBoundingClientRect().width > 50")
                got = pg.evaluate("""([rowSel, fx, fy]) => {
                    const row = document.querySelector(rowSel).closest('label'), ov = document.querySelector('#pe-stage .cam-ov'), r = ov.getBoundingClientRect();
                    const dt = new DataTransfer(), at = (t, type, x, y) => t.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, clientX: x, clientY: y }));
                    const box = () => { const s = document.querySelector('#pe-stage .cam-ov .pe-b').style; return [s.left, s.top, s.width, s.height].join(' '); };
                    const before = box();
                    at(row, 'dragstart', 0, 0); at(ov, 'dragover', r.left + r.width * fx, r.top + r.height * fy);
                    const during = box();
                    at(ov, 'dragleave', -10, -10);
                    const after = box();
                    at(row, 'dragend', 0, 0);
                    return [before, during, after, box()];
                }""", ["[aria-label='use camera Driveway']", 0.9, 0.9])
                before, during, after, ended = got
                assert during != before, got
                assert after == before and ended == before, got
                assert pg.locator("#pe-stage .cam-ov .pe-b").count() == 1
                assert errors == [], errors
        finally:
            br.close()


def test_custom_layout_place_button_boxes_make_room_live(base):
    """#448: while a camera is placed with the Place button the boxes already there make room live; Escape or leaving the button puts them back."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size in (DESKTOP, PHONE):
                pg = br.new_context(viewport=size).new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", PW)
                pg.keyboard.press("Enter")
                pg.wait_for_url(lambda u: not u.endswith("/login"))
                pg.goto(base + "pages")
                pg.click("#page-new")
                pg.click("#page-newcam")
                pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
                pg.fill("#page-id", "placelive")
                pg.check("[aria-label='use camera Porch']")
                pg.select_option("[aria-label='camera page layout']", "custom")
                pg.wait_for_selector("#pe-stage .cam-ov .pe-b")
                pg.wait_for_function("() => document.querySelector('#pe-stage .cam-ov').getBoundingClientRect().width > 50")
                geom = lambda: pg.evaluate("() => { const s = document.querySelector('#pe-stage .cam-ov .pe-b').style; return [s.left, s.top, s.width, s.height].join(' '); }")
                dragging = lambda: pg.evaluate("document.querySelector('#pe-stage').classList.contains('dragging')")
                before = geom()
                pg.focus("[aria-label='place Driveway on the grid']")
                pg.keyboard.press("Enter")
                for _ in range(11):
                    pg.keyboard.press("ArrowRight")
                for _ in range(7):
                    pg.keyboard.press("ArrowDown")
                settle(pg, CAM_BOXES)
                assert pg.locator("#pe-stage .pe-ph:not([hidden])").count() == 1
                assert dragging() is True
                during = geom()
                assert during != before, (before, during)
                shot(pg, f"camera-place-live-{size['width']}")
                pg.keyboard.press("Escape")        # cancels placing; the editor stays open and does not ask to discard
                settle(pg, CAM_BOXES)
                assert geom() == before and dragging() is False
                assert pg.locator(".modal.modal-editor #pe-camform").is_visible()
                assert "Keep editing" not in pg.inner_text("body")
                assert pg.locator("#pe-stage .pe-ph:not([hidden])").count() == 0
                # leaving the Place button cancels too
                pg.focus("[aria-label='place Driveway on the grid']")
                pg.keyboard.press("Enter")
                pg.keyboard.press("ArrowRight")
                pg.keyboard.press("Tab")
                settle(pg, CAM_BOXES)
                assert geom() == before and dragging() is False
                # placing again and dropping gives the same places
                pg.focus("[aria-label='place Driveway on the grid']")
                pg.keyboard.press("Enter")
                for _ in range(11):
                    pg.keyboard.press("ArrowRight")
                for _ in range(7):
                    pg.keyboard.press("ArrowDown")
                pg.keyboard.press("Enter")
                pg.wait_for_function("() => document.querySelectorAll('#pe-stage .cam-ov .pe-b').length == 2")
                settle(pg, CAM_BOXES)
                assert geom() == during and dragging() is False
                assert errors == [], errors
        finally:
            br.close()


def test_smooth_video_checkbox(base):
    """#283: the "smooth video" checkbox sets graphics.video and opens intervals down to 0.1 s."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size in (DESKTOP, PHONE):
                name = f"video{size['width']}"
                pg = br.new_context(viewport=size).new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", PW)
                pg.keyboard.press("Enter")
                pg.wait_for_url(lambda u: not u.endswith("/login"))
                pg.goto(base + "pages")
                pg.click("#page-new")
                pg.click("#page-newcam")
                pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
                pg.fill("#page-id", name)
                page_iv = "[aria-label='seconds between pictures']"
                pg.check("[aria-label='use camera Porch']")
                pg.check("[aria-label='use camera Garage']")
                pg.locator("#pe-camform li.cam-sel").nth(0).locator("summary").click()
                cam_iv = "[aria-label='interval of Porch']"
                assert pg.get_attribute(page_iv, "min") == "0.5" and pg.get_attribute(cam_iv, "min") == "0.5"
                pg.check("[aria-label='smooth video']")
                # the page's and the cameras' own interval fields follow; the open settings stay open
                assert pg.get_attribute(page_iv, "min") == "0.1" and pg.get_attribute(page_iv, "step") == "0.1"
                assert pg.get_attribute(cam_iv, "min") == "0.1" and pg.is_visible(cam_iv)
                pg.fill(page_iv, "0.2")
                pg.click("#page-apply")     # two cameras at video rates are fine (up to four)
                pg.wait_for_selector("#page-id:disabled")
                pg.click("#page-cancel")
                pg.goto(base + "pages")
                pg.click(f"#pages tr[data-id='{name}'] button:has-text('Edit')")
                pg.wait_for_selector("#pe-camform li.cam-sel")
                assert pg.is_checked("[aria-label='smooth video']")
                assert pg.input_value(page_iv) == "0.2" and pg.get_attribute(page_iv, "min") == "0.1"
                pg.locator("[aria-label='smooth video']").scroll_into_view_if_needed()
                shot(pg, f"camera-video-{size['width']}")
                # unticking it puts the limits back (the server refuses 0.2 s without video)
                pg.uncheck("[aria-label='smooth video']")
                assert pg.get_attribute(page_iv, "min") == "0.5"
                pg.click("#page-apply")
                pg.wait_for_function("() => document.body.innerText.includes(\"needs 'video: true'\")")
                assert errors == [], errors
        finally:
            br.close()


def test_upload_picture_and_thumbnail_checkbox(base, tmp_path):
    """#283: a picture is uploaded in the camera page editor, put on the page, and deleted; thumbnails are a checkbox."""
    from PIL import Image

    png = tmp_path / "Floor plan.png"
    Image.new("RGB", (640, 360), (30, 90, 200)).save(png)
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size in (DESKTOP, PHONE):
                pid, name = f"still{size['width']}", f"Plan {size['width']}"
                pg = br.new_context(viewport=size).new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", PW)
                pg.keyboard.press("Enter")
                pg.wait_for_url(lambda u: not u.endswith("/login"))
                pg.goto(base + "pages")
                pg.click("#page-new")
                pg.click("#page-newcam")
                pg.wait_for_selector(".modal.modal-editor #pe-camform .cam-row")
                pg.fill("#page-id", pid)
                pg.set_input_files("[aria-label='picture file']", str(png))
                pg.fill("[aria-label='picture name']", name)
                pg.click("#pe-camform button:has-text('Upload picture')")
                pg.wait_for_selector(f"[aria-label='use camera {name}']")
                pg.check(f"[aria-label='use camera {name}']")
                pg.check("[aria-label='thumbnails on text displays']")
                pg.locator(".cam-pictures").scroll_into_view_if_needed()
                shot(pg, f"camera-picture-{size['width']}")
                assert pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
                pg.click("#page-apply")
                pg.wait_for_selector("#page-id:disabled")
                pg.click("#page-cancel")
                pg.goto(base + "pages")
                pg.click(f"#pages tr[data-id='{pid}'] button:has-text('Edit')")
                pg.wait_for_selector("#pe-camform li.cam-sel")
                assert pg.is_checked("[aria-label='thumbnails on text displays']")
                assert "ttywall.picture/" + name in pg.inner_text("#pe-camform .cam-selected")
                pg.click(f"[aria-label='delete picture {name}']")
                pg.click(".modal button:has-text('Delete'):visible >> nth=-1")
                pg.wait_for_selector(f"[aria-label='delete picture {name}']", state="detached")
                assert not pg.locator("#pe-camform li.cam-sel").count()
                assert not errors, errors
        finally:
            br.close()
