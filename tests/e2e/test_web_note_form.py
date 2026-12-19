"""The note widget's options as a form in the page editor (#201). At 1280x800 and 390x844."""

from __future__ import annotations

import json

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, base, open_editor  # noqa: F401 (fixture)

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
OPT = "#page-boxes input[aria-label='box options as JSON']"


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_note_form(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "note-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "problems")
            assert not pg.locator("#pe-note").is_visible()
            pg.select_option("#pe-widget", "note")
            assert pg.locator("#pe-note").is_visible()
            assert pg.locator("#pe-note-text").input_value() == "Your text here"
            pg.fill("#pe-note-text", "555 0100")
            pg.select_option("#pe-note-align", "center")
            pg.select_option("#pe-note-colour", "amber")
            pg.check("#pe-note-big")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o == {"text": "555 0100", "align": "center", "colour": "amber", "big": True}, o
            pg.uncheck("#pe-note-big")
            pg.select_option("#pe-note-align", "")
            assert json.loads(pg.locator(OPT).first.input_value()) == {"text": "555 0100", "colour": "amber"}
            shot(pg, "note-form-" + name)
            pg.click("#pe-undo")
            assert json.loads(pg.locator(OPT).first.input_value()).get("align") == "center"
            assert pg.locator("#pe-note-align").input_value() == "center"  # the form follows undo
            # an explicit default from the options field shows as the default choice, not as a blank select
            pg.click("#pe-adv > summary")
            pg.locator(OPT).first.fill(json.dumps({"text": "x", "align": "left", "valign": "top", "bold": True}))
            assert pg.locator("#pe-note-align").input_value() == ""
            assert pg.evaluate("document.getElementById('pe-note-align').selectedIndex") == 0
            assert pg.evaluate("document.getElementById('pe-note-valign').selectedIndex") == 0
            assert pg.locator("#pe-note-bold").is_checked()
            assert pg.locator("#pe-note-text").input_value() == "x"
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
