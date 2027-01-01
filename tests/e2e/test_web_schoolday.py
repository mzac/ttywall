"""A school day in a real browser (#822): the source form, the Boards page (paste the timetable with a preview, change
today, undo) and the page in the page editor. 1280x800 and 390x844. An invented school. Skipped when /usr/bin/chromium
or Playwright is missing."""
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

PW = "e2e-school-password-77"


@pytest.fixture
def base(tmp_path):
    port = free_port()
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "school", "type": "schoolday", "periods": [
        {"start": "00:01", "end": "23:59", "label": "Period 1"}],
        "weekdays": [{"days": "mon-sun"}], "plans": [{"id": "normal", "label": "normal day"}]}],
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
def test_school_day(base, name):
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
        pg.wait_for_selector("article.board[data-key='school/today']")
        assert pg.locator("button[aria-label='Delete School day']").count() == 0      # not a board source
        shot(pg, f"schoolday-boards-{name}")
        pg.locator('.board-field[data-field="timetable"]').get_by_role("button", name="Import").click()
        pg.fill("#rows-text", "00:01,12:00,Morning club\n12:00,23:59,Afternoon club\nnoon,13:00,Broken")
        pg.click("#rows-check")
        pg.wait_for_selector("#rows-preview td:has-text('Morning club')")
        assert "time of day" in pg.inner_text("#rows-preview")
        shot(pg, f"schoolday-import-{name}")
        pg.click("#rows-go")
        pg.wait_for_selector("article.board td:has-text('Afternoon club')")
        plan = pg.locator('.board-field[data-field="plan"]')
        plan.get_by_role("button", name="No school").click()
        pg.wait_for_function("() => document.querySelector('.board-field[data-field=plan]').textContent"
                             ".includes('No school')")
        pg.get_by_role("button", name="Undo the last change of School day").click()
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)

        pg.goto(base + "pages")
        pg.click("#page-new")
        pg.click("#page-newschoolday")
        pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
        assert pg.input_value("#page-kind") == "schoolday" and pg.is_hidden("#pe-selgroup")
        pg.fill("#page-id", "bells")
        pg.fill("[aria-label='heading']", "Hillside School")
        pg.press("[aria-label='heading']", "Tab")
        pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('club')")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"schoolday-editor-{name}")
        pg.click("#page-form button[type=submit]")
        pg.wait_for_selector(".modal.modal-editor", state="hidden")

        pg.goto(base + "sources")
        add_source(pg, "schoolday")                     # the form generated from the options
        pg.wait_for_selector("#f-timezone")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"schoolday-source-{name}")
        assert not errors, errors
        br.close()
