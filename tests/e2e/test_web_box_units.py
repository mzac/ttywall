"""The display units of a weather box in the page editor's options form (#587). At 1280x800 and 390x844."""

from __future__ import annotations

import json
import os

import pytest

from tests.e2e.test_web_graph_form import OPT, base  # noqa: F401  (the fixture)
from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, open_editor

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_units_of_a_weather_box(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "units-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "thermometer")
            assert pg.locator("#pe-opts").is_visible()
            assert pg.locator("#f-wind_unit").count() == 0          # a thermometer has no wind
            pg.select_option("#f-units", "imperial")
            pg.select_option("#f-temperature_unit", "c")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o == {"units": "imperial", "temperature_unit": "c"}, o
            pg.locator("#pe-opts").scroll_into_view_if_needed()
            shot(pg, "box-units-" + name)
            d = os.environ.get("TTYWALL_E2E_SCREENS")
            if d:
                pg.screenshot(path=os.path.join(d, "box-units-form-" + name + ".png"))
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
