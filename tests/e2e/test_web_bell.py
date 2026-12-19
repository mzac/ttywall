"""Bell on critical (#135) in Display settings, in a real browser at 1280x800 and 390x844: the select is labelled, saves
and comes back. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _open_settings(pg, base, name, phone):
    pg.goto(base + "displays")
    row = pg.locator("#displays tbody tr", has_text=name)
    row.wait_for()
    if phone and row.locator("details.menu").count():
        row.locator("details.menu summary").click()
    row.locator("button[data-act=assign]").click()
    pg.wait_for_selector("#assign-box:not([hidden])")


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_bell_setting_in_the_browser(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"bellwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-alerts")
            assert pg.input_value("#assign-bell") == "off"  # off by default
            pg.select_option("#assign-bell", "repeat")
            pg.fill("#assign-bq-from", "22:00"); pg.fill("#assign-bq-to", "07:00")  # #256 quiet hours
            pg.select_option("#assign-bq-mode", "once")
            pg.locator("#assign-bell").scroll_into_view_if_needed()
            shot(pg, f"bell-setting-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_event("load"):  # a saved dialog reloads the page: wait for it, or the next goto is aborted
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200
            _open_settings(pg, base, name, phone)  # the dialog reopens on the section last used
            assert pg.is_visible("#assign-bell")
            assert pg.input_value("#assign-bell") == "repeat"
            assert pg.input_value("#assign-bq-from") == "22:00" and pg.input_value("#assign-bq-to") == "07:00"
            assert pg.input_value("#assign-bq-mode") == "once"
        finally:
            br.close()
