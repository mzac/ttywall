"""The Boards page in a real browser (#812): the empty state, adding a board (which makes the source), operating it
with the large buttons, undo, adding and importing list rows, editing and deleting. 1280x800 and 390x844. Synthetic
data only. Skipped when /usr/bin/chromium or Playwright is missing."""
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

PW = "e2e-boards-password-77"
SIZES = {"desktop": {"width": 1280, "height": 800}, "phone": {"width": 390, "height": 844}}


@pytest.fixture
def base(tmp_path):
    port = free_port()
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"displays": {"wall": {}}}))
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


def fits(pg, size):
    assert pg.evaluate("document.documentElement.scrollWidth") <= size["width"] + 1


def field(pg, fid):
    return pg.locator(f'.board-field[data-field="{fid}"]')


def value(pg, fid, text):
    pg.wait_for_function("([f, t]) => { const o = document.querySelector(`.board-field[data-field=\"${f}\"] .board-value`);"
                         " return o && o.textContent === t; }", arg=[fid, text])


def add_field(pg, n, name, kind, extra=None):
    if n:
        pg.click("#b-add-field")
    box = pg.locator("#b-fields fieldset").nth(n)
    box.get_by_label("Name").fill(name)
    box.get_by_label("Type").select_option(kind)
    for label, text in (extra or {}).items():
        box.get_by_label(label).fill(text)


@pytest.mark.parametrize("name", list(SIZES))
def test_boards(base, name):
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
        pg.wait_for_selector("#board-empty")
        shot(pg, f"boards-empty-{name}")

        pg.click("#board-empty [data-empty-add]")
        pg.fill("#b-label", "Match")
        add_field(pg, 0, "Home", "number", {"Smallest": "0"})
        add_field(pg, 1, "Period", "choice", {"Choices": "1st, 2nd, 3\" \\"})
        add_field(pg, 2, "Team", "text")
        add_field(pg, 3, "Menu", "list", {"Columns": "Dish, Price"})
        menu = pg.locator("#b-fields fieldset").nth(3)
        assert menu.get_by_label("Columns").is_visible() and not menu.get_by_label("Smallest").is_visible()
        assert not menu.get_by_label("Most characters").is_visible()
        assert pg.evaluate(UNLABELLED) == []
        shot(pg, f"boards-form-{name}")
        fits(pg, size)
        pg.click("#board-save")
        pg.wait_for_selector("#board-box", state="hidden")
        pg.wait_for_selector('article[data-key="boards/match"]')

        value(pg, "home", "-")
        field(pg, "home").get_by_role("button", name="Home: add 1").click()
        value(pg, "home", "1")
        field(pg, "home").get_by_role("button", name="Home: add 1").click()
        value(pg, "home", "2")
        pg.get_by_role("button", name="Undo the last change of Match").click()
        value(pg, "home", "1")
        field(pg, "period").get_by_role("button", name="Period: 2nd").click()
        pg.wait_for_selector('.board-field[data-field="period"] button[aria-pressed="true"]:has-text("2nd")')
        quoted = field(pg, "period").get_by_role("button", name='Period: 3" \\')  # focus is kept after the redraw
        quoted.click()
        pg.wait_for_function("() => document.activeElement.getAttribute('aria-pressed') === 'true'"
                             " && document.activeElement.textContent.startsWith('3')")
        pg.get_by_label("New value of Team").fill("Red <b>foxes</b>")
        field(pg, "team").get_by_role("button", name="Set").click()
        pg.wait_for_selector('.board-text:has-text("Red <b>foxes</b>")')

        pg.get_by_label("New row of Menu: Dish").fill("Soup")
        pg.get_by_label("New row of Menu: Price").fill("4.50")
        field(pg, "menu").get_by_role("button", name="Add row").click()
        pg.wait_for_selector('.board-field[data-field="menu"] td:has-text("Soup")')
        pg.get_by_role("button", name="Import rows into Menu").click()
        pg.fill("#rows-text", "Dish;Price\nBread;1.00\nTea;2.00")
        assert pg.locator("#rows-go").is_disabled()
        pg.click("#rows-check")
        pg.wait_for_selector("#rows-preview td:has-text('Bread')")
        shot(pg, f"boards-import-{name}")
        fits(pg, size)
        assert pg.locator('.board-field[data-field="menu"] td:has-text("Bread")').count() == 0  # a preview only
        pg.select_option("#rows-mode", "append")
        pg.click("#rows-check")
        pg.wait_for_selector("#rows-preview td:has-text('Tea')")
        pg.click("#rows-go")
        pg.wait_for_selector('.board-field[data-field="menu"] td:has-text("Tea")')
        assert pg.locator('.board-field[data-field="menu"] tbody tr').count() == 3
        pg.get_by_role("button", name="Remove row 1 of Menu").click()
        pg.wait_for_selector('.board-field[data-field="menu"] td:has-text("Soup")', state="detached")
        assert pg.evaluate(UNLABELLED) == []
        shot(pg, f"boards-{name}")
        fits(pg, size)

        pg.get_by_role("button", name="Edit Match").click()
        pg.fill("#b-label", "Final")
        pg.click("#board-save")
        pg.wait_for_selector('article[data-key="boards/match"] h2:has-text("Final")')
        value(pg, "home", "1")  # editing keeps the values

        pg.goto(base + "sources")  # the generated source form still opens
        pg.locator("tr", has_text="boards").get_by_role("button", name="Edit").first.click()
        pg.wait_for_selector("#f-fields")
        shot(pg, f"boards-source-form-{name}")
        pg.goto(base + "boards")
        pg.get_by_role("button", name="Delete Final").click()
        pg.get_by_role("button", name="Delete", exact=True).click()
        pg.wait_for_selector("#board-empty")
        assert errors == []
        br.close()
