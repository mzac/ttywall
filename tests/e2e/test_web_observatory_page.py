"""The observatory page's form in the page editor (#802) in a real browser: New observatory page, the source and the
page's options, saving and reopening. 1280x800 and 390x844. Synthetic data only.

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

PW = "e2e-observatory-password-77"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2eobs")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "obs", "type": "observatory",
                                                "alpaca_url": "http://127.0.0.1:9"},
                                               {"id": "sky1", "type": "sky"}], "displays": {"wall": {}}}))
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "observatory-wide"),
                                       ({"width": 390, "height": 844}, "observatory-phone")])
def test_observatory_page(base, size, name):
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
            pg.click("#page-newobservatory")
            pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
            assert pg.input_value("#page-kind") == "observatory" and pg.is_hidden("#pe-selgroup")
            assert pg.input_value("[aria-label='page source']") == "obs"
            assert pg.is_checked("[aria-label='stars']") and pg.input_value("[aria-label='East on the chart']") == "left"
            pg.fill("#page-id", name)
            pg.fill("[aria-label='heading']", "Dome")
            pg.press("[aria-label='heading']", "Tab")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('obs equipment')")
            assert not pg.evaluate(UNLABELLED)
            pg.select_option("[aria-label='sky source']", "sky1")
            pg.uncheck("[aria-label='stars']")
            pg.select_option("[aria-label='East on the chart']", "right")
            shot(pg, name)
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "observatory", "source": "obs", "title": "Dome", "stars": False,
                                       "east": "right", "sky": "sky1"}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("#pe-boardform [aria-label='heading']")
            assert not pg.is_checked("[aria-label='stars']")
            assert pg.input_value("[aria-label='East on the chart']") == "right"
            assert pg.input_value("[aria-label='sky source']") == "sky1"
            assert not errors, errors
        finally:
            br.close()
