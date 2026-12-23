"""The Control dialog of a display (#759), in a real browser at 1280x800 and 390x844: offline and connected, each
command acts at once and says so, the state follows changes made elsewhere, errors show, the keyboard stays inside
the dialog, the Overview has the button too. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os
import threading

import pytest

from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, fake_display, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_display_control(server, size):  # noqa: F811
    base, tag = server["base"], f"{size['width']}"
    name = f"ctlwall{tag}"
    stop = threading.Event()
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(w for w in pg.inner_text("#new-key").split() if w.startswith("ttw_"))
            pg.goto(base + "displays")
            row = pg.locator(f"#displays tr[data-id='{name}']")
            opener = row.locator("button[data-control]")
            dlg = pg.locator(".modal")
            btn = lambda label: dlg.get_by_role("button", name=label, exact=True)  # noqa: E731
            sel = lambda label: dlg.locator(f"[aria-label='{label}']")  # noqa: E731
            sent = []
            pg.on("request", lambda r: sent.append(r.post_data) if r.url.endswith("/command") else None)

            def done():
                pg.wait_for_selector(".ctl-ok:has-text(': done')")

            def fits():
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                assert pg.evaluate("[...document.querySelectorAll('.modal, .modal-body')].every(e => e.scrollWidth <= e.clientWidth)")

            # offline: what applies later works and says so, the rest is off with the reason
            opener.click()
            pg.wait_for_selector(".modal .ctl:not(.loading)")
            assert dlg.get_attribute("role") == "dialog" and f"{name}: control" in dlg.inner_text()
            assert "apply when it connects" in dlg.inner_text()
            for label in ("Screen on", "Screen off", "Identify", "Turn: screen rotation", "Next page", "Rotate on", "Show: camera"):
                assert btn(label).is_disabled(), label
            assert "the display is not connected" in dlg.inner_text()
            assert btn("Use: theme now").is_enabled() and btn("Use: screensaver now").is_enabled()
            assert dlg.locator("button[type=submit]").count() == 0 and btn("Save").count() == 0
            assert pg.evaluate(UNLABELLED) == []
            fits()
            shot(pg, f"display-control-offline-{tag}")
            sel("theme now").select_option("amber")
            btn("Use: theme now").click()
            done()
            assert "applies when the display connects" in dlg.locator(".ctl-ok").inner_text()
            pg.wait_for_selector(".ctl-now:has-text('theme amber')")
            # the focus stays inside, Esc closes and gives it back to the button
            for _ in range(40):
                pg.keyboard.press("Tab")
                assert pg.evaluate("!!document.activeElement.closest('.modal')")
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal", state="detached")
            assert opener.evaluate("e => e === document.activeElement")

            # connected: each command acts at once
            fake_display(server["https"], key, stop)
            opener.click()
            pg.wait_for_selector(".modal .badge.ok", timeout=10000)
            pg.wait_for_function("() => ![...document.querySelectorAll('.modal button')].find(b => b.textContent === 'Identify').disabled")
            sent.clear()
            # #543: this fake client offers no rotation
            assert btn("Turn: screen rotation").is_disabled()
            assert "not supported by this device" in dlg.inner_text()
            for label in ("Screen off", "Identify", "Next page", "Rotate on"):
                btn(label).click()
                done()
            assert sent == ['{"command":"screen","on":false}', '{"command":"identify"}', '{"command":"next_page"}',
                            '{"command":"rotate","on":true}']
            pg.wait_for_selector(".ctl-now:has-text('screen off')")
            assert btn("Screen off").get_attribute("aria-pressed") == "true"
            assert "graphics mode" in dlg.inner_text() or "no source lists a camera" in dlg.inner_text()
            sel("page now").select_option("second")
            btn("Show: page now").click()
            done()
            pg.wait_for_selector(".ctl-now:has-text('page second')")
            shot(pg, f"display-control-{tag}")
            # a change from elsewhere (API here; keys, MQTT and schedules go the same way) shows by itself
            status = pg.evaluate("""([n]) => fetch('api/v1/displays/' + n + '/command', {method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content},
                body: JSON.stringify({command: 'night', night: 'red'})}).then(r => r.status)""", [name])
            assert status == 200
            pg.wait_for_selector(".ctl-now:has-text('night look red')", timeout=6000)
            assert sel("night look now").input_value() == "red"
            # a refusal shows in the dialog
            pg.route("**/command", lambda r: r.fulfill(status=409, json={"error": {"code": "x", "message": "not now"}}))
            btn("Identify").click()
            pg.wait_for_selector(".modal .error:has-text('not now')")
            pg.unroute("**/command")
            sel("theme now").scroll_into_view_if_needed()
            shot(pg, f"display-control-error-{tag}")
            fits()
            pg.click(".modal-foot button")
            pg.wait_for_selector(".modal", state="detached")
            pg.wait_for_selector(f"#displays tr[data-id='{name}'] td[data-label=State]:has-text('screen off')")

            # light theme, and the Overview has the button too
            pg.evaluate("document.documentElement.dataset.theme = 'light'")
            opener.click()
            pg.wait_for_selector(".modal .ctl:not(.loading)")
            shot(pg, f"display-control-light-{tag}")
            pg.keyboard.press("Escape")
            pg.goto(base)
            pg.click(f"#displays button[data-control='{name}']")
            pg.wait_for_selector(".modal .ctl:not(.loading)")
            btn("Screen on").click()
            done()
            pg.keyboard.press("Escape")
            pg.wait_for_selector(f"#displays tr[data-id='{name}'] td[data-label=Screen]:text-is('on')")
            shot(pg, f"display-control-overview-{tag}")
            fits()
            # the old deep link to "Right now" opens the dialog
            pg.goto(base + f"displays#display={name}&section=now")
            pg.wait_for_selector(".modal .ctl")
        finally:
            stop.set()
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_turning_a_display_that_supports_it(server, size):  # noqa: F811
    """#543: the select starts at how the console lies now, "Turn" sends quarter turns clockwise."""
    base, tag = server["base"], f"{size['width']}"
    name = f"turnwall{tag}"
    stop = threading.Event()
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            _ctx, pg = _login(br, base, size)
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(w for w in pg.inner_text("#new-key").split() if w.startswith("ttw_"))
            fake_display(server["https"], key, stop, hello={"caps": ["rotate"], "rotate": 1})
            sent = []
            pg.on("request", lambda r: sent.append(r.post_data) if r.url.endswith("/command") else None)
            pg.goto(base + "displays")
            pg.click(f"#displays tr[data-id='{name}'] button[data-control]")
            pg.wait_for_selector(".modal .ctl-now:has-text('turned 90')", timeout=10000)
            sel = pg.locator(".modal [aria-label='screen rotation']")
            go = pg.locator(".modal").get_by_role("button", name="Turn: screen rotation", exact=True)
            assert sel.input_value() == "1" and sel.is_enabled() and go.is_enabled()
            sel.select_option("3")
            go.click()
            pg.wait_for_selector(".ctl-ok:has-text('Screen rotation 270\u00b0: done')")
            assert sent == ['{"command":"console_rotate","console_rotate":3}']
            sel.scroll_into_view_if_needed()
            shot(pg, f"display-control-turn-{tag}")
        finally:
            stop.set()
            br.close()
