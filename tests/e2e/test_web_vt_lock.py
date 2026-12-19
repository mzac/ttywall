"""Lock console switching (#272) in Display settings, in a real browser at 1280x800 and 390x844: off by default,
labelled, explained, saves and comes back. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_bell import _open_settings
from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_vt_lock_setting_in_the_browser(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"vtwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-keyboard")
            assert not pg.is_checked("#assign-lockvt")  # switching allowed by default
            assert "login prompt" in pg.inner_text("#assign-lockvt-info")
            pg.check("#assign-lockvt")
            pg.locator("#assign-lockvt").scroll_into_view_if_needed()
            shot(pg, f"vt-lock-setting-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_event("load"):  # a saved dialog reloads the page: wait for it, or the next goto is aborted
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200 and '"lock_vt": true' in resp.value.request.post_data.replace('":true', '": true')
            _open_settings(pg, base, name, phone)
            assert pg.is_checked("#assign-lockvt")
            with pg.expect_event("load"):  # a saved dialog reloads the page: wait for it, or the next goto is aborted
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")  # unchanged: not sent, the setting stays
            assert "lock_vt" not in resp.value.request.post_data
            _open_settings(pg, base, name, phone)
            assert pg.is_checked("#assign-lockvt")
        finally:
            br.close()
