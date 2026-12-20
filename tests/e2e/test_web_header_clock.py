"""#11: the header clock options in Settings > General are saved and shown again."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_theme_view import CHROMIUM, IDS, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _general(pg):
    return pg.evaluate("fetch('/api/v1/settings/general').then(r => r.json())")


def test_header_clock_options(base):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size, tag in zip(SIZES, IDS):
                ctx, pg = login(br, base, size)
                pg.goto(base + "settings#general")
                pg.click("#settings-tabs a[data-tab=general]")
                assert pg.input_value("#g-header_clock") == ""
                assert pg.is_checked("#g-header_date") and pg.is_checked("#g-header_seconds")
                assert not pg.is_checked("#g-header_spinner")
                shot(pg, f"general-header-clock-{tag}")
                ctx.close()
            ctx, pg = login(br, base, SIZES[0])
            pg.goto(base + "settings#general")
            pg.click("#settings-tabs a[data-tab=general]")
            pg.select_option("#g-header_clock", "right")
            pg.uncheck("#g-header_seconds")
            pg.check("#g-header_spinner")
            with pg.expect_response(lambda r: "/api/v1/settings/general" in r.url and r.request.method != "GET") as resp:
                pg.click("#general-form button[type=submit]")
            assert resp.value.ok, resp.value.text()
            pg.goto(base + "settings#general")
            pg.click("#settings-tabs a[data-tab=general]")
            assert pg.input_value("#g-header_clock") == "right"
            assert pg.is_checked("#g-header_date") and not pg.is_checked("#g-header_seconds")
            assert pg.is_checked("#g-header_spinner")
            # back to the defaults: unchecked defaults leave no key behind
            pg.select_option("#g-header_clock", "")
            pg.check("#g-header_seconds")
            pg.uncheck("#g-header_spinner")
            with pg.expect_response(lambda r: "/api/v1/settings/general" in r.url and r.request.method != "GET"):
                pg.click("#general-form button[type=submit]")
            assert not pg.errors
            ctx.close()
        finally:
            br.close()
