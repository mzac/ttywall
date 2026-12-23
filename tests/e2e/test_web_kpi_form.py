"""#11: the KPI strip form of the dashboard editor (pick, order, thresholds, live preview), at 1280x800 and 390x844."""

from __future__ import annotations

import os
import time

import pytest

from tests.e2e.test_web_custom_keys import (CHROMIUM, SIZES, UNLABELLED, _login, server, shot,
                                            sync_playwright)  # noqa: F401  (server is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")


def _cell(pg, i):
    return pg.locator("#dash-kpi-cells .kpi-cell").nth(i)


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_kpi_form(server, size):
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base + "displays#dashboards")
            pg.click("#dash-new")
            dash = f"kpi{tag}"
            pg.fill("#dash-id", dash)
            pg.select_option("#dash-addpage", "main"); pg.click("#dash-addbtn")
            pg.click("#dash-kpi-add")
            c = _cell(pg, 0)
            c.locator("[data-kpi=source]").select_option("demo")
            c.locator("[data-kpi=kind]").select_option("item")
            # the key field suggests what the source publishes now
            pg.wait_for_selector("#dash-kpi-keys-0 option[value='demo/disk']", state="attached")
            c.locator("[data-kpi=key]").fill("demo/disk")
            c.locator("[data-kpi=label]").fill("disk")
            pg.wait_for_selector("#dash-kpi-preview:has-text('DISK')")
            pg.click("#dash-kpi-add")
            pg.wait_for_selector("#dash-kpi-info:has-text('1 cell is not complete')")
            c = _cell(pg, 1)
            c.locator("[data-kpi=source]").select_option("demo")
            c.locator("[data-kpi=key]").fill("nothing/here")
            c.locator("[data-kpi=label]").fill("load")
            c.locator("[data-kpi=unit]").fill("%")
            c.locator("[data-kpi=warn]").fill("50")
            c.locator("[data-kpi=crit]").fill("90")
            pg.wait_for_selector("#dash-kpi-preview:has-text('LOAD')")
            c.locator("button:has-text('Up')").click()
            assert _cell(pg, 0).locator("[data-kpi=label]").input_value() == "load"
            for _ in range(50):  # (the page's CSP forbids wait_for_function with a string)
                t = pg.inner_text("#dash-kpi-preview")
                if "LOAD" in t and t.find("LOAD") < t.find("DISK"):
                    break
                time.sleep(0.1)
            assert t.find("LOAD") < t.find("DISK"), t
            pg.locator("#dash-kpi").scroll_into_view_if_needed()
            shot(pg, f"kpi-form-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert pg.evaluate("(() => { const f = document.querySelector('#dash-form'); "
                               "return f.scrollWidth <= f.clientWidth + 1; })()")
            with pg.expect_navigation():
                pg.click("#dash-form button[type=submit]")
            got = pg.evaluate("fetch('/api/v1/dashboards').then(r => r.json())")
            kpi = next(o["doc"] for o in got["dashboards"] if o["id"] == dash)["kpi"]
            assert kpi == [
                {"source": "demo", "fact": "nothing/here", "label": "load", "unit": "%",
                 "thresholds": {"warn": 50, "crit": 90}},
                {"source": "demo", "item": "demo/disk", "label": "disk"}]
            # open again: the cells are there; remove them all and the strip goes
            pg.goto(base + "displays#dashboards"); pg.reload()
            pg.locator("#dashboards tbody tr", has_text=dash).locator("button:has-text('Edit')").click()
            assert pg.locator("#dash-kpi-cells .kpi-cell").count() == 2
            assert _cell(pg, 0).locator("[data-kpi=crit]").input_value() == "90"
            for _ in range(6):
                pg.click("#dash-kpi-add")
            assert pg.is_disabled("#dash-kpi-add")  # eight at most
            pg.click("#dash-form button[type=submit]")  # an empty cell is refused in the browser
            pg.wait_for_selector("#form-error:has-text('KPI cell 3')")
            while pg.locator("#dash-kpi-cells .kpi-cell").count():
                _cell(pg, 0).locator("button:has-text('Remove')").click()
            pg.wait_for_selector("#dash-kpi-info:has-text('No cells')")
            with pg.expect_navigation():
                pg.click("#dash-form button[type=submit]")
            got = pg.evaluate("fetch('/api/v1/dashboards').then(r => r.json())")
            assert "kpi" not in next(o["doc"] for o in got["dashboards"] if o["id"] == dash)
            bad = pg.evaluate("""() => fetch('/api/v1/pages/preview', {method: 'POST', credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content},
                body: JSON.stringify({page: {boxes: []}, cols: 80, rows: 10, kpi: [{source: 'demo'}]})}).then(r => r.status)""")
            assert bad == 422
            assert errors == []
        finally:
            br.close()
