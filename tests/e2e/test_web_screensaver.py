"""Screensaver (#89) in Display settings and the schedule editor, in a real browser at 1280x800 and 390x844.
``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_bell import _open_settings
from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_screensaver_setting_in_the_browser(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"saverwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            assert pg.input_value("#assign-ss-style") == "off"  # off by default
            pg.select_option("#assign-ss-style", "starfield")
            assert "draws this one in pixels" in pg.inner_text("#assign-ss-pixels")  # #793
            pg.select_option("#assign-ss-style", "pipes")
            assert "always drawn as text" in pg.inner_text("#assign-ss-pixels")
            pg.select_option("#assign-ss-speed", "slow")
            pg.fill("#assign-ss-after", "3")
            pg.locator("#assign-ss-pixels").scroll_into_view_if_needed()
            shot(pg, f"screensaver-speed-{tag}")
            pg.fill("#assign-ss-resume", "20")  # #556 options
            pg.uncheck("#assign-ss-int-key")
            pg.check("#assign-ss-acked")
            pg.check("#assign-ss-with")
            pg.check(".assign-ss-pl[value=rain]")
            pg.locator("#assign-ss-style").scroll_into_view_if_needed()
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-pic:not([hidden]) span")
            assert "all clear since" in pg.inner_text("#assign-ss-pic")
            assert pg.input_value("#assign-ss-pstyle") == "pipes"  # the preview follows the style until one is picked
            before = pg.inner_text("#assign-ss-pic")
            pg.select_option("#assign-ss-pstyle", "wireframe")
            pg.click("#assign-ss-preview")
            pg.wait_for_function("t => document.querySelector('#assign-ss-pic').textContent !== t", arg=before)
            assert "\u2500" not in pg.inner_text("#assign-ss-pic")  # no pipes left
            shot(pg, f"screensaver-setting-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_event("load"):
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            assert pg.input_value("#assign-ss-style") == "pipes" and pg.input_value("#assign-ss-after") == "3"
            assert pg.input_value("#assign-ss-speed") == "slow" and "always drawn as text" in pg.inner_text("#assign-ss-pixels")
            assert pg.input_value("#assign-ss-resume") == "20" and not pg.is_checked("#assign-ss-int-key")
            assert pg.is_checked("#assign-ss-int-problem") and pg.is_checked("#assign-ss-acked") and pg.is_checked("#assign-ss-with")
            assert pg.is_checked(".assign-ss-pl[value=rain]") and not pg.is_checked(".assign-ss-pl[value=starfield]")
            pg.locator(".assign-ss-pl[value=rain]").scroll_into_view_if_needed()
            shot(pg, f"screensaver-options-{tag}")
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_screensaver_in_a_schedule(server, size):  # noqa: F811
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "schedules")
            pg.click("#sched-new")
            pg.wait_for_selector("#sched-box:not([hidden])")
            pg.fill("#sched-id", f"saver{tag}")
            pg.fill("#sched-start", "23:00"); pg.fill("#sched-end", "07:00")
            pg.select_option("#set-screensaver", "rain")
            shot(pg, f"screensaver-schedule-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            with pg.expect_response(lambda r: "/schedules/" in r.url and r.request.method == "PUT") as resp:
                pg.click("#sched-form button[type=submit]")
            assert resp.value.status in (200, 201)
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_a_saver_that_is_not_installed_survives_a_save(server, size):  # noqa: F811
    """A setting naming an external saver this server does not have (any more) is shown and kept by the form."""
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    put = """async ([url, doc]) => (await fetch(url, {method: 'PUT', body: JSON.stringify(doc), headers: {
        'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}})).status"""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            name = f"gonewall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            url = base + f"api/v1/displays/{name}/assignment"
            assert pg.evaluate(put, [url, {"screensaver": {"style": "x-gone", "playlist": ["rain", "x-old"]}}]) == 200
            for _ in range(2):  # as set, and again after the form saved it
                _open_settings(pg, base, name, phone)
                pg.click("#asec-tab-screensaver")
                assert pg.input_value("#assign-ss-style") == "x-gone"
                assert pg.is_checked(".assign-ss-pl[value=x-old]") and pg.is_checked(".assign-ss-pl[value=rain]")
                pg.locator(".assign-ss-pl[value=x-old]").scroll_into_view_if_needed()
                shot(pg, f"screensaver-not-installed-{tag}")
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                pg.fill("#assign-ss-after", "4")
                with pg.expect_event("load"):
                    with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                        pg.click("#assign-form button[type=submit]")
                assert resp.value.status == 200
            assert errors == []
        finally:
            br.close()
