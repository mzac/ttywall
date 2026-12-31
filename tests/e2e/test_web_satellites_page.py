"""The satellites page (#744) in the page editor in a real browser: New satellites page, the source and heading, saving
and reopening. 1280x800 and 390x844. Synthetic data only.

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

PW = "e2e-satellites-password-77"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2esat")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "orbit", "type": "satellites", "groups": [],
                                                  "tle": ["VANGUARD 1",
                                                          "1 00005U 58002B   00179.78495062  .00000023  00000-0  28098-4 0  4753",
                                                          "2 00005  34.2682 348.7242 1859667 331.7664  19.3264 10.82419157413667"]}],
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "sat-wide"), ({"width": 390, "height": 844}, "sat-phone")])
def test_satellites_page(base, size, name):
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
            pg.click("#page-newsatellites")
            pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
            assert pg.input_value("#page-kind") == "satellites" and pg.is_hidden("#pe-selgroup")
            assert pg.input_value("[aria-label='page source']") == "orbit"
            pg.fill("#page-id", name)
            assert not pg.is_checked("[aria-label='show_position']")      # #775: off by default
            pg.check("[aria-label='show_position']")
            pg.fill("[aria-label='heading']", "Above us")
            pg.press("[aria-label='heading']", "Tab")
            assert pg.query_selector("#pe-boardform [aria-label='stops']") is None
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('orbit sky')")
            assert not pg.evaluate(UNLABELLED)
            shot(pg, name)
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "satellites", "source": "orbit", "title": "Above us",
                                       "show_position": True}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("#pe-boardform [aria-label='heading']")
            assert pg.is_checked("[aria-label='show_position']")
            assert pg.input_value("[aria-label='heading']") == "Above us" and pg.input_value("#page-kind") == "satellites"
            assert not errors, errors
        finally:
            br.close()
