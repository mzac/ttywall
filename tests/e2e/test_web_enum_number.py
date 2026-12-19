"""A numeric enum option (mqtt_topic's qos, #258) is a select in the source form and is saved as a number, not as
the select's text: the schema would refuse "1". At 1280x800 and 390x844."""

from __future__ import annotations

import os

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import _server
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    yield from _server(tmp_path_factory, [{"id": "mq", "type": "mqtt_topic", "host": "192.0.2.5", "topics": ["a/b"]}])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_numeric_enum_saved_as_number(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("tr[data-id=mq] button[data-act=edit]")
            pg.wait_for_selector("#f-qos")
            assert pg.evaluate("document.querySelector('#f-qos').tagName") == "SELECT"
            pg.select_option("#f-qos", "1")
            pg.locator("#f-qos").scroll_into_view_if_needed()
            shot(pg, f"enum-number-{tag}")
            with pg.expect_navigation():
                pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("tr[data-id=mq]")
            doc = yaml.safe_load(pg.evaluate("fetch('/api/v1/config/export').then(r => r.text())"))
            mq = [x for x in doc["plugins"] if x["id"] == "mq"][0]
            assert mq["qos"] == 1, mq     # a number: the schema would refuse "1"
            pg.click("tr[data-id=mq] button[data-act=edit]")
            pg.wait_for_selector("#f-qos")
            assert pg.input_value("#f-qos") == "1"
            pg.select_option("#f-qos", "")   # back to the default: the key is dropped
            with pg.expect_navigation():
                pg.click("#source-form button[type=submit]")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
