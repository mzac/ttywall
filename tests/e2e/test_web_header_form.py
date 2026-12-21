"""#11: the header clock form of a dashboard and of a display, at 1280x800 and 390x844."""

from __future__ import annotations

import threading
import time

import pytest

from tests.e2e.test_web_custom_keys import (CHROMIUM, SIZES, UNLABELLED, _login, fake_display, server, shot,
                                            sync_playwright)  # noqa: F401  (server is a fixture)

pytestmark = pytest.mark.skipif(not __import__("os").path.exists(CHROMIUM), reason="needs /usr/bin/chromium")


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_header_form(server, size):
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "displays#dashboards")
            pg.click("#dash-new")
            dash = f"hdr{tag}"
            pg.fill("#dash-id", dash)
            pg.select_option("#dash-addpage", "main"); pg.click("#dash-addbtn")
            pg.select_option("#dash-hdr-clock", "left")
            pg.select_option("#dash-hdr-spinner", "on")
            pg.select_option("#dash-hdr-date", "off")
            shot(pg, f"header-dashboard-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            with pg.expect_navigation():
                pg.click("#dash-form button[type=submit]")
            got = pg.evaluate("fetch('/api/v1/dashboards').then(r => r.json())")
            assert next(o["doc"] for o in got["dashboards"] if o["id"] == dash)["header"] == \
                {"clock": "left", "date": False, "spinner": True}
            pg.goto(base + "displays#dashboards")
            pg.locator("#dashboards tbody tr", has_text=dash).locator("button:has-text('Edit')").click()
            assert pg.input_value("#dash-hdr-clock") == "left" and pg.input_value("#dash-hdr-date") == "off"
            assert pg.input_value("#dash-hdr-seconds") == ""
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            pg.click("#dash-cancel")
            # the KPI strip has no form yet: a save from the editor keeps the cells set by YAML/API (#11)
            kpi = [{"source": "edge", "fact": "load", "label": "load", "thresholds": {"crit": 90}}]
            st = pg.evaluate("""([id, kpi]) => fetch('/api/v1/dashboards').then(r => r.json()).then(l => l.dashboards.find(o => o.id === id)).then(o => fetch('/api/v1/dashboards/' + id,
                {method: 'PUT', credentials: 'same-origin', headers: {'Content-Type': 'application/json',
                 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content},
                body: JSON.stringify(Object.assign({}, o.doc, {kpi: kpi}))})).then(r => r.status)""", [dash, kpi])
            assert st in (200, 201)
            pg.goto(base + "displays#dashboards"); pg.reload()  # the same URL: load the new layout data
            pg.locator("#dashboards tbody tr", has_text=dash).locator("button:has-text('Edit')").click()
            pg.select_option("#dash-hdr-clock", "right")
            with pg.expect_navigation():
                pg.click("#dash-form button[type=submit]")
            got = pg.evaluate("fetch('/api/v1/dashboards').then(r => r.json())")
            doc = next(o["doc"] for o in got["dashboards"] if o["id"] == dash)
            assert doc["kpi"] == kpi and doc["header"]["clock"] == "right"

            pg.goto(base + "displays#add")
            pg.fill("#new-name", f"hdrwall{tag}"); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
            stop = threading.Event()
            fake_display(server["https"], key, stop)
            try:
                row = None
                for _ in range(50):
                    pg.goto(base + "displays")
                    row = pg.locator("#displays tbody tr", has_text=f"hdrwall{tag}")
                    if row.count() and "connected" in row.inner_text():
                        break
                    time.sleep(0.2)
                if size["width"] < 600 and row.locator("details.menu").count():
                    row.locator("details.menu summary").click()
                row.locator("button[data-act=assign]").click()
                pg.wait_for_selector("#assign-box:not([hidden])")
                pg.click("#asec-tab-screen")
                pg.select_option("#assign-hdr-clock", "off")
                pg.select_option("#assign-hdr-seconds", "off")
                shot(pg, f"header-display-{tag}")
                assert pg.evaluate(UNLABELLED) == []
                pg.click("#assign-form button[type=submit]")
                time.sleep(0.7)
                got = pg.evaluate(f"fetch('/api/v1/displays').then(r => r.json())")
                d = next(x for x in got["displays"] if x["id"] == f"hdrwall{tag}")
                assert d["header"] == {"clock": "off", "seconds": False}
                # all back to inherit: the setting goes away
                pg.goto(base + "displays")
                row = pg.locator("#displays tbody tr", has_text=f"hdrwall{tag}")
                if size["width"] < 600 and row.locator("details.menu").count():
                    row.locator("details.menu summary").click()
                row.locator("button[data-act=assign]").click()
                pg.click("#asec-tab-screen")
                for _ in range(50):
                    if pg.input_value("#assign-hdr-clock") == "off":
                        break
                    time.sleep(0.1)
                assert pg.input_value("#assign-hdr-clock") == "off"
                pg.select_option("#assign-hdr-clock", ""); pg.select_option("#assign-hdr-seconds", "")
                pg.click("#assign-form button[type=submit]")
                time.sleep(0.7)
                got = pg.evaluate("fetch('/api/v1/displays').then(r => r.json())")
                assert next(x for x in got["displays"] if x["id"] == f"hdrwall{tag}")["header"] == {}
                bad = pg.evaluate("""() => fetch('/api/v1/displays/hdrwall%s/assignment', {method: 'PUT', credentials: 'same-origin',
                    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content},
                    body: JSON.stringify({header: {clock: 'middle'}})}).then(r => r.status)""" % tag)
                assert bad in (400, 422)
            finally:
                stop.set()
        finally:
            br.close()
