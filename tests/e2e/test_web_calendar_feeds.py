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
            assert names == ["url", "username", "password", "token"], names  # the extra addresses sit in their rows (#567)
            assert rows.nth(0).locator("input[type=password]").count() == 1
            pg.click("#f-calendars .row-add")
            rows.nth(1).locator("[data-col=name]").fill("On call")
            rows.nth(1).locator("input[type=password]").fill("https://example.com/oncall.ics")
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


@pytest.fixture()
def base2(tmp_path_factory):
    yield from _server(tmp_path_factory, [{"id": "cal", "type": "calendar", "name": "Work",
                                           "calendars": [{"name": "Home"}, {"name": "On call"}]}])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_address_follows_its_row(base2, size, request):
    """Only the 1st extra calendar has a stored address; moving that row down moves the address with it (#567)."""
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base2, size)
            pg.goto(base2 + "sources")
            pg.evaluate("""fetch('/api/v1/plugins/cal/secrets/url2', {method: 'PUT', headers: {'Content-Type': 'application/json',
                'X-CSRF-Token': document.querySelector('meta[name=csrf-token]') ? document.querySelector('meta[name=csrf-token]').content : ''},
                body: JSON.stringify({value: 'https://example.com/home.ics'})}).then(r => r.status)""")
            pg.reload()
            pg.click("tr[data-id=cal] button[data-act=edit]")
            rows = pg.locator("#f-calendars .row-entry")
            rows.nth(1).locator("[data-col=name]").wait_for()
            assert rows.nth(0).locator("input[type=password]").get_attribute("placeholder") == "********"
            assert rows.nth(1).locator("input[type=password]").get_attribute("placeholder") == ""
            pg.click("#f-calendars .row-down >> nth=0")
            assert rows.nth(0).locator("[data-col=name]").input_value() == "On call"
            assert rows.nth(0).locator("input[type=password]").get_attribute("placeholder") == ""
            assert rows.nth(1).locator("input[type=password]").get_attribute("placeholder") == "********"
            pg.locator("#f-calendars").scroll_into_view_if_needed()
            shot(pg, f"calendar-feeds-moved-{tag}")
            with pg.expect_navigation():
                pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("tr[data-id=cal]")
            have = pg.evaluate("fetch('/api/v1/plugins/cal').then(r => r.json()).then(d => d.secrets.map(s => s.name))")
            assert have == ["url3"], have
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
