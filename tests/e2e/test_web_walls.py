"""The Walls page (#134) in a real browser: make a wall, preview the whole wall, delete it, at 1280x800 and 390x844.
``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots (LOOK at them)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, Watch, free_port, shot
from tests.e2e.test_web_messages import SIZES, _login

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2ewall")
    http, https = free_port(), free_port()
    cfg = tmp / "cfg.yaml"
    box = [{"widget": "problems", "at": [0, 0, 12, 12]}]
    cfg.write_text(yaml.safe_dump({
        "server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"}, "timezone": "UTC"},
        "displays": {"wall-a": {}, "wall-b": {}, "wall-c": {}, "wall-d": {}},
        "pages": {"main": {"title": "Main", "boxes": box}, "second": {"title": "Second", "boxes": box}},
        "plugins": [{"id": "demo", "type": "selftest", "interval": "2s",
                     "items": [{"key": "demo/disk", "title": "Demo disk", "severity": "crit", "detail": "full"}]}],
    }))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env["TTYWALL_NO_DROP"] = "1"
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "ttywall", "--config", str(cfg), "--data-dir", str(tmp / "data")],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{http}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(base + "livez", timeout=1).read()
            break
        except OSError:
            time.sleep(0.05)
    else:
        proc.kill()
        pytest.fail("server did not start: " + (tmp / "server.log").read_text())
    yield {"base": base}
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_walls_page(server, size):
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            w = Watch(pg)
            pg.goto(base + "walls")
            assert pg.locator("header nav a.on").inner_text() == "Displays"
            assert pg.locator("nav.sidemenu a[aria-current]").evaluate("e => e.firstChild.textContent.trim()") == "Walls"
            pg.wait_for_selector("#walls tbody td.empty")
            pg.click("#wall-new")
            pg.fill("#w-id", "lobby")
            pg.fill("#w-rows", "2"); pg.fill("#w-cols", "2"); pg.dispatch_event("#w-cols", "change")
            assert pg.locator("#w-grid select").count() == 4
            pg.click("#wall-form button[type=submit]")                    # places without a display: refused
            assert "every place" in pg.inner_text("#form-error")
            for i, d in enumerate(("wall-a", "wall-b", "wall-c", "wall-d")):
                pg.locator("#w-grid select").nth(i).select_option(d)
            pg.fill("#w-bz-cols", "2"); pg.fill("#w-bz-rows", "1")
            pg.click("#wall-preview-btn")
            pg.wait_for_selector("#wall-slices .wall-slice")
            assert pg.locator("#wall-slices .wall-slice").count() == 4
            shot(pg, f"walls-editor-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            pg.click("#wall-form button[type=submit]")
            pg.wait_for_selector("#walls tbody tr:has-text('lobby')")
            assert "2 x 2" in pg.inner_text("#walls tbody")
            pg.locator("#walls tbody tr", has_text="lobby").locator("button:has-text('Screen off')").click()
            with pg.expect_response(lambda r: r.url.endswith("/walls/lobby/command") and r.status == 200):
                pg.locator("#walls tbody tr", has_text="lobby").locator("button:has-text('Rotation off')").click()
            with pg.expect_response(lambda r: r.url.endswith("/walls/preview")):  # the editor's preview already set the info
                pg.locator("#walls tbody tr", has_text="lobby").locator("button:has-text('Preview')").click()
            pg.wait_for_selector("#wall-prev-info:has-text('cells')")
            shot(pg, f"walls-list-{tag}")
            pg.reload()
            assert "lobby" in pg.inner_text("#walls tbody")
            pg.on("dialog", lambda dlg: dlg.accept())
            pg.locator("#walls tbody tr", has_text="lobby").locator("button:has-text('Delete')").click()
            pg.wait_for_selector("#walls tbody td.empty")
            assert w.take() == []
        finally:
            br.close()
