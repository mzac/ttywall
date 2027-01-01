"""The day picture page (#827) in the page editor: the source, the power from another source's facts, the kept day,
the text preview and the graphics preview, saving and reopening. 1280x800 and 390x844. Skipped without chromium."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_boards import fits
from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-daypicture-password-77"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2edaypicture")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "outside", "type": "ecowitt", "url": "http://192.0.2.1"},   # nobody there
                                               {"id": "beach", "type": "marine"}],
                                   "displays": {"wall": {}}}))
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "daypicture-wide"),
                                       ({"width": 390, "height": 844}, "daypicture-phone")])
def test_daypicture_page(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = br.new_context(viewport=size).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "pages")
            pg.click("#page-new")
            pg.click("#page-newdaypicture")
            pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
            assert pg.input_value("#page-kind") == "daypicture" and pg.is_hidden("#pe-selgroup")
            pg.wait_for_function("() => document.querySelector(\"[aria-label='page source']\").value === 'outside'")
            assert pg.locator("[aria-label='page source'] option").all_text_contents() == ["outside"]   # not the other one with a box "now"
            pg.fill("#page-id", name)
            pg.fill("[aria-label^='Solar power']", "outside.solar")
            pg.fill("[aria-label^='Temperature of the longest']", "40")
            pg.select_option("[aria-label='Days kept']", "3")
            pg.press("[aria-label^='Temperature of the longest']", "Tab")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Outside')")
            assert not pg.evaluate(UNLABELLED)
            fits(pg, size)
            shot(pg, name)
            pg.select_option("#prev-mode", "graphics")
            pg.wait_for_function("() => { const i = document.querySelector('#preview-img'); return !!i && i.complete && i.naturalWidth > 0 && !i.hidden; }", timeout=20000)
            pg.wait_for_timeout(500)
            shot(pg, name + "-preview")
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "daypicture", "source": "outside", "temp_max": 40, "keep_days": 3,
                                       "inputs": {"solar": "outside.solar"}}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("#pe-boardform [aria-label^='Solar power']")
            assert pg.input_value("[aria-label^='Solar power']") == "outside.solar"
            assert pg.input_value("[aria-label^='Temperature of the longest']") == "40"
            assert not errors, errors
        finally:
            br.close()
