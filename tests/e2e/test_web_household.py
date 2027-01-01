"""The household board in a real browser (#825): the source form, the Boards page (done, swap, hide the names, undo)
and the page in the page editor. 1280x800 and 390x844. An invented family. Skipped when /usr/bin/chromium or Playwright
is missing."""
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

PW = "e2e-household-password-77"


@pytest.fixture
def base(tmp_path):
    port = free_port()
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "home", "type": "household", "title": "Our week",
                                                "turns": [{"task": "Dishwasher", "people": "Leo, Nora"},
                                                          {"task": "Feed the cat", "people": "Nora, Leo"}]}],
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
def test_household(base, name):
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
        pg.wait_for_selector("article.board[data-key='home/home']")
        assert pg.locator("button[aria-label='Delete Our week']").count() == 0      # not a board source
        dinner = pg.locator('.board-field[data-field="dinner"]')
        for n, cell in enumerate(("mon", "Vegetable lasagne", "Leo", "18:30")):
            dinner.locator("input").nth(n).fill(cell)
        dinner.get_by_role("button", name="Add row").click()
        pg.wait_for_selector("article.board td:has-text('Vegetable lasagne')")
        pg.get_by_role("button", name="Dishwasher: Done").click()
        pg.wait_for_selector("article.board .turns li:has-text('(done)')")
        pg.get_by_role("button", name="Feed the cat: Swap").click()
        pg.wait_for_selector("button[aria-label='Feed the cat: Swap back']")
        shot(pg, f"household-boards-{name}")
        pg.locator('.board-field[data-field="privacy"]').get_by_role("button", name="hidden").click()
        pg.wait_for_selector("article.board .turns li:has-text('name hidden')")
        card = pg.inner_text("article.board")
        assert "Leo" not in card and "Nora" not in card
        shot(pg, f"household-boards-hidden-{name}")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)

        pg.goto(base + "pages")
        pg.click("#page-new")
        pg.click("#page-newhousehold")
        pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
        assert pg.input_value("#page-kind") == "household" and pg.is_hidden("#pe-selgroup")
        pg.fill("#page-id", "hallway")
        pg.fill("[aria-label='heading']", "Our week")
        pg.press("[aria-label='heading']", "Tab")
        pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Dishwasher')")
        preview = pg.inner_text("#preview")
        assert "Leo" not in preview and "Nora" not in preview
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"household-editor-{name}")
        pg.click("#page-form button[type=submit]")
        pg.wait_for_selector(".modal.modal-editor", state="hidden")

        pg.goto(base + "sources")
        add_source(pg, "household")                     # the form generated from the options
        pg.wait_for_selector("#f-timezone")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"household-source-{name}")
        assert not errors, errors
        br.close()
