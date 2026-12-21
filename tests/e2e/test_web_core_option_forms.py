"""The backups, timeline and sla widgets' options as forms in the page editor (#542). At 1280x800 and 390x844."""

from __future__ import annotations

import json

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, base, open_editor  # noqa: F401 (fixture)

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
OPT = "#page-boxes input[aria-label='box options as JSON']"


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_core_option_forms(base, size, name):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "core-forms-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "backups")
            assert pg.locator("#pe-opts-form").is_visible()
            pg.fill("#f-sources", "pbs1\nnas1")
            pg.fill("#f-warn_age", "30h")
            pg.select_option("#f-hide_ok", "true")
            pg.click("#pe-opts-form .row-add")
            pg.fill("#pe-opts-form input[data-col=match]", "vm-*")
            pg.fill("#pe-opts-form input[data-col=label]", "VMs")
            pg.fill("#pe-opts-form input[data-col=crit_age]", "2d")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o == {"sources": ["pbs1", "nas1"], "warn_age": "30h", "hide_ok": True,
                         "jobs": [{"match": "vm-*", "label": "VMs", "crit_age": "2d"}]}, o
            shot(pg, "backups-form-" + name)
            pg.select_option("#pe-widget", "timeline")
            pg.click("#pe-adv > summary")
            pg.locator(OPT).first.fill(json.dumps({"sources": ["a", {"source": "b", "label": "BEE"}], "hours": 12}))
            assert pg.locator("#f-hours").input_value() == "12"
            pg.fill("#f-hours", "48")
            pg.fill("#f-target", "99.5")
            pg.select_option("#f-uptime", "false")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o == {"sources": ["a", {"source": "b", "label": "BEE"}], "hours": 48, "uptime": False, "target": 99.5}, o
            assert pg.locator("#f-sources").input_value() == 'a\n{"source":"b","label":"BEE"}'
            pg.select_option("#f-objects", "true")
            pg.select_option("#f-annotations", "true")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o["objects"] is True and o["annotations"] is True, o
            shot(pg, "timeline-form-" + name)
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
