"""The template widget's options as a form with a live preview in the page editor (#410). At 1280x800 and 390x844."""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import expect

from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, base, open_editor  # noqa: F401 (fixture)

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
OPT = "#page-boxes input[aria-label='box options as JSON']"


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_template_form(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "template-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "problems")
            assert not pg.locator("#pe-tpl").is_visible()
            pg.select_option("#pe-widget", "template")
            assert pg.locator("#pe-tpl").is_visible() and not pg.locator("#pe-note").is_visible()
            assert "critical" in pg.locator("#pe-tpl-text").input_value()
            expect(pg.locator("#pe-tpl-out")).to_contain_text("critical")
            pg.fill("#pe-tpl-text", "a {{ 1 + 2 }} b {{ 1 / 0 }}")
            pg.select_option("#pe-tpl-colour", "amber")
            pg.select_option("#pe-tpl-border", "severity")
            expect(pg.locator("#pe-tpl-out")).to_contain_text("a 3 b")
            expect(pg.locator("#pe-tpl-errs li").first).to_be_visible()
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o["text"] == "a {{ 1 + 2 }} b {{ 1 / 0 }}" and o["colour"] == "amber" and o["border"] == "severity", o
            pg.fill("#pe-tpl-text", "x {{ 1 + }}")
            expect(pg.locator("#pe-tpl-errs li").first).to_be_visible()
            expect(pg.locator("#pe-tpl-errs")).to_contain_text("too early")
            pg.click("#page-apply")  # a placeholder that does not parse: the save is refused, the text is marked
            expect(pg.locator("#pe-tpl-text")).to_have_attribute("aria-invalid", "true")
            expect(pg.locator("#form-error")).to_contain_text("box 1 (template)")
            shot(pg, "template-form-" + name)
            assert [e for e in pg.errors if "422" not in e] == [], pg.errors  # the refused save is the only one
            ctx.close()
        finally:
            br.close()
