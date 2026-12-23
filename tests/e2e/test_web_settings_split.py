"""#757: several forms save into the "general" section. One never resets another's values, also from a second browser
tab that loaded before; secrets stay; unsaved changes are counted and can be discarded; old addresses forward.
``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots of every Settings section."""

from __future__ import annotations

import os

import pytest

from tests.e2e.helpers import section
from tests.e2e.test_web_theme_view import CHROMIUM, IDS, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

SECTIONS = ("general", "display-defaults", "display-connection", "users", "sign-in", "tokens", "viewer-keys", "mqtt",
            "webhooks", "backup", "import-export")


def stored(pg):
    return pg.evaluate("fetch('api/v1/settings/general').then(r => r.json())")


def save(pg, form):
    with pg.expect_response(lambda r: r.url.endswith("/api/v1/settings/general") and r.request.method == "PATCH") as resp:
        pg.click(f"#{form} button[type=submit]")
    assert resp.value.ok, resp.value.text()
    pg.wait_for_selector(f"#{form} .savebar-state:has-text('Saved.')")


def test_forms_save_only_their_own_keys(base):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, SIZES[0])
            pg.goto(base + "settings")
            old = ctx.new_page()   # a second tab, loaded before anything is saved
            old.on("pageerror", lambda e: pg.errors.append(str(e)))
            old.goto(base + "settings")

            pg.fill("#g-instance", "node1")
            assert pg.inner_text("#general-form .savebar-state") == "1 unsaved change"
            pg.select_option("#g-time_format", "12h")
            assert pg.inner_text("#general-form .savebar-state") == "2 unsaved changes"
            save(pg, "general-form")
            assert not pg.is_visible("#general-form .savebar-discard")

            section(pg, "display-defaults")
            pg.select_option("#g-header_clock", "right"); pg.uncheck("#g-header_date")
            save(pg, "display-defaults-form")
            section(pg, "sign-in")
            pg.fill("#g-session_idle_days", "3")
            pg.check("#g-oidc_enabled")
            pg.fill("#g-oidc_issuer", "https://id.example.com"); pg.fill("#g-oidc_client_id", "ttywall")
            pg.fill("#g-oidc_client_secret", "a-client-secret-value")
            save(pg, "signin-form")
            assert pg.input_value("#g-oidc_client_secret") == ""
            assert "is stored" in pg.inner_text("#g-oidc_client_secret-state")
            section(pg, "tokens")
            pg.fill("#g-metrics_token", "scrape-token-00001")
            save(pg, "metrics-form")

            # the old tab still shows the empty form: its Save changes its own keys and nothing else
            section(old, "display-connection")
            old.check("#g-plaintext")
            save(old, "connection-form")
            section(old, "general")
            old.fill("#g-instance", "node2")
            save(old, "general-form")
            doc = stored(pg)
            assert doc["settings"] == {
                "instance": "node2", "header_clock": "right", "header_date": False, "session_idle_days": 3,
                "allow_plaintext_displays": True,
                "oidc": {"enabled": True, "issuer": "https://id.example.com", "client_id": "ttywall"}}, doc
            # (the old tab left the time format on its default: that key is its own, so it goes)

            # both secrets are still stored; Discard puts the saved values back; a refused value is marked, nothing written
            pg.reload()
            section(pg, "tokens")
            assert "A token is stored" in pg.inner_text("#g-metrics_token-state")
            section(pg, "sign-in")
            assert "is stored" in pg.inner_text("#g-oidc_client_secret-state")
            section(pg, "sign-in")
            pg.fill("#g-session_idle_days", "9")
            pg.click("#signin-form .savebar-discard")
            assert pg.input_value("#g-session_idle_days") == "3" and pg.inner_text("#signin-form .savebar-state") == ""
            pg.fill("#g-session_idle_days", "9999")
            pg.click("#signin-form button[type=submit]")
            pg.wait_for_selector("#g-session_idle_days[aria-invalid=true]")
            assert stored(pg)["settings"] == doc["settings"]
            pg.click("#signin-form .savebar-discard")
            pg.errors[:] = [e for e in pg.errors if "422" not in e]

            # removing a secret keeps what another form has not saved yet
            section(pg, "general")
            pg.fill("#g-instance", "not-saved-yet")
            section(pg, "tokens")
            pg.click("#g-metrics-clear"); pg.click(".modal button:has-text('Remove')")
            pg.wait_for_selector("#g-metrics_token-state:has-text('No token')")
            assert pg.input_value("#g-instance") == "not-saved-yet"
            section(pg, "sign-in")
            assert "is stored" in pg.inner_text("#g-oidc_client_secret-state")
            assert not pg.errors, pg.errors
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_sections_and_old_addresses(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for scheme in ("dark", "light"):
                ctx, pg = login(br, base, size, scheme)
                for name in SECTIONS:
                    pg.goto(base + "settings#" + name); pg.reload()
                    pg.wait_for_selector(f"#tab-{name}", state="visible")
                    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
                    shot(pg, f"settings-{name}-{tag}-{scheme}")
                for name in ("history", "about", "sources"):
                    pg.goto(base + name)
                    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
                    shot(pg, f"settings-{name}-{tag}-{scheme}")
                assert not pg.errors, pg.errors
                ctx.close()
            ctx, pg = login(br, base, size)
            # going down the long form with Tab never leaves the focused field behind the Save bar
            pg.goto(base + "settings#sign-in"); pg.reload()
            pg.focus("#g-session_idle_days")
            for _ in range(30):
                pg.keyboard.press("Tab")
                assert pg.evaluate("""() => { const a = document.activeElement, bar = document.querySelector('#signin-form .savebar');
                    return !a.closest('#signin-form') || !a.matches('input,select,textarea') ||
                           a.getBoundingClientRect().bottom <= bar.getBoundingClientRect().top + 1; }"""), pg.evaluate("document.activeElement.id")
            # a link to a field that moved opens the section it is in now
            for old, new in (("g-header_clock", "display-defaults"), ("g-pa_enabled", "sign-in"),
                             ("g-metrics_token", "tokens"), ("g-plaintext", "display-connection")):
                pg.goto("about:blank"); pg.goto(base + "settings#" + old)
                pg.wait_for_url(base + "settings#" + new)
                pg.wait_for_selector(f"#{old}", state="visible")
            pg.goto("about:blank"); pg.goto(base + "settings#g-selfsource")
            pg.wait_for_url(base + "sources")
            assert not pg.errors, pg.errors
        finally:
            br.close()
