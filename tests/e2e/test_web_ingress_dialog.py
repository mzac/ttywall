"""The display settings dialog inside a Home Assistant ingress frame (#329): the page is served under a path prefix
(here: a browser route that strips ``/api/hassio_ingress/tok`` like the Supervisor does) and only relative URLs may
work. The section menu, the remembered section, the deep link and the field named by a refused value."""

from __future__ import annotations

import json
import os

import pytest

from tests.e2e.test_web_bell import _open_settings
from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PREFIX = "api/hassio_ingress/tok/"


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_dialog_under_an_ingress_path_prefix(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    pbase = base + PREFIX
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"ingwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            seen = []

            def strip(route):  # the Supervisor removes the prefix before the request reaches the app
                url = route.request.url.replace(PREFIX, "")
                seen.append(route.request.url)
                resp = route.fetch(url=url)
                route.fulfill(response=resp)
            ctx.route(f"**/{PREFIX}**", strip)
            _open_settings(pg, pbase, name, phone)
            assert PREFIX in pg.url
            # section menu, arrow keys
            pg.click("#asec-tab-keyboard")
            assert pg.is_visible("#asec-keyboard") and "section=keyboard" in pg.url
            pg.click("#asec-tab-messages")
            # the remembered section (localStorage) comes back after closing and opening
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            _open_settings(pg, pbase, name, phone)
            assert pg.is_visible("#asec-messages")
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            # the Control dialog (#759): its reads and commands stay under the prefix
            api = []
            pg.on("request", lambda r: api.append(r.url) if "/api/v1/displays/" in r.url else None)
            pg.click(f"#displays button[data-control='{name}']")
            pg.wait_for_selector(".modal .ctl:not(.loading)")
            pg.select_option("select[aria-label='theme now']", "amber")
            pg.click("button[aria-label='Use: theme now']")
            pg.wait_for_selector(".ctl-now:has-text('theme amber')")
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal", state="detached")
            assert any(u.endswith("/command") for u in api) and all(PREFIX in u for u in api)
            # deep link, fresh and on the page
            pg.goto(pbase + f"displays#display={name}&section=keyboard")
            pg.wait_for_selector("#assign-box:not([hidden])")
            assert pg.is_visible("#asec-keyboard")
            # the field named by a refused value marks its section through the prefix
            def _bad_idle(route):
                if route.request.method != "PUT":
                    return route.fallback()
                doc = json.loads(route.request.post_data)
                doc["keyboard"] = {**(doc.get("keyboard") or {}), "idle": 5}
                route.fallback(post_data=json.dumps(doc))
            pg.route("**/assignment", _bad_idle)
            pg.click("#asec-tab-content")
            pg.click("#assign-form button[type=submit]")
            pg.wait_for_selector("#form-error:not(:empty)")
            assert pg.is_visible("#asec-keyboard") and "bad" in pg.get_attribute("#asec-tab-keyboard", "class")
            shot(pg, f"display-ingress-error-{tag}")
            assert all(PREFIX in u or u.startswith("data:") for u in seen)
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        finally:
            br.close()


def test_refused_user_password_marks_the_dialog_input(server):  # noqa: F811
    """error.field ``password`` marks the add-user dialog's input, not another password input on the page."""
    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, SIZES[0])

            def _short(route):  # the input's minlength stops a short one in the browser; the server must refuse it too
                if route.request.method != "POST":
                    return route.fallback()
                doc = json.loads(route.request.post_data)
                route.fallback(post_data=json.dumps({**doc, "password": "x"}))
            pg.route("**/api/v1/users", _short)
            pg.goto(base + "users")
            pg.click("#user-add")
            pg.wait_for_selector(".modal #nu-name")
            pg.fill("#nu-name", "shortpw")
            pg.fill("#nu-password", "a-long-enough-password")
            pg.click("#user-form button[type=submit]")
            pg.wait_for_selector("#nu-password[aria-invalid=true]")
            assert pg.evaluate("document.activeElement.id") == "nu-password"
            assert pg.locator("[aria-invalid=true]").count() == 1
            pg.fill("#nu-password", "a-long-enough-password-2")
            assert pg.get_attribute("#nu-password", "aria-invalid") is None
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_refused_source_option_marks_the_input(server, size):  # noqa: F811
    """#373: error.field ``interval`` marks and focuses the source form's own input (``f-interval``)."""
    from tests.e2e.test_web_m10 import add_source

    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)

            def _bad(route):  # the form's own checks stop a bad number in the browser; the server must refuse it too
                if route.request.method != "POST":
                    return route.fallback()
                doc = json.loads(route.request.post_data)
                route.fallback(post_data=json.dumps({**doc, "config": {**doc.get("config", {}), "interval": "soon"}}))
            pg.route("**/api/v1/plugins", _bad)
            pg.goto(base + "sources")
            add_source(pg, "clock")
            pg.fill("#src-id", f"clk{tag}")
            pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("#f-interval[aria-invalid=true]")
            assert pg.evaluate("document.activeElement.id") == "f-interval"
            shot(pg, f"source-option-error-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        finally:
            br.close()
