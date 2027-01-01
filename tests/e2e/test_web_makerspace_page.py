"""The makerspace page (#823) in the page editor in a real browser: New page, machine rows, saving and reopening, the
source's form and the options of a ``machines`` box. 1280x800 and 390x844. Synthetic data only.

Skipped when /usr/bin/chromium or Playwright is missing."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, add_source, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-makerspace-password-823"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2emakerspace")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "door", "type": "spaceapi", "url": "http://127.0.0.1:9/x"}],
                                   "displays": {"wall": {}},
                                   "pages": {"shop": {"boxes": [{"widget": "machines", "at": [0, 0, 12, 12], "options": {
                                       "rows": [{"name": "Wood lathe", "source": "door", "fact": "open"}]}}]}}}))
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "ms-wide"), ({"width": 390, "height": 844}, "ms-phone")])
def test_makerspace_page(base, size, name):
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
            pg.click("#page-newmakerspace")
            pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
            assert pg.input_value("#page-kind") == "makerspace" and pg.is_hidden("#pe-selgroup")
            assert pg.input_value("[aria-label='page source']") == "door"
            pg.fill("#page-id", name)
            pg.click("text=Add machine")
            for key, value in (("name", "Laser cutter"), ("source", "door"), ("fact", "open")):
                pg.fill(f"[aria-label='machine 1 {key}']", value)
            pg.press("[aria-label='machine 1 fact']", "Tab")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Laser cutter')")
            assert not pg.evaluate(UNLABELLED)
            pg.locator("[aria-label='machine 1 name']").scroll_into_view_if_needed()
            shot(pg, name)
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "makerspace", "source": "door",
                                       "machines": [{"name": "Laser cutter", "source": "door", "fact": "open"}]}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("[aria-label='machine 1 name']")
            assert pg.input_value("[aria-label='machine 1 name']") == "Laser cutter"
            pg.goto(base + "pages?page=shop&box=1#pages")      # the core box's generated options form
            pg.wait_for_selector(".modal.modal-editor")
            pg.wait_for_function("() => [...document.querySelectorAll('.modal-editor input')].some(i => i.value === 'Wood lathe')")
            shot(pg, name + "-box")
            pg.goto(base + "sources")
            add_source(pg, "spaceapi")
            pg.wait_for_selector("#f-url")
            assert not pg.evaluate(UNLABELLED)
            shot(pg, name + "-source")
            assert not errors, errors
        finally:
            br.close()
