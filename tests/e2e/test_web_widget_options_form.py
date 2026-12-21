"""Widget options as a generated form in the page editor (#72). At 1280x800 and 390x844."""

from __future__ import annotations

import json

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, base, open_editor  # noqa: F401 (fixture)

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
OPT = "#page-boxes input[aria-label='box options as JSON']"


def opts(pg):
    v = pg.locator(OPT).first.input_value()
    return json.loads(v) if v.strip() else {}


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_widget_options_form(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "wopts-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "problems")
            assert pg.locator("#pe-opts").is_visible()
            assert pg.locator("#pe-opts-form").is_visible() and not pg.locator("#pe-opts-text").is_visible()
            pg.select_option("#f-columns", "2")
            assert opts(pg) == {"columns": 2}
            pg.select_option("#f-group", "off")
            assert opts(pg) == {"columns": 2, "group": "off"}
            shot(pg, "widget-options-form-" + name)
            pg.select_option("#f-group", "")
            assert opts(pg) == {"columns": 2}
            pg.click("#pe-undo")
            assert pg.locator("#f-group").input_value() == "off"  # the form follows undo
            # the JSON fallback: edits in the text land in the box, the form shows them when switched back
            pg.check("#pe-opts-json")
            assert pg.locator("#pe-opts-text").is_visible() and not pg.locator("#pe-opts-form").is_visible()
            pg.fill("#pe-opts-text", json.dumps({"columns": 1, "collapse": "auto", "x": 1}))
            assert opts(pg) == {"columns": 1, "collapse": "auto", "x": 1}
            pg.uncheck("#pe-opts-json")
            assert pg.locator("#f-columns").input_value() == "1"
            assert "x" in pg.locator("#pe-opts-form").inner_text()
            pg.select_option("#f-columns", "2")
            assert opts(pg) == {"columns": 2, "collapse": "auto", "x": 1}  # other keys are kept
            # a stored value the form does not offer is shown and kept, not dropped by the next edit
            pg.check("#pe-opts-json")
            pg.fill("#pe-opts-text", json.dumps({"columns": 3}))
            pg.uncheck("#pe-opts-json")
            assert pg.locator("#f-columns").input_value() == "3"
            pg.select_option("#f-group", "auto")
            assert opts(pg) == {"columns": 3, "group": "auto"}
            # a source widget's schema (the shared problems widget of every source, here the built-in self source)
            sw = pg.evaluate("() => [...document.querySelectorAll('#pe-widget option')].map(o => o.value)"
                             ".find(v => v.endsWith('.problems'))")
            assert sw, "no <source>.problems widget offered"
            pg.check("#pe-opts-json")
            pg.fill("#pe-opts-text", "{}")
            pg.uncheck("#pe-opts-json")
            pg.select_option("#pe-widget", sw)
            assert pg.locator("#pe-opts-form").is_visible()
            pg.fill("#f-max", "5")
            pg.locator("#f-max").dispatch_event("change")
            assert opts(pg) == {"max": 5}
            # a widget with its own form has no generic one
            pg.select_option("#pe-widget", "note")
            assert not pg.locator("#pe-opts").is_visible()
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
