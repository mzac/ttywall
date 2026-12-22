"""Issue #540 (weather): the alert options in the generated source form, in a real browser at 1280x800 and 390x844."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import base  # noqa: F401 - the server fixture
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_weather_alert_fields(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    sid = "wx-" + tag
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("#new-source")
            pg.fill(".sp-search", "meteoalarm")
            pg.click(".sp-tile[data-type=weather]")
            pg.wait_for_selector(".modal [id=src-id]")
            pg.fill("#src-id", sid)
            pg.fill("[data-secret=location]", "0,0")
            pg.fill("[data-secret=alert_area]", "XX001")
            for field in ("url", "meteoalarm_url"):  # nothing real is asked
                pg.fill(f"#f-{field}", "http://127.0.0.1:9")
            pg.select_option("#f-alerts", "meteoalarm")
            # the country is required with MeteoAlarm
            pg.click("#source-form button[type=submit]")
            pg.wait_for_function("() => document.querySelector('#source-form').innerText.includes('choose the country')")
            pg.errors.clear()  # the 422 above is the refusal under test
            pg.select_option("#f-alert_country", "austria")
            pg.locator("#f-alert_country").scroll_into_view_if_needed()
            shot(pg, f"weather-alerts-form-{tag}")
            pg.click("#source-form button[type=submit]")
            pg.wait_for_selector(".modal", state="detached")
            cfg = pg.evaluate(f"fetch('/api/v1/plugins/{sid}').then(r => r.json())")
            assert (cfg["config"]["alerts"], cfg["config"]["alert_country"]) == ("meteoalarm", "austria")
            assert "XX001" not in str(cfg)
            assert not pg.errors
        finally:
            br.close()
