"""Issue #540: the new options of the hazards, weather and jira source forms in a real browser at 1280x800 and
390x844: typed, saved and shown again."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import base  # noqa: F401 - the server fixture
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

FORMS = {
    "hazards": ({"gdacs_radius_km": "2000"}, {"gdacs": "true", "warn_gdacs_level": "orange"}, {}),
    "weather": ({"warn_temp_above": "30", "warn_rain": "12.5", "nws_events": "*Flood*\nTornado Warning"},
                {"alerts": "nws"}, {"location": "0,0"}),
    "jira": ({"url": "https://jira.example.com", "queues": "ops | | project = OPS", "email": "wall@example.com",
              "token_expires": "2027-06-30"}, {"group_by": "component"}, {"token": "tok-not-shown"}),
}


@pytest.mark.parametrize("kind", FORMS)
@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_form(base, size, kind, request):  # noqa: F811
    fills, selects, secrets = FORMS[kind]
    sid = f"f540-{kind}-{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            _ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("#new-source")
            pg.fill(".sp-search", kind)
            pg.click(f".sp-tile[data-type={kind}]")
            pg.wait_for_selector(".modal [id=src-id]")
            pg.fill("#src-id", sid)
            pg.eval_on_selector_all(".modal details", "els => els.forEach(e => e.open = true)")
            for name, value in fills.items():
                pg.fill(f"#f-{name}", value)
            for name, value in selects.items():
                pg.select_option(f"#f-{name}", value)
            for name, value in secrets.items():
                pg.fill(f"[data-secret={name}]", value)
            pg.locator(f"#f-{list(fills)[0]}").scroll_into_view_if_needed()
            shot(pg, f"{kind}-form-{size['width']}")
            pg.click("#source-form button[type=submit]")
            pg.wait_for_selector(".modal", state="detached")
            cfg = pg.evaluate(f"fetch('/api/v1/plugins/{sid}').then(r => r.json())")["config"]
            for name, value in {**fills, **selects}.items():
                assert name in cfg, (name, cfg)
            pg.goto(base)
            pg.goto(base + f"sources#edit={sid}")
            pg.wait_for_selector("#source-form")
            for name, value in {**fills, **selects}.items():
                assert pg.input_value(f"#f-{name}") == value
            assert not pg.errors, pg.errors
        finally:
            br.close()
