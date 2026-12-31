"""The tide and surf page (#786) in the page editor in a real browser: New tide page, the sources, headings, beach
direction and units, saving and reopening. 1280x800 and 390x844. Synthetic data only.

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

PW = "e2e-tides-password-786"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2etides")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [
        {"id": "tide", "type": "tides", "station": "0000000", "url": "http://127.0.0.1:9"},
        {"id": "surf", "type": "marine", "location_env": "TTY_E2E_PLACE", "url": "http://127.0.0.1:9"}],
        "displays": {"wall": {}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    env["TTY_E2E_PLACE"] = "36,0"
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "tides-wide"), ({"width": 390, "height": 844}, "tides-phone")])
def test_tides_page(base, size, name):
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
            shot(pg, name + "-chooser")
            pg.click("#page-newtides")
            pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
            assert pg.input_value("#page-kind") == "tides" and pg.is_hidden("#pe-selgroup")
            assert pg.input_value("[aria-label='page source']") == "tide"
            pg.fill("#page-id", name)
            pg.fill("[aria-label='heading']", "Example Surf Shop")
            pg.fill("[aria-label='Second heading (optional)']", "open 9 to 6")
            pg.select_option("[aria-label='marine source']", "surf")
            pg.select_option("[aria-label='Units']", "imperial")
            pg.select_option("[aria-label='Tide curve']", "36")
            pg.select_option("[aria-label='compass point the beach looks to']", "270")
            assert pg.input_value("#pe-boardform input[type=number]") == "270"
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('surf now')")
            assert not pg.evaluate(UNLABELLED)
            shot(pg, name)
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "tides", "source": "tide", "title": "Example Surf Shop",
                                       "subtitle": "open 9 to 6", "marine": "surf", "units": "imperial", "hours": 36,
                                       "beach_facing": 270}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("#pe-boardform [aria-label='heading']")
            assert pg.input_value("[aria-label='Units']") == "imperial" and pg.input_value("#page-kind") == "tides"
            assert pg.input_value("[aria-label='compass point the beach looks to']") == "270"
            assert not errors, errors
        finally:
            br.close()
