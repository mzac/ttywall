"""#62: the OpenID Connect options in Settings > General are saved (the secret write-only) and the login page offers the button."""

from __future__ import annotations

import os

import pytest

from tests.e2e.helpers import section
from tests.e2e.test_web_theme_view import CHROMIUM, IDS, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _open(pg, base):  # noqa: F811
    pg.goto(base + "settings#general")
    section(pg, "general")


def test_oidc_form_and_login_button(base):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, SIZES[0])
            _open(pg, base)
            assert not pg.is_checked("#g-oidc_enabled")
            pg.check("#g-oidc_enabled")
            pg.fill("#g-oidc_issuer", "https://id.example.com/realms/home")
            pg.fill("#g-oidc_client_id", "ttywall")
            pg.fill("#g-oidc_client_secret", "a-client-secret-value")
            pg.fill("#g-oidc_admin_groups", "ttywall-admins\n\n ops ")
            pg.fill("#g-oidc_viewer_groups", "staff")
            pg.fill("#g-oidc_button_label", "Example ID")
            with pg.expect_response(lambda r: "/api/v1/settings/general" in r.url and r.request.method != "GET") as resp:
                pg.click("#general-form button[type=submit]")
            assert resp.value.ok, resp.value.text()
            pg.wait_for_timeout(500)  # a stored secret reloads the page
            pg.wait_for_load_state("load")
            text = pg.evaluate("fetch('/api/v1/settings/general').then(r => r.text())")
            assert "a-client-secret-value" not in text
            oi = pg.evaluate("fetch('/api/v1/settings/general').then(r => r.json())")["settings"]["oidc"]
            assert oi == {"enabled": True, "issuer": "https://id.example.com/realms/home", "client_id": "ttywall",
                          "admin_groups": ["ttywall-admins", "ops"], "viewer_groups": ["staff"], "button_label": "Example ID"}, oi
            ctx.close()
            for size, tag in zip(SIZES, IDS):
                ctx, pg = login(br, base, size)
                _open(pg, base)
                assert pg.is_checked("#g-oidc_enabled")
                assert pg.input_value("#g-oidc_client_secret") == ""
                assert "stored" in pg.inner_text("#g-oidc_client_secret-state")
                pg.locator("#g-oidc_enabled").scroll_into_view_if_needed()
                shot(pg, f"general-oidc-{tag}")
                ctx.close()
                ctx = br.new_context(viewport=size, color_scheme="dark")
                pg = ctx.new_page()
                pg.goto(base + "login")
                assert "Sign in with Example ID" in pg.inner_text("#oidc-signin")
                assert pg.is_visible("#login-form")
                shot(pg, f"login-oidc-{tag}")
                ctx.close()
        finally:
            br.close()
