"""Issue #103: the source form says visibly that a public aircraft feed gets the (rounded) position, only while one is
chosen (form keyword ``x-ttywall.notice``)."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import base  # noqa: F401 - the server fixture
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_public_feed_notice(base, size, request):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            _ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("#new-source")
            pg.fill(".sp-search", "adsb")
            pg.click(".sp-tile[data-type=adsb]")
            pg.wait_for_selector("#f-input")
            notice = pg.locator(".modal p", has_text="A public feed is a third party")
            assert not notice.is_visible()
            for value, seen in (("adsb_fi", True), ("sbs", False), ("adsb_lol", True)):
                pg.select_option("#f-input", value)
                assert notice.is_visible() is seen, value
            shot(pg, f"adsb-notice-{request.node.callspec.id}")
            assert not pg.errors
        finally:
            br.close()
