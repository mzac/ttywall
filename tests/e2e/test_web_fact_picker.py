"""Source forms of endoflife and advisories: pick a fact reference from the sources' facts (#408, #540).
At 1280x800 and 390x844."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import _server
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture()
def base(tmp_path_factory):
    yield from _server(tmp_path_factory, [
        {"id": "eol", "type": "endoflife", "products": ["debian:12"]},
        {"id": "adv", "type": "advisories", "kev": False, "cpes": ["example:server"]}])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_pick_fact(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            facts = pg.evaluate("fetch('/api/v1/facts').then(r => r.json())")
            assert any(s["source"] == "zulu" and s["facts"] for s in facts["sources"]), facts
            pg.goto(base + "sources")
            pg.click("tr[data-id=eol] button[data-act=edit]")
            pg.wait_for_selector("#f-products")
            pg.click("button.pick-facts")
            pg.wait_for_selector(".pick-row")
            # the field's own lines are not choices: nothing preselected, no "Saved, not in the list" group
            assert pg.locator(".pick-row input:checked").count() == 0
            assert "Saved, not in the list" not in pg.locator(".pick-list").inner_text()
            pg.fill(".pick-search", "zulu")
            pg.locator(".pick-row").first.click()
            label = pg.locator(".pick-row input:checked + .pick-name").inner_text()
            # a missing product name keeps the dialog open
            pg.click(".pick-apply")
            assert pg.locator(".pick-extra[aria-invalid=true]").count() == 1
            assert pg.locator(".pick-extra-err").is_visible()
            shot(pg, f"fact-picker-{tag}")
            pg.fill(".pick-extra", "Python")
            pg.click(".pick-apply")
            pg.wait_for_selector(".pick", state="detached")
            lines = pg.input_value("#f-products").split("\n")
            assert lines[0] == "debian:12" and lines[1] == f"python:fact:zulu.{label}", lines
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_pick_fact_for_an_nvd_product(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("tr[data-id=adv] button[data-act=edit]")
            pg.wait_for_selector("#f-cpes")
            pg.click("button.pick-facts[data-for=f-cpes]")
            pg.wait_for_selector(".pick-row")
            pg.fill(".pick-search", "zulu")
            pg.locator(".pick-row").first.click()
            label = pg.locator(".pick-row input:checked + .pick-name").inner_text()
            pg.fill(".pick-extra", "server")  # not vendor:product
            pg.click(".pick-apply")
            assert pg.locator(".pick-extra[aria-invalid=true]").count() == 1
            assert "vendor:product" in pg.locator(".pick-extra-err").inner_text()
            shot(pg, f"fact-picker-nvd-{tag}")
            pg.fill(".pick-extra", "Example:Server")
            pg.click(".pick-apply")
            pg.wait_for_selector(".pick", state="detached")
            lines = pg.input_value("#f-cpes").split("\n")
            assert lines == ["example:server", f"example:server:fact:zulu.{label}"], lines
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
