"""Bell on critical (#135) in Display settings, in a real browser at 1280x800 and 390x844: the select is labelled, saves
and comes back. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, UNLABELLED, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _open_settings(pg, base, name, phone):
    pg.goto(base + "displays")
    row = pg.locator("#displays tbody tr", has_text=name)
    row.wait_for()
    if phone and row.locator("details.menu").count():
        row.locator("details.menu summary").click()
    row.locator("button[data-act=assign]").click()
    pg.wait_for_selector("#assign-box:not([hidden])")


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_bell_setting_in_the_browser(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"bellwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-messages")
            assert pg.input_value("#assign-bell") == "off"  # off by default
            pg.select_option("#assign-bell", "repeat")
            pg.fill("#assign-bq-from", "22:00"); pg.fill("#assign-bq-to", "07:00")  # #256 quiet hours
            pg.select_option("#assign-bq-mode", "once")
            assert [pg.input_value(f"#assign-bp-{k}") for k in ("count", "every", "max")] == ["", "", ""]  # #543: defaults
            pg.fill("#assign-bp-count", "2"); pg.fill("#assign-bp-every", "30")
            pg.locator("#assign-bell").scroll_into_view_if_needed()
            shot(pg, f"bell-setting-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_event("load"):  # a saved dialog reloads the page: wait for it, or the next goto is aborted
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200
            _open_settings(pg, base, name, phone)  # the dialog reopens on the section last used
            assert pg.is_visible("#assign-bell")
            assert pg.input_value("#assign-bell") == "repeat"
            assert pg.input_value("#assign-bq-from") == "22:00" and pg.input_value("#assign-bq-to") == "07:00"
            assert pg.input_value("#assign-bq-mode") == "once"
            assert pg.input_value("#assign-bp-count") == "2" and pg.input_value("#assign-bp-every") == "30"
            assert pg.input_value("#assign-bp-max") == ""  # the default stays empty
            assert "22:00 to 07:00" in pg.inner_text("#assign-bq-info")
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")
            pg.click(f"#displays button[data-control='{name}']")
            pg.wait_for_selector(".modal .ctl:not(.loading)")
            assert not pg.get_by_role("button", name="Drop override").is_visible()  # #464: no override, no button
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_quiet_override_shows_and_drops(server, size):  # noqa: F811
    """#464: an override by command (MQTT) shows in the settings with a Drop override button that sends bell_quiet_clear.
    No MQTT here: the page data is rewritten on its way to the browser."""
    import json
    import re

    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"qwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")

            def rewrite(route):
                resp = route.fetch()
                html = resp.text()

                def fix(m):
                    data = json.loads(m.group(2))
                    for d in data["displays"].values() if isinstance(data.get("displays"), dict) else []:
                        d["effective"]["bell_quiet"] = {"from": "22:00", "to": "07:00", "mode": "once"}
                        d["effective"]["bell_quiet_override"] = ["from", "mode"]
                    return m.group(1) + json.dumps(data) + m.group(3)

                html = re.sub(r'(<script[^>]*id="display-data"[^>]*>)(.*?)(</script>)', fix, html, flags=re.S)
                route.fulfill(response=resp, body=html)

            pg.route(base + "displays", rewrite)
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-messages")
            assert "Overridden by a command" in pg.inner_text("#assign-bq-info")
            pg.click("#assign-cancel")
            pg.wait_for_selector("#assign-box", state="hidden")

            def add_override(route):  # what GET /displays/{id} says while an MQTT override is in force
                if route.request.method != "GET":
                    return route.continue_()
                resp = route.fetch()
                doc = resp.json()
                doc["effective"]["bell_quiet_override"] = ["from"]
                route.fulfill(response=resp, json=doc)

            pg.route(f"**/api/v1/displays/{name}", add_override)
            pg.click(f"#displays button[data-control='{name}']")
            drop = pg.get_by_role("button", name="Drop override")
            drop.wait_for()
            drop.scroll_into_view_if_needed()
            shot(pg, f"bell-quiet-override-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_request(lambda r: r.url.endswith("/command") and r.method == "POST") as req:
                drop.click()
            assert json.loads(req.value.post_data) == {"command": "bell_quiet_clear"}
        finally:
            br.close()
