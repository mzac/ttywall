"""Page help panel and field info tips in a real browser at desktop and phone size."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_alerts import IDS, SIZES, login, no_overflow, srv  # noqa: F401
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, add_source, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_help_panel_and_tips(srv, size):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        ctx, pg = login(br, srv, size)
        for page in ("", "problems", "sources", "displays", "alerts", "settings", "about"):
            pg.goto(srv + page)
            assert pg.is_hidden("#help-panel")
            pg.keyboard.press("Tab")
            pg.focus("#help-toggle")
            pg.keyboard.press("Enter")
            assert pg.is_visible("#help-panel")
            assert pg.get_attribute("#help-toggle", "aria-expanded") == "true"
            assert pg.locator("#help-panel a[href]").count() >= 2
            pg.keyboard.press("Escape")
            assert pg.is_hidden("#help-panel")
        pg.goto(srv + "sources")
        pg.click("#help-toggle")
        shot(pg, f"help-panel-{size['width']}")
        pg.click("#help-close")
        add_source(pg, "homeassistant")
        pg.wait_for_selector("#f-url")
        tips = pg.locator("#source-form button.info")
        assert tips.count() >= 3
        first = tips.first
        tip = pg.locator("#" + first.get_attribute("aria-describedby"))
        assert tip.is_hidden()
        first.focus()
        assert tip.is_visible()
        pg.keyboard.press("Escape")
        assert tip.is_hidden() and pg.is_visible("#f-url")
        first.hover()
        assert tip.is_visible()
        pg.mouse.move(0, 0)
        first.click()
        assert tip.is_visible()
        shot(pg, f"field-tip-{size['width']}")
        pg.keyboard.press("Escape")
        assert tip.is_hidden()
        assert pg.evaluate(UNLABELLED) == []
        assert no_overflow(pg)
        ctx.close()
        br.close()
