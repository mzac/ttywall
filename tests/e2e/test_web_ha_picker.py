"""Sources > Home Assistant: the entity, label and weather pickers read the (unsaved) source through the choices
endpoint (issue #50). A fake Home Assistant runs on a thread of the test; the server is the real one of the m10 module."""

from __future__ import annotations

import asyncio
import threading

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, NEW_PW, server, shot  # noqa: F401 - the server fixture
from tests.plugins.fakes.ha import FakeHA

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

TOKEN = "e2e-ha-picker-token-8844"


@pytest.fixture
def fake_ha():
    loop = asyncio.new_event_loop()
    ha = FakeHA(token=TOKEN)
    ready = threading.Event()
    box: dict = {}

    def run() -> None:
        asyncio.set_event_loop(loop)
        box["url"] = loop.run_until_complete(ha.start())
        ready.set()
        loop.run_forever()

    th = threading.Thread(target=run, daemon=True)
    th.start()
    assert ready.wait(10)
    yield ha, box["url"]
    asyncio.run_coroutine_threadsafe(ha.stop(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    th.join(5)


def _login(pg, base: str) -> None:
    for pw in (NEW_PW, "admin"):
        pg.goto(base + "login")
        pg.fill("#username", "admin"); pg.fill("#password", pw)
        pg.click("button[type=submit]")
        pg.wait_for_load_state("networkidle")
        if "/login" not in pg.url:
            break
    if pg.url.endswith("/password"):
        pg.fill("#current", "admin"); pg.fill("#new", NEW_PW); pg.fill("#again", NEW_PW)
        pg.click("button[type=submit]")
        pg.wait_for_url(base)


def test_pick_entities_labels_and_weather(server, fake_ha):
    ha, url = fake_ha
    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = br.new_context(viewport={"width": 1280, "height": 900}).new_page()
            _login(pg, base)
            pg.goto(base + "sources")
            pg.select_option("#new-type", "homeassistant"); pg.click("#new-source")
            pg.wait_for_selector("#f-entities")
            pg.fill("#src-id", "hapick")
            pg.fill("#f-url", url)
            pg.fill("#f-entities", "sensor.*_leftover")  # a saved glob: stays visible and kept
            # before a token is typed the list cannot be read: a clear error, the form stays
            pg.fill("input[data-secret=token]", "wrong-token-1234")
            pg.click("button[data-choices=entities]")
            pg.wait_for_selector("#form-error:not(:empty)")
            assert "wrong-token-1234" not in pg.content()
            pg.fill("input[data-secret=token]", TOKEN)
            pg.click("button[data-choices=entities]")
            pg.wait_for_selector(".pick-list input[value='sensor.office_temperature']")
            row = pg.locator(".pick-row", has=pg.locator("input[value='sensor.office_temperature']"))
            assert "21.46" in row.inner_text() and "sensor.office_temperature" in row.inner_text()
            assert pg.locator(".pick-list input[value='sensor.*_leftover']").is_checked()  # unknown saved value kept
            shot(pg, "ha-picker-entities")
            # filters: domain and search
            pg.select_option("select[data-facet=domain]", "weather")
            assert pg.locator(".pick-list input[type=checkbox]").count() == 1
            pg.select_option("select[data-facet=domain]", "")
            pg.fill(".pick-search", "humidity")
            pg.check(".pick-list input[value='sensor.office_humidity']")
            pg.fill(".pick-search", "")
            pg.select_option("select[data-facet=area]", "Office")
            pg.check(".pick-list input[value='sensor.office_temperature']")
            pg.click(".pick-apply")
            pg.wait_for_selector(".pick-list", state="detached")
            lines = pg.input_value("#f-entities").split("\n")
            assert lines == ["sensor.*_leftover", "sensor.office_humidity", "sensor.office_temperature"]
            # one value: the weather entity (only weather.* offered), then a label
            pg.click("button[data-choices=weather]")
            pg.wait_for_selector(".pick-list input[type=radio]")
            assert pg.locator(".pick-list input[type=radio]").count() == 1
            pg.check(".pick-list input[value='weather.home']")
            pg.click(".pick-apply")
            assert pg.input_value("#f-weather_entity") == "weather.home"
            pg.click("button[data-choices=labels][data-for=f-alert_label]")
            pg.wait_for_selector(".pick-list input[value='ttywall-alert']")
            pg.check(".pick-list input[value='ttywall-alert']")
            pg.click(".pick-apply")
            assert pg.input_value("#f-alert_label") == "ttywall-alert"
            with pg.expect_navigation():
                pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("tr[data-id=hapick]")
            assert TOKEN not in pg.content()
            pg.click("tr[data-id=hapick] button[data-act=edit]")
            pg.wait_for_selector("#f-entities")
            assert pg.input_value("#f-entities").split("\n")[1] == "sensor.office_humidity"
            # a phone: the stored token is used (no typed one), the picker fits the width
            pg.set_viewport_size({"width": 390, "height": 844})
            pg.click("button[data-choices=entities]")
            pg.wait_for_selector(".pick-list input[value='sensor.office_humidity']:checked")
            assert pg.evaluate("document.querySelector('.modal-backdrop:last-of-type').scrollWidth <= window.innerWidth")
            shot(pg, "ha-picker-phone")
            assert ha.violations == []
        finally:
            br.close()
