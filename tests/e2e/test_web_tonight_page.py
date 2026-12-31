"""The Tonight page's form in the page editor (#800) in a real browser: New Tonight page, the sky source, the optional
companions, the curves picked from the source's list, the graphics preview; saving and reopening. 1280x800 and 390x844.
Synthetic data only.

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

PW = "e2e-tonight-password-77"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2etonight")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [
        {"id": "sky1", "type": "sky", "location_env": "TEST_SKY_PLACE", "targets": ["M 42", "M 45", "M 51"]},
        {"id": "cast", "type": "skycast"}], "displays": {"wall": {}}}))   # no place: it never goes online
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"), TEST_SKY_PLACE="40,0")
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "tonight-wide"),
                                       ({"width": 390, "height": 844}, "tonight-phone")])
def test_tonight_page(base, size, name):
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
            pg.click("#page-newtonight")
            pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='curve M 51']")
            assert pg.input_value("#page-kind") == "tonight" and pg.is_hidden("#pe-selgroup")
            assert pg.input_value("[aria-label='page source']") == "sky1"
            assert pg.input_value("[aria-label='conditions source']") == ""
            pg.fill("#page-id", name)
            pg.fill("[aria-label='heading']", "Backyard")
            pg.press("[aria-label='heading']", "Tab")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('sky1 targets')")
            pg.select_option("[aria-label='conditions source']", "cast")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('cast hours')")
            pg.check("[aria-label='curve M 51']")
            assert not pg.evaluate(UNLABELLED)
            shot(pg, name)
            pg.select_option("#prev-mode", "graphics")
            pg.wait_for_function("() => { const i = document.querySelector('#preview-img'); return !!i && i.complete && i.naturalWidth > 0 && !i.hidden; }", timeout=20000)
            pg.wait_for_timeout(500)
            shot(pg, name + "-preview")
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "tonight", "source": "sky1", "title": "Backyard", "conditions": "cast",
                                       "pinned": ["M 51"]}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("#pe-boardform [aria-label='curve M 51']")
            assert pg.is_checked("[aria-label='curve M 51']")
            assert pg.input_value("[aria-label='conditions source']") == "cast"
            assert not errors, errors
        finally:
            br.close()
