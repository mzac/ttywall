"""Due dates in a real browser (#993): the Boards page (done, undo, a pasted list) and the generated source form.
1280x800 and 390x844. An invented laboratory. Skipped when /usr/bin/chromium or Playwright is missing."""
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

PW = "e2e-due-dates-password-77"


@pytest.fixture
def base(tmp_path):
    port = free_port()
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "checks", "type": "due_dates", "title": "Lab checks", "items": [
        {"name": "Eyewash test", "date": "2026-01-05", "repeat": "weekly"},
        {"name": "Balance 3 calibration", "date": "2099-01-15", "repeat": "6m"}]}]}))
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
def test_due_dates(base, name):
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
        pg.wait_for_selector("article.board[data-key='checks/dates']")
        assert pg.locator("button[aria-label='Delete Lab checks']").count() == 0      # not a board source
        assert "overdue" in pg.inner_text("article.board .turns")
        pg.get_by_role("button", name="Eyewash test: Done").click()
        pg.wait_for_function("() => !document.querySelector('article.board .turns').textContent.includes('overdue')")
        pg.get_by_role("button", name="Undo the last change of Lab checks").click()
        pg.wait_for_selector("article.board .turns li:has-text('overdue')")
        row = pg.locator('.board-field[data-field="items"]')
        for n, cell in enumerate(("Fume hood inspection", "2099-03-31", "yearly")):
            row.locator("input").nth(n).fill(cell)
        row.get_by_role("button", name="Add row").click()
        pg.wait_for_selector("article.board .turns li:has-text('Fume hood inspection')")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"due-dates-boards-{name}")

        pg.goto(base + "sources")
        add_source(pg, "due_dates")                     # the form generated from the options
        pg.wait_for_selector("#f-timezone")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"due-dates-source-{name}")
        assert not errors, errors
        br.close()
