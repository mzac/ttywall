"""Scoreboards in a real browser (#813): add one on the Boards page, operate it with the large buttons, make its page in
the page editor. 1280x800 and 390x844. Invented teams. Skipped when /usr/bin/chromium or Playwright is missing."""
from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_boards import PW, SIZES, base, fits  # noqa: F401 (the fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("name", list(SIZES))
def test_scoreboard(base, name):  # noqa: F811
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
        pg.fill("#b-label", "Court 1")
        pg.select_option("#b-kind", "scoreboard")
        assert pg.is_hidden("#b-add-field") and pg.is_visible("#b-sport")
        pg.select_option("#b-sport", "basketball")
        pg.click("#board-save")
        pg.wait_for_selector("article.board .score")

        pg.get_by_role("button", name="Home: add 3").click()
        pg.get_by_role("button", name="Guests: add 2").click()
        pg.wait_for_function("() => document.querySelector('[aria-label=\"Home score\"]').textContent === '3'")
        pg.get_by_role("button", name="Home: foul").click()
        pg.get_by_role("button", name="Start the clock").click()
        pg.wait_for_function("() => document.querySelector('.score-clock').textContent.endsWith('running')")
        pg.wait_for_function("() => document.querySelector('.score-clock').textContent.startsWith('09:5')")
        pg.get_by_role("button", name="Stop the clock").click()
        pg.wait_for_function("() => document.querySelector('.score-clock').textContent.endsWith('stopped')")
        pg.get_by_role("button", name="Next quarter").click()
        pg.wait_for_function("() => document.querySelector('.score-mid h3').textContent === 'Quarter 2'")
        pg.get_by_role("button", name="Undo the last change of Court 1").click()
        pg.wait_for_function("() => document.querySelector('.score-mid h3').textContent === 'Quarter 1'")
        pg.click("summary:has-text('Names, colours and corrections')")
        pg.fill("[aria-label='New value of Home name']", "Riverside")
        pg.press("[aria-label='New value of Home name']", "Enter")
        pg.wait_for_selector("[aria-label='Riverside score']")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"scoreboard-boards-{name}")

        pg.goto(base + "pages")
        pg.click("#page-new")
        pg.click("#page-newscoreboard")
        pg.wait_for_selector(".modal.modal-editor #pe-boardform [aria-label='page source']")
        assert pg.input_value("#page-kind") == "scoreboard" and pg.is_hidden("#pe-selgroup")
        pg.fill("#page-id", "match")
        pg.fill("[aria-label='heading']", "Sports Hall")
        pg.press("[aria-label='heading']", "Tab")
        pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Riverside')")
        assert pg.evaluate(UNLABELLED) == []
        fits(pg, size)
        shot(pg, f"scoreboard-editor-{name}")
        pg.click("#page-form button[type=submit]")
        pg.wait_for_selector(".modal.modal-editor", state="hidden")
        assert not errors, errors
        br.close()
