"""An array of objects in the generated source form (#393): statuspage pages as name + URL rows with add, remove and
reorder, saved as objects. At 1280x800 and 390x844."""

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
    yield from _server(tmp_path_factory, [{"id": "sp", "type": "statuspage",
                                           "pages": ["Alpha | https://status.example.com", "https://status.example.net"]}])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_rows(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("tr[data-id=sp] button[data-act=edit]")
            pg.wait_for_selector("#f-pages .row-entry")
            rows = pg.locator("#f-pages .row-entry")
            assert rows.count() == 2
            assert rows.nth(0).locator("[data-col=name]").input_value() == "Alpha"
            assert rows.nth(1).locator("[data-col=name]").input_value() == ""
            assert rows.nth(1).locator("[data-col=url]").input_value() == "https://status.example.net"
            pg.click("#f-pages .row-add")
            last = pg.locator("#f-pages .row-entry").nth(2)
            last.locator("[data-col=name]").fill("Gamma")
            last.locator("[data-col=url]").fill("https://status.example.org")
            pg.locator("#f-pages .row-entry").nth(2).locator(".row-up").click()   # Gamma above the second
            pg.locator("#f-pages .row-entry").nth(0).locator(".row-remove").click()  # drop Alpha
            pg.locator("#f-pages").scroll_into_view_if_needed()
            shot(pg, f"object-rows-{tag}")
            with pg.expect_navigation():
                pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("tr[data-id=sp]")
            doc = yaml.safe_load(pg.evaluate("fetch('/api/v1/config/export').then(r => r.text())"))
            sp = [x for x in doc["plugins"] if x["id"] == "sp"][0]
            assert sp["pages"] == [{"name": "Gamma", "url": "https://status.example.org"},
                                   {"url": "https://status.example.net"}], sp
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.fixture()
def tbase(tmp_path_factory):
    yield from _server(tmp_path_factory, [{"id": "tm", "type": "timer",
                                           "timers": [{"id": "tea", "kind": "timer", "duration": "25m"}]}])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_rows_mixed_types(tbase, size, request):
    """A column that takes a number or text (timer duration: 90 or 25m) is a text input: text survives, digits save
    as a number; enum columns save the listed value."""
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, tbase, size)
            pg.goto(tbase + "sources")
            pg.click("tr[data-id=tm] button[data-act=edit]")
            pg.wait_for_selector("#f-timers .row-entry")
            first = pg.locator("#f-timers .row-entry").nth(0)
            dur = first.locator("[data-col=duration]")
            assert dur.get_attribute("type") == "text" and dur.input_value() == "25m"
            pg.click("#f-timers .row-add")
            last = pg.locator("#f-timers .row-entry").nth(1)
            last.locator("[data-col=id]").fill("egg")
            last.locator("[data-col=kind]").select_option("timer")
            last.locator("[data-col=duration]").fill("90")
            last.locator("[data-col=seconds]").select_option("false")
            pg.locator("#f-timers").scroll_into_view_if_needed()
            shot(pg, f"object-rows-timer-{tag}")
            with pg.expect_navigation():
                pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("tr[data-id=tm]")
            doc = yaml.safe_load(pg.evaluate("fetch('/api/v1/config/export').then(r => r.text())"))
            tm = [x for x in doc["plugins"] if x["id"] == "tm"][0]
            assert tm["timers"] == [{"id": "tea", "kind": "timer", "duration": "25m"},
                                    {"id": "egg", "kind": "timer", "duration": 90, "seconds": False}], tm
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
