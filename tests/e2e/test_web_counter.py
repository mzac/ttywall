"""Order counters in a real browser (#818): add one on the Boards page, operate it with the large buttons, make its
page in the page editor. 1280x800 and 390x844. Synthetic data. Skipped when /usr/bin/chromium or Playwright is
missing."""
from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_boards import PW, SIZES, base, fits  # noqa: F401 (the fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("name", list(SIZES))
def test_counter(base, name):  # noqa: F811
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
        pg.click("#board-add")
        pg.fill("#b-label", "Counter")
        pg.select_option("#b-kind", "counter")
        assert pg.is_hidden("#b-add-field") and pg.is_hidden("#b-sport")
        pg.click("#board-save")
        pg.wait_for_selector("article.board .counter")

        for _ in range(3):
            pg.get_by_role("button", name="New order").click()
        pg.wait_for_selector("button[aria-label='Number 3: ready']")
        pg.fill("[aria-label='Order number']", "47")
        pg.press("[aria-label='Order number']", "Enter")
        pg.get_by_role("button", name="Number 47: ready").click()
        pg.get_by_role("button", name="Number 1: ready").click()
        pg.wait_for_selector("button[aria-label='Number 1: collected']")
        pg.get_by_role("button", name="Number 47: collected").click()
        pg.wait_for_selector("button[aria-label='Number 47: collected']", state="detached")
        pg.get_by_role("button", name="Undo the last change of Counter").click()
        pg.wait_for_selector("button[aria-label='Number 47: collected']")
        pg.click("summary:has-text('Specials, opening hours and corrections')")
        pg.fill("[aria-label='New row of Specials: Name']", "Pumpkin soup")
        pg.fill("[aria-label='New row of Specials: Price']", "4.80")
        pg.press("[aria-label='New row of Specials: Price']", "Enter")
        pg.wait_for_selector("td:has-text('Pumpkin soup')")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"counter-boards-{name}")

        pg.goto(base + "pages")
        pg.click("#page-new")
        pg.click("#page-newcounter")
        pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
        assert pg.input_value("#page-kind") == "counter" and pg.is_hidden("#pe-selgroup")
        pg.fill("#page-id", "now-serving")
        pg.fill("[aria-label='heading']", "Mill Lane Bakery")
        pg.press("[aria-label='heading']", "Tab")
        pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Pumpkin')")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"counter-editor-{name}")
        pg.click("#page-form button[type=submit]")
        pg.wait_for_selector(".modal.modal-editor", state="hidden")
        assert not errors, errors
        br.close()
