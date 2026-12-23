"""The night look and brightness in the web interface (#799), in a real browser at 1280x800 and 390x844: the display's
settings and Control dialog, and a schedule that sets both. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_bell import _open_settings
from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_night_look_controls(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"nightwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")

            def save():
                with pg.expect_event("load"):
                    with pg.expect_response(lambda r: "/assignment" in r.url or "/command" in r.url) as resp:
                        pg.click("#assign-form button[type=submit]")
                assert resp.value.status == 200, resp.value.text()

            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screen")
            assert pg.input_value("#assign-night") == "off" and pg.input_value("#assign-bright") == ""
            pg.select_option("#assign-night", "red")
            pg.fill("#assign-bright", "40")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert pg.evaluate(UNLABELLED) == []
            pg.locator("#assign-night").scroll_into_view_if_needed()
            shot(pg, f"night-settings-{tag}")
            save()
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screen")
            assert pg.input_value("#assign-night") == "red" and pg.input_value("#assign-bright") == "40"

            def now(label, fill, value):
                pg.click(f"#displays button[data-control='{name}']")
                box = pg.locator(f".ctl [aria-label='{label}']")
                box.wait_for()
                (box.select_option if fill == "select" else box.fill)(value)
                with pg.expect_response(lambda r: "/command" in r.url) as resp:
                    pg.click(f".ctl button[aria-label='Use: {label}']")
                assert resp.value.status == 200
                pg.wait_for_selector(".ctl-ok:has-text('done')")
                shot(pg, f"night-control-{tag}")
                pg.keyboard.press("Escape")
                pg.wait_for_selector(".modal", state="detached")

            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            now("night look now", "select", "off")
            _open_settings(pg, base, name, phone)              # the command holds when another setting is saved
            pg.click("#asec-tab-screen")
            assert "Now night look off" in pg.inner_text("#assign-look-info")
            pg.locator("#assign-look-info").scroll_into_view_if_needed()
            shot(pg, f"night-override-{tag}")
            pg.fill("#assign-fps", "10")
            save()
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screen")
            assert pg.input_value("#assign-night") == "red" and "Now night look off" in pg.inner_text("#assign-look-info")
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            now("brightness now", "fill", "70")

            pg.goto(base + "schedules")
            pg.click("#sched-new")
            pg.fill("#sched-id", f"dusk{tag}")
            pg.select_option("#set-screen", "")
            pg.select_option("#set-night", "red")
            pg.fill("#set-brightness", "30")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            pg.locator("#set-night").scroll_into_view_if_needed()
            shot(pg, f"night-schedule-{tag}")
            with pg.expect_response(lambda r: f"/schedules/dusk{tag}" in r.url and r.request.method == "PUT") as resp:
                pg.click("#sched-form button[type=submit]")
            assert resp.value.status in (200, 201), resp.value.text()
            pg.wait_for_selector(f"td:has-text('dusk{tag}')")
            assert "night: red" in pg.inner_text("main") and "brightness: 30" in pg.inner_text("main")
            shot(pg, f"night-schedules-list-{tag}")
            ctx.close()
        finally:
            br.close()
