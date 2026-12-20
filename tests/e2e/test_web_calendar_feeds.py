"""The calendar source's extra feeds (#523) in the generated form: `calendars` rows (name, colour, Busy only) and the
write-only `url2`.. address fields. At 1280x800 and 390x844."""

from __future__ import annotations

import os

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import _server
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture()
def base(tmp_path_factory):
    yield from _server(tmp_path_factory, [{"id": "cal", "type": "calendar", "name": "Work", "interval": "10m",
                                           "calendars": [{"name": "Home", "color": "green", "busy_only": True}]}])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_calendar_rows(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("tr[data-id=cal] button[data-act=edit]")
            pg.wait_for_selector("#f-calendars .row-entry")
            rows = pg.locator("#f-calendars .row-entry")
            assert rows.count() == 1
            assert rows.nth(0).locator("[data-col=name]").input_value() == "Home"
            names = [pg.locator("[data-secret]").nth(i).get_attribute("data-secret")
                     for i in range(pg.locator("[data-secret]").count())]
            assert names == ["url", "url2", "url3", "url4", "url5", "url6", "username", "password", "token"], names
            pg.click("#f-calendars .row-add")
            rows.nth(1).locator("[data-col=name]").fill("On call")
            pg.locator("#f-calendars").scroll_into_view_if_needed()
            shot(pg, f"calendar-feeds-{tag}")
            with pg.expect_navigation():
                pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("tr[data-id=cal]")
            doc = yaml.safe_load(pg.evaluate("fetch('/api/v1/config/export').then(r => r.text())"))
            cal = [x for x in doc["plugins"] if x["id"] == "cal"][0]
            assert [c.get("name") for c in cal["calendars"]] == ["Home", "On call"], cal
            assert cal["calendars"][0]["color"] == "green" and cal["calendars"][0]["busy_only"] is True
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
