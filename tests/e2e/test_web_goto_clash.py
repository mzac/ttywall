"""A dashboard's goto_key that is also a custom key on a display (#388): a warning, never an error, in the dashboard
editor (naming the display) and in the display's keyboard settings, at 1280x800 and 390x844."""

from __future__ import annotations

import threading
import time

import pytest

from tests.e2e.test_web_custom_keys import (  # noqa: F401  (server is a fixture)
    SIZES, _key_row, _login, server, shot, sync_playwright, CHROMIUM, UNLABELLED, pytestmark)
from tests.e2e.test_web_m11 import fake_display


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_goto_key_clash_warning(server, size):
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            dash = f"ops{tag}"
            pg.goto(base + "displays#dashboards")
            pg.click("#dash-new")
            pg.fill("#dash-id", dash)
            pg.select_option("#dash-addpage", "main"); pg.click("#dash-addbtn")
            pg.fill("#dash-goto", "j")
            assert pg.inner_text("#dash-goto-warn") == ""  # no display uses it yet
            pg.click("#dash-form button[type=submit]")
            pg.wait_for_selector(f"#dashboards tbody tr:has-text('{dash}')")

            pg.goto(base + "displays#add")
            name = f"node1-{tag}"
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
            stop = threading.Event()
            fake_display(server["https"], key, stop)
            try:
                def open_settings():
                    for _ in range(50):
                        pg.goto(base + "displays")
                        row = pg.locator("#displays tbody tr", has_text=name)
                        if row.count() and "connected" in row.inner_text():
                            break
                        time.sleep(0.2)
                    if size["width"] < 600 and row.locator("details.menu").count():
                        row.locator("details.menu summary").click()
                    row.locator("button[data-act=assign]").click()
                    pg.wait_for_selector("#assign-box:not([hidden])")

                open_settings()
                pg.select_option("#assign-dashboard", dash)
                pg.click("#asec-tab-keyboard")
                assert pg.inner_text("#kb-goto-warn") == ""
                pg.click("#kb-keys-add")
                _key_row(pg, "kb-keys", 0, "j", "page", "main")
                assert "custom key here" in pg.inner_text("#kb-goto-warn")
                assert f"dashboard {dash}" in pg.inner_text("#kb-goto-warn")
                pg.fill("#kb-goto", "j")  # the display's own go-to key on its own custom key: refused on save
                assert "saving is refused" in pg.inner_text("#kb-goto-warn")
                pg.fill("#kb-goto", "")
                shot(pg, f"goto-clash-display-{tag}")
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                _key_row(pg, "kb-keys", 0, "h", "page", "main")
                assert pg.inner_text("#kb-goto-warn") == ""
                _key_row(pg, "kb-keys", 0, "j", "page", "main")
                pg.click("#assign-form button[type=submit]")
                pg.wait_for_url(lambda u: True)
                time.sleep(0.5)

                pg.goto(base + "displays#dashboards")
                pg.locator("#dashboards tbody tr", has_text=dash).locator("button:has-text('Edit')").click()
                pg.wait_for_selector("#dash-box:not([hidden])")
                txt = pg.inner_text("#dash-goto-warn")
                assert "Key j" in txt and name in txt
                shot(pg, f"goto-clash-dashboard-{tag}")
                assert pg.evaluate(UNLABELLED) == []
                pg.fill("#dash-goto", "k")
                assert pg.inner_text("#dash-goto-warn") == ""
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            finally:
                stop.set()
        finally:
            br.close()
