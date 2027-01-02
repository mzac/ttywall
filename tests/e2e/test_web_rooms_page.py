"""The rooms page (#811) in the page editor in a real browser: New page, the source and heading, saving and
reopening, and the source's generated form. 1280x800 and 390x844. Synthetic data only.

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

PW = "e2e-rooms-password-77"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2erooms")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "centre", "type": "rooms", "rooms": [{"name": "Main Hall"}],
                                                "url1_env": "E2E_ROOMS_ICS"},
                                              {"id": "lab", "type": "rooms", "kind": "instruments",
                                               "rooms": [{"name": "Microscope"}], "url1_env": "E2E_ROOMS_ICS"}],
                                  "displays": {"wall": {}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"), E2E_ROOMS_ICS="http://127.0.0.1:9/hall.ics")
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "rooms-wide"),
                                       ({"width": 390, "height": 844}, "rooms-phone")])
def test_rooms_page(base, size, name):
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
            pg.click("#page-newrooms")
            pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
            assert pg.input_value("#page-kind") == "rooms" and pg.is_hidden("#pe-selgroup")
            assert pg.input_value("[aria-label='page source']") == "centre"
            pg.fill("#page-id", name)
            pg.fill("[aria-label='heading']", "Riverside Centre")
            pg.press("[aria-label='heading']", "Tab")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.trim().length > 0")
            assert not pg.evaluate(UNLABELLED)
            shot(pg, name)
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "rooms", "source": "centre", "title": "Riverside Centre"}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("#pe-boardform [aria-label='heading']")
            assert pg.input_value("#page-kind") == "rooms"
            pg.goto(base + "boards")        # shared instruments (#994): out of order by hand, and undo
            box = pg.locator("#boards")
            box.get_by_label("New row of Out of order: Name").fill("microscope")
            box.get_by_label("New row of Out of order: Note").fill("lamp")
            box.get_by_role("button", name="Add row").click()
            box.get_by_role("cell", name="lamp").wait_for()
            assert box.get_by_role("cell", name="Microscope").count() == 1
            assert box.get_by_role("button", name="Delete").count() == 0     # the board belongs to the source
            assert not pg.evaluate(UNLABELLED)
            shot(pg, name + "-board")
            box.get_by_role("button", name="Undo").click()
            box.get_by_role("cell", name="lamp").wait_for(state="detached")
            pg.goto(base + "sources")
            add_source(pg, "rooms")             # the form generated from the options, with a secret per row
            pg.wait_for_selector("#f-schedule_url")
            assert not pg.evaluate(UNLABELLED)
            shot(pg, name + "-source")
            assert not errors, errors
        finally:
            br.close()
