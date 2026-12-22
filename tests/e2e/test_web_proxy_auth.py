"""#63: the reverse-proxy sign-in options in Settings > General are saved and shown again."""

from __future__ import annotations

import os

import pytest

from tests.e2e.helpers import section
from tests.e2e.test_web_theme_view import CHROMIUM, IDS, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _general(pg):
    return pg.evaluate("fetch('/api/v1/settings/general').then(r => r.json())")


def _open(pg, base):  # noqa: F811
    pg.goto(base + "settings#general")
    section(pg, "general")


def test_proxy_signin_form(base):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, SIZES[0])
            _open(pg, base)
            assert not pg.is_checked("#g-pa_enabled")
            pg.check("#g-pa_enabled")
            pg.fill("#g-pa_user_header", "X-Auth-User")
            pg.fill("#g-pa_groups_header", "X-Auth-Groups")
            pg.fill("#g-pa_admin_groups", "ttywall-admins\n\n ops ")
            pg.fill("#g-pa_viewer_groups", "staff")
            with pg.expect_response(lambda r: "/api/v1/settings/general" in r.url and r.request.method != "GET") as resp:
                pg.click("#general-form button[type=submit]")
            assert resp.value.ok, resp.value.text()
            g = _general(pg)
            pa = (g.get("settings") or g).get("proxy_signin")
            assert pa == {"enabled": True, "user_header": "X-Auth-User", "groups_header": "X-Auth-Groups",
                          "admin_groups": ["ttywall-admins", "ops"], "viewer_groups": ["staff"]}, g
            ctx.close()
            for size, tag in zip(SIZES, IDS):
                ctx, pg = login(br, base, size)
                _open(pg, base)
                assert pg.is_checked("#g-pa_enabled")
                assert pg.input_value("#g-pa_admin_groups") == "ttywall-admins\nops"
                pg.locator("#g-pa_enabled").scroll_into_view_if_needed()
                shot(pg, f"general-proxy-signin-{tag}")
                ctx.close()
            # back off: an emptied form leaves no proxy_signin behind
            ctx, pg = login(br, base, SIZES[0])
            _open(pg, base)
            pg.uncheck("#g-pa_enabled")
            for k in ("user_header", "groups_header", "admin_groups", "viewer_groups"):
                pg.fill(f"#g-pa_{k}", "")
            with pg.expect_response(lambda r: "/api/v1/settings/general" in r.url and r.request.method != "GET"):
                pg.click("#general-form button[type=submit]")
            assert not pg.errors
            g = _general(pg)  # 404 when nothing else is set in general
            assert "proxy_signin" not in (g.get("settings") or g)
            ctx.close()
        finally:
            br.close()
