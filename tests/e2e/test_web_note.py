"""The core ``note`` widget (#131) in the page editor: it is in the widget list, a new note box starts with a text,
the preview shows it, and the page saves. At 1280x800 and 390x844.

Skipped when /usr/bin/chromium or Playwright is missing."""

from __future__ import annotations

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, base, open_editor  # noqa: F401 (fixture)

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_note_box_in_the_editor(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "note-" + name)
            assert pg.locator("#pe-newwidget option[value=note]").count() == 1
            pg.locator("#pe-overlay .pe-b").first.focus()
            pg.keyboard.press("Alt+Shift+ArrowLeft")  # the new page's one box fills the grid: make room
            pg.select_option("#pe-newwidget", "note")
            pg.click("#box-add")
            pg.wait_for_function("() => document.querySelectorAll('#pe-overlay .pe-b').length == 2")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Your text here')")
            shot(pg, "note-editor-" + name)
            # switching the first box to note also gives it a text, so the page stays valid
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "note")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.split('Your text here').length > 2")
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(f"#pages tbody tr:has-text('note-{name}')")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
