"""The strip widget's options as a form in the page editor (#270). At 1280x800 and 390x844."""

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
def test_strip_form(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "strip-" + name)
            pg.select_option("#pe-pick", "0")
            assert not pg.locator("#pe-strip").is_visible()
            pg.select_option("#pe-widget", "strip")
            assert pg.locator("#pe-strip").is_visible()
            assert pg.locator("#pe-strip-all").is_checked()
            src = "#pe-strip-srcs input[data-sid='clk']"
            assert pg.locator(src).is_checked() and pg.locator(src).is_disabled()
            pg.check("#pe-strip-hideok")
            pg.check("#pe-strip-compact")
            assert opts(pg) == {"hide_ok": True, "compact": True}
            pg.uncheck("#pe-strip-all")
            assert opts(pg)["sources"] == ["clk"]
            assert pg.locator(src).is_enabled()
            pg.uncheck(src)
            assert opts(pg)["sources"] == []
            pg.check(src)
            assert opts(pg)["sources"] == ["clk"]
            # order and labels (#377)
            pg.fill("#pe-strip-order input[aria-label='label of clk on the strip']", "TIME")
            pg.press("#pe-strip-order input[aria-label='label of clk on the strip']", "Tab")
            assert opts(pg)["sources"] == [{"source": "clk", "label": "TIME"}]
            pg.fill("#pe-strip-order input[aria-label='label of clk on the strip']", "")
            pg.press("#pe-strip-order input[aria-label='label of clk on the strip']", "Tab")
            assert opts(pg)["sources"] == ["clk"]
            assert pg.locator("#pe-strip-order button[aria-label='move clk up']").is_disabled()
            shot(pg, "strip-form-" + name)
            pg.uncheck("#pe-strip-compact")
            assert opts(pg) == {"hide_ok": True, "sources": ["clk"]}
            pg.click("#pe-undo")
            assert pg.locator("#pe-strip-compact").is_checked()  # the form follows undo
            # labels set in the JSON are kept when another source is ticked off; a missing one is listed
            pg.click("#pe-adv > summary")
            pg.locator(OPT).first.fill(json.dumps({"sources": [{"source": "clk", "label": "TIME"}, "gone"]}))
            assert pg.locator("#pe-strip-srcs").inner_text().count("missing") == 1
            pg.click("#pe-strip-srcs input[data-sid='gone']")  # a missing source leaves the list once unticked
            assert opts(pg) == {"sources": [{"source": "clk", "label": "TIME"}]}
            pg.locator(OPT).first.fill(json.dumps({"sources": ["gone", "clk"]}))
            pg.click("#pe-strip-order button[aria-label='move clk up']")
            assert opts(pg)["sources"] == ["clk", "gone"]
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
