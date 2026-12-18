"""The Timers page in a real browser (#105): create a timer source, define timers, start/pause/cancel, quick timer.
1280x800 and 390x844. Synthetic data only. Skipped when /usr/bin/chromium or Playwright is missing."""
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

PW = "e2e-timers-password-77"
DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2etimers")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"displays": {"wall": {}},
                                   "pages": {"fixed": {"grid": {"cols": 12, "rows": 12},
                                                       "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}}))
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


def run(base, size, tag, first):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = br.new_context(viewport=size).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: m.type == "error" and "422" not in m.text and errors.append(m.text))
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "timers")
            assert pg.is_visible("#timers")
            if first:
                assert "no timer source yet" in pg.inner_text("#timers")
                pg.once("dialog", lambda d: d.accept("kitchen"))
                pg.click("#src-new")
                pg.wait_for_function("() => document.querySelector('#def-source').value === 'kitchen'")
                pg.click("#def-new")
                pg.fill("#d-id", "tea"); pg.fill("#d-label", "Tea"); pg.fill("#d-duration", "5m")
                pg.select_option("#d-finish", "warn")
                pg.click("#def-form button[type=submit]")
                pg.wait_for_function("() => document.querySelector('#defs').textContent.includes('Tea')")
                pg.click("#def-new")
                pg.select_option("#d-kind", "countdown")
                pg.fill("#d-id", "launch"); pg.fill("#d-label", "Launch"); pg.fill("#d-target", "2041-06-01 08:00")
                pg.click("#def-form button[type=submit]")
                pg.wait_for_function("() => document.querySelectorAll('#defs tbody tr').length === 2")
                pg.click("#def-new")      # an invalid one is refused with a message, nothing saved
                pg.fill("#d-id", "bad id"); pg.select_option("#d-kind", "countdown"); pg.fill("#d-target", "soon")
                pg.click("#def-form button[type=submit]")
                pg.wait_for_function("() => document.querySelector('#form-error').textContent.length > 0")
                pg.click("#def-cancel")
            pg.wait_for_function("() => document.querySelector('#timers').textContent.includes('Tea')")
            assert pg.evaluate(UNLABELLED) == []
            row = pg.locator("#timers tbody tr", has_text="Tea")
            assert "idle" in row.inner_text() and "05:00" in row.inner_text()
            row.locator("button:has-text('Start')").click()
            pg.wait_for_function("() => /running/.test(document.querySelector('#timers').textContent)")
            pg.wait_for_function("() => /0[34]:[0-9][0-9]/.test(document.querySelector('#timers tbody tr').textContent)")
            row.locator("button:has-text('Pause')").click()
            pg.wait_for_function("() => /paused/.test(document.querySelector('#timers').textContent)")
            row.locator("button:has-text('Resume')").click()
            pg.wait_for_function("() => /running/.test(document.querySelector('#timers').textContent)")
            pg.fill("#quick-label", "Pasta"); pg.fill("#quick-minutes", "12")
            pg.click("#quick-form button[type=submit]")
            pg.wait_for_function("() => document.querySelector('#timers').textContent.includes('Pasta (quick)')")
            q = pg.locator("#timers tbody tr", has_text="Pasta")
            assert "11:5" in q.inner_text() or "12:00" in q.inner_text()
            shot(pg, f"timers-page-{size['width']}")
            q.locator("button:has-text('Cancel')").click()
            pg.wait_for_function("() => !document.querySelector('#timers').textContent.includes('Pasta')")
            row.locator("button:has-text('Cancel')").click()
            pg.wait_for_function("() => /idle/.test(document.querySelector('#timers').textContent)")
            assert errors == [], errors
        finally:
            br.close()


def test_timers_page_desktop(base):
    run(base, DESKTOP, "d", True)


def test_timers_page_phone(base):
    run(base, PHONE, "p", False)
