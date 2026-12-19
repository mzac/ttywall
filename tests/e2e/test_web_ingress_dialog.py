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
            pg.click("#asec-tab-alerts")
            # the remembered section (localStorage) comes back after closing and opening
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            _open_settings(pg, pbase, name, phone)
            assert pg.is_visible("#asec-alerts")
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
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
