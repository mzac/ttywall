"""Issue #540 (zabbix): the generated source form of the zabbix plugin in a real browser at 1280x800 and 390x844:
required URL, lines for host groups and tags, enum and boolean options, write-only secrets; saved and shown again."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import base  # noqa: F401 - the server fixture
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_zabbix_form(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    sid = "zbx-" + tag
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("#new-source")
            pg.fill(".sp-search", "zabbix")
            pg.click(".sp-tile[data-type=zabbix]")
            pg.wait_for_selector(".modal [id=src-id]")
            # the URL is required and a bad one is refused
            pg.fill("#src-id", sid)
            pg.click("#source-form button[type=submit]")
            pg.wait_for_function("() => document.querySelector('#form-error').textContent.trim() !== ''")
            assert "required" in pg.inner_text("#form-error")
            pg.errors.clear()  # the 422 above is the refusal under test
            pg.fill("#f-url", "https://zabbix.example.com")
            pg.fill("#f-host_groups", "Servers/*\nNetwork")
            pg.fill("#f-tags", "env=prod")
            pg.select_option("#f-min_severity", "average")
            pg.select_option("#f-suppressed", "hide")
            pg.select_option("#f-hosts", "false")
            pg.fill("#f-limit", "50")
            pg.fill("[data-secret=token]", "tok-not-shown")
            shot(pg, f"zabbix-form-{tag}")
            pg.click("#source-form button[type=submit]")
            pg.wait_for_selector(".modal", state="detached")
            # saved in the generated shape, the secret never comes back
            cfg = pg.evaluate(f"fetch('/api/v1/plugins/{sid}').then(r => r.json())")
            assert cfg["config"]["host_groups"] == ["Servers/*", "Network"]
            assert cfg["config"]["tags"] == ["env=prod"]
            assert (cfg["config"]["min_severity"], cfg["config"]["suppressed"], cfg["config"]["hosts"],
                    cfg["config"]["limit"]) == ("average", "hide", False, 50)
            assert "tok-not-shown" not in str(cfg)
            # the form shows the saved values again
            pg.goto(base)
            pg.goto(base + f"sources#edit={sid}")
            pg.wait_for_selector("#f-url")
            assert pg.input_value("#f-url") == "https://zabbix.example.com"
            assert pg.input_value("#f-host_groups") == "Servers/*\nNetwork"
            assert pg.input_value("#f-min_severity") == "average"
            assert pg.input_value("#f-hosts") == "false"
            assert pg.input_value("[data-secret=token]") == ""
            assert not pg.errors, pg.errors
        finally:
            br.close()
