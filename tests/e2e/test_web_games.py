"""The games switch of a display (#604) in a real browser at 1280x800 and 390x844. ``TTYWALL_E2E_SCREENS=<dir>`` keeps
the screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_bell import _open_settings
from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_games_switch(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"gamewall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")

            def save():
                with pg.expect_event("load"):
                    with pg.expect_response(lambda r: "/assignment" in r.url) as resp:
                        pg.click("#assign-form button[type=submit]")
                assert resp.value.status == 200, resp.value.text()

            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-keyboard")
            assert not pg.is_checked("#assign-games")      # off is the default
            pg.check("#assign-games")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert pg.evaluate(UNLABELLED) == []
            pg.locator("#assign-games").scroll_into_view_if_needed()
            shot(pg, f"games-switch-{tag}")
            save()
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-keyboard")
            assert pg.is_checked("#assign-games")
            pg.uncheck("#assign-games")
            save()
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-keyboard")
            assert not pg.is_checked("#assign-games")
            ctx.close()
        finally:
            br.close()
