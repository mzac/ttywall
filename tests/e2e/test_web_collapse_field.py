"""The box option ``collapse`` (#161) as a field in the page editor (#217): shown for problems and source
widgets, written into the options JSON, hidden for widgets it does not apply to. At 1280x800 and 390x844."""

from __future__ import annotations

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, base, open_editor  # noqa: F401 (fixture)

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_collapse_field(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "collapse-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "problems")
            assert pg.locator("#pe-collapse").is_visible()
            pg.select_option("#pe-collapse", "auto")
            assert pg.locator("#page-boxes input[aria-label='box options as JSON']").first.input_value() == '{"collapse":"auto"}'
            shot(pg, "collapse-field-" + name)
            pg.select_option("#pe-collapse", "off")
            assert pg.locator("#page-boxes input[aria-label='box options as JSON']").first.input_value() == ""
            pg.select_option("#pe-widget", "note")
            assert not pg.locator("#pe-collapse").is_visible()
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
