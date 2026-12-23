"""Display settings dialog with a section menu (#298), in a real browser at 1280x800 and 390x844: every section is
reachable, arrow keys move in the menu, one Save from a section other than the first, dirty and error marks, the
remembered section and the deep link. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import json
import os

import pytest

from tests.e2e.test_web_bell import _open_settings
from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

SECS = ["content", "screen", "header", "screensaver", "messages", "keyboard", "update"]


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_display_settings_sections(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"secwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            assert pg.is_visible("#asec-content") and not pg.is_visible("#asec-keyboard")
            for s in SECS:  # every section shows, one at a time, and the page never scrolls sideways
                pg.click(f"#asec-tab-{s}")
                assert pg.is_visible(f"#asec-{s}")
                assert [x for x in SECS if x != s and pg.is_visible(f"#asec-{x}")] == []
                assert pg.get_attribute(f"#asec-tab-{s}", "aria-selected") == "true"
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                assert pg.evaluate(UNLABELLED) == []
                shot(pg, f"display-sections-{s}-{tag}")
            # arrow keys in the menu
            pg.focus("#asec-tab-content")
            pg.keyboard.press("ArrowDown" if not phone else "ArrowRight")
            assert pg.is_visible("#asec-screen")
            pg.keyboard.press("End")
            assert pg.is_visible("#asec-update")
            # Save from a section that is not the first; the changed section is marked, the others are not
            pg.click("#asec-tab-messages")
            pg.select_option("#assign-bell", "once")
            assert "dirty" in pg.get_attribute("#asec-tab-messages", "class")
            assert "dirty" not in pg.get_attribute("#asec-tab-content", "class")
            shot(pg, f"display-sections-dirty-{tag}")
            # an error is marked on its section and Save jumps there
            pg.click("#asec-tab-screen")
            pg.fill("#assign-fps", "99")
            pg.click("#asec-tab-content")
            pg.click("#assign-form button[type=submit]")
            assert pg.is_visible("#asec-screen")
            assert "bad" in pg.get_attribute("#asec-tab-screen", "class")
            assert "Frames per second" in pg.inner_text("#form-error")
            shot(pg, f"display-sections-error-{tag}")
            pg.fill("#assign-fps", "")
            with pg.expect_event("load"):  # a saved dialog reloads the page: wait for it, or the next goto is aborted
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200 and '"bell":"once"' in resp.value.request.post_data.replace(" ", "")
            # the last section is remembered, and a deep link opens a display at a section
            _open_settings(pg, base, name, phone)
            assert pg.is_visible("#asec-screen")
            pg.click("#asec-tab-keyboard")
            assert "section=keyboard" in pg.url
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            assert "display=" not in pg.url  # closing gives the page its own hash back
            # a deep link followed on the page (hashchange) and one loaded fresh both open the display at the section
            pg.goto(base + "displays#displays")
            pg.goto(base + f"displays#display={name}&section=messages")
            pg.wait_for_selector("#assign-box:not([hidden])")
            assert pg.is_visible("#asec-messages") and pg.input_value("#assign-bell") == "once"
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            # the Displays table shows the keyboard state as plain text, not a link
            pg.goto(base + "displays#displays")
            row = f"#displays tr[data-id='{name}']"
            assert "keyboard" in pg.inner_text(row) and pg.locator(row + " a.seclink").count() == 0
            pg.goto(base + f"displays#display={name}&section=keyboard")
            pg.wait_for_selector("#assign-box:not([hidden])")
            assert pg.is_visible("#asec-keyboard")
            shot(pg, f"display-sections-link-{tag}")
            # the server names the field of a refused value: a keyboard value the form lets through marks Keyboard
            def _bad_idle(route):  # a keyboard value the form lets through but the server refuses
                if route.request.method != "PUT":
                    return route.continue_()
                doc = json.loads(route.request.post_data)
                doc["keyboard"] = {**(doc.get("keyboard") or {}), "idle": 5}
                route.continue_(post_data=json.dumps(doc))
            pg.route("**/assignment", _bad_idle)
            pg.click("#asec-tab-content")
            pg.click("#assign-form button[type=submit]")
            pg.wait_for_selector("#asec-tab-keyboard.bad")
            assert pg.is_visible("#asec-keyboard")
            pg.unroute("**/assignment")
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            pg.goto(base + f"displays#display={name}&section=keyboard")
            pg.reload()
            pg.wait_for_selector("#assign-box:not([hidden])")
            assert pg.is_visible("#asec-keyboard")
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_display_jitter_checkbox(server, size):  # noqa: F811
    """#85: the Burn-in box in the Screen section saves `jitter` and shows it again."""
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"jitwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screen")
            pg.locator("#assign-jitter").scroll_into_view_if_needed()
            assert pg.is_visible("#assign-jitter") and not pg.is_checked("#assign-jitter")
            pg.check("#assign-jitter")
            assert "dirty" in pg.get_attribute("#asec-tab-screen", "class")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert pg.evaluate(UNLABELLED) == []
            shot(pg, f"display-jitter-{tag}")
            with pg.expect_event("load"):
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200 and json.loads(resp.value.request.post_data)["jitter"] is True
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screen")
            assert pg.is_checked("#assign-jitter")
            ctx.close()
        finally:
            br.close()
