"""Status page: a source row opens a dialog with what the source publishes (#550). At 1280x800 and 390x844."""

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
    yield from _server(tmp_path_factory, [])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_source_dialog(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base)
            pg.wait_for_selector("#sources button.srcopen")
            pg.click("#sources button.srcopen[data-source=zulu]")
            pg.wait_for_selector(".srcdata")
            pg.wait_for_selector('.srcdata-facts dd')
            pg.wait_for_selector('#srcdata-values tbody tr')
            assert "zulu" in pg.inner_text(".modal-head")
            assert pg.locator(".srcdata-links a", has_text="Edit this source").get_attribute("href") == "sources#edit=zulu"
            n = pg.locator("#srcdata-values tbody tr").count()
            pg.locator(".srcdata-sec input").nth(1).fill("zzz-no-such-fact")
            assert pg.inner_text("#srcdata-values tbody") == "no match"
            pg.locator(".srcdata-sec input").nth(1).fill("")
            assert pg.locator("#srcdata-values tbody tr").count() == n
            shot(pg, f"source-dialog-{tag}")
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".srcdata", state="detached")
            # the link opens that source's editor
            pg.goto(base + "sources#edit=zulu")
            pg.wait_for_selector(".modal-head")
            assert "Edit clock - zulu" in pg.inner_text(".modal-head")
            assert not pg.errors, pg.errors
        finally:
            br.close()
