"""The word wall in a real browser (#828): the source form, the Boards page (import the list with a preview, undo) and
the page in the page editor. 1280x800 and 390x844. An invented list. Skipped when /usr/bin/chromium or Playwright is
missing."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_boards import SIZES, fits
from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, add_source, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-words-password-77"
CSV = ("word,reading,meaning,example,translation\n"
       "θάλασσα,thálassa,sea,Η θάλασσα είναι ήρεμη σήμερα.,The sea is calm today.\n"
       "ψωμί,psomí,bread\n")


@pytest.fixture
def base(tmp_path):
    port = free_port()
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "greek", "type": "wordwall", "language": "Greek",
                                                "change_seconds": 86400, "order": "sequence"}],
                                   "displays": {"wall": {}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--config", str(cfg), "--data-dir", str(tmp_path / "data")], cwd=ROOT, env=env,
                            stdout=open(tmp_path / "server.log", "wb"), stderr=subprocess.STDOUT)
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


@pytest.mark.parametrize("name", list(SIZES))
def test_word_wall(base, name):
    size = SIZES[name]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        pg = br.new_context(viewport=size).new_page()
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(f"{pg.url}: {e.stack}"))
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        pg.goto(base + "login")
        pg.fill("#username", "admin")
        pg.fill("#password", PW)
        pg.keyboard.press("Enter")
        pg.wait_for_url(lambda u: not u.endswith("/login"))

        pg.goto(base + "boards")
        pg.wait_for_selector("article.board[data-key='greek/words']")
        pg.locator('.board-field[data-field="cards"]').get_by_role("button", name="Import").click()
        pg.fill("#rows-text", CSV)
        pg.click("#rows-check")
        pg.wait_for_selector("#rows-preview td:has-text('θάλασσα')")
        assert "header" in pg.inner_text("#rows-preview")
        shot(pg, f"wordwall-import-{name}")
        pg.click("#rows-go")
        pg.wait_for_selector("article.board td:has-text('psomí')")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"wordwall-boards-{name}")

        pg.goto(base + "pages")
        pg.click("#page-new")
        pg.click("#page-newwordwall")
        pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
        assert pg.input_value("#page-kind") == "wordwall" and pg.is_hidden("#pe-selgroup")
        pg.fill("#page-id", "words")
        pg.fill("[aria-label='heading']", "Greek for beginners")
        pg.press("[aria-label='heading']", "Tab")
        pg.wait_for_function("() => /sea|bread/.test(document.querySelector('#preview').textContent)")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"wordwall-editor-{name}")
        pg.click("#page-form button[type=submit]")
        pg.wait_for_selector(".modal.modal-editor", state="hidden")

        pg.goto(base + "sources")
        add_source(pg, "wordwall")                      # the form generated from the options
        pg.wait_for_selector("#f-change_seconds")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"wordwall-source-{name}")
        assert not errors, errors
        br.close()
