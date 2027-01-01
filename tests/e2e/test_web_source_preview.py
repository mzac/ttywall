"""Issue #796 in a real browser at 1280x800 and 390x844: "Add a source" marks the types with a full-screen graphics
page, shows an example picture on hover, keyboard focus and (touch) a Preview button, filters and searches them, and
repeats the picture in the source form. The pictures are loaded only when shown, also under an ingress path."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import base  # noqa: F401 - the server fixture
from tests.e2e.test_web_theme_view import IDS, PW, SIZES, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PREFIX = "api/hassio_ingress/tok/"

INSIDE = """() => { const r = document.querySelector('.sp-card').getBoundingClientRect();
  return r.left >= 0 && r.top >= 0 && r.right <= document.documentElement.clientWidth + 1 && r.bottom <= innerHeight + 1; }"""
LOADED = "() => [...document.querySelectorAll('.sp-card img')].every(i => i.complete && i.naturalWidth === 480)"


def _open(br, base, size, scheme="dark"):  # noqa: F811
    phone = size["width"] < 640
    ctx = br.new_context(viewport=size, color_scheme=scheme, has_touch=phone, is_mobile=phone)
    pg = ctx.new_page()
    pg.errors, pg.pictures = [], []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and pg.errors.append(m.text))
    pg.on("request", lambda r: "preview-" in r.url and pg.pictures.append(r.url))
    pg.goto(base + "login")
    pg.fill("#username", "admin")
    pg.fill("#password", PW)
    pg.click("button[type=submit]")
    pg.wait_for_url(base)
    pg.goto(base + "sources")
    pg.click("#new-source")
    pg.wait_for_selector(".sp-search")
    return ctx, pg


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_preview(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    phone = size["width"] < 640
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _open(br, base, size)
            tile = pg.locator(".sp-tile[data-type=adsb]")
            assert "Full-screen page" in tile.inner_text() and tile.locator("svg.sp-screen").count() == 1
            assert "Full-screen page" not in pg.inner_text(".sp-tile[data-type=clock] >> nth=0")
            assert pg.locator(".sp-card").count() == 0 and pg.pictures == []  # nothing is loaded before it is shown
            # the filter and the search words
            pg.check(".sp-only input")
            types = pg.eval_on_selector_all(".sp-tile", "e => e.map(x => x.dataset.type)")
            assert {"adsb", "camera", "ntp", "transit", "observatory", "homeassistant"} <= set(types) and "clock" not in types
            assert pg.locator(".sp-tile").count() == pg.locator(".sp-badge-page").count()
            shot(pg, f"preview-filter-{tag}")
            pg.uncheck(".sp-only input")
            for words in ("graphics", "full screen"):
                pg.fill(".sp-search", words)
                found = pg.eval_on_selector_all(".sp-tile", "e => e.map(x => x.dataset.type)")
                assert {"adsb", "transit", "starlink"} <= set(found)
            pg.fill(".sp-search", "adsb")
            button = pg.locator(".sp-preview[aria-label$='ADS-B aircraft']")
            if phone:
                button.tap()
                pg.wait_for_selector(".sp-card")
                assert button.get_attribute("aria-expanded") == "true"
            else:
                assert button.is_hidden()
                tile.hover()
                assert pg.locator(".sp-card").count() == 0  # only after a short delay
                pg.wait_for_selector(".sp-card")
                assert tile.get_attribute("aria-describedby") == "sp-card"
                box = pg.locator(".sp-card").bounding_box()
                pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=8)
                pg.wait_for_timeout(600)
                assert pg.locator(".sp-card").count() == 1  # it stays while the pointer is on it
            pg.wait_for_function(LOADED)
            assert pg.evaluate(INSIDE)
            text = pg.inner_text(".sp-card")
            assert "Radar" in text and "per display" in text and "text version" in text
            assert len(pg.pictures) == 1 and "preview-radar.webp" in pg.pictures[0]
            shot(pg, f"preview-card-{tag}")
            pg.keyboard.press("Escape")  # closes the card, not the dialog
            assert pg.locator(".sp-card").count() == 0 and pg.locator(".sp-search").count() == 1
            if not phone:
                pg.mouse.move(2, 2)
                tile.hover()
                pg.wait_for_selector(".sp-card")
                pg.mouse.move(2, 2)
                pg.wait_for_selector(".sp-card", state="detached")
                # keyboard focus shows it too; three pages, three pictures
                pg.fill(".sp-search", "homeassistant")
                pg.keyboard.press("ArrowDown")
                pg.wait_for_selector(".sp-card")
                assert pg.locator(".sp-card img").count() == 3
                pg.wait_for_function(LOADED)
                assert pg.evaluate(INSIDE)
                shot(pg, f"preview-two-{tag}")
                pg.keyboard.press("ArrowUp")
                pg.wait_for_selector(".sp-card", state="detached")
            else:
                pg.fill(".sp-search", "homeassistant")
                pg.locator(".sp-preview").first.tap()
                pg.wait_for_function(LOADED)
                assert pg.locator(".sp-card img").count() == 3 and pg.evaluate(INSIDE)
                shot(pg, f"preview-two-{tag}")
                pg.tap(".sp-card-close")
                assert pg.locator(".sp-card").count() == 0
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            # picking: a tap or click on the tile picks, and the form repeats the picture
            pg.fill(".sp-search", "transit")
            if phone:
                pg.tap(".sp-tile[data-type=transit]")
            else:
                pg.click(".sp-tile[data-type=transit]")
            pg.wait_for_selector(".modal [id=src-id]")
            assert pg.locator(".sp-card").count() == 0
            pg.wait_for_function("() => { const i = document.querySelector('.sp-formprev img'); return i && i.complete && i.naturalWidth === 480; }")
            assert "text displays show the text version" in pg.inner_text(".sp-formprev")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            shot(pg, f"preview-form-{tag}")
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_light_and_ingress_prefix(base, size, request):  # noqa: F811
    """Light colours, and the pictures under a Home Assistant ingress path prefix (only relative URLs work)."""
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _open(br, base, size, "light")
            pg.keyboard.press("Escape")

            def strip(route):  # the Supervisor removes the prefix before the request reaches the app
                route.fulfill(response=route.fetch(url=route.request.url.replace(PREFIX, "")))
            ctx.route(f"**/{PREFIX}**", strip)
            pg.goto(base + PREFIX + "sources")
            pg.click("#new-source")
            pg.fill(".sp-search", "energy")
            shot(pg, f"preview-light-{tag}")
            if size["width"] < 640:
                pg.locator(".sp-preview").first.tap()
            else:
                pg.locator(".sp-tile[data-type=energy]").hover()
            pg.wait_for_function("() => document.querySelector('.sp-card img')")
            pg.wait_for_function(LOADED)
            shot(pg, f"preview-light-card-{tag}")
            assert pg.pictures and all(PREFIX in u for u in pg.pictures)
            assert pg.errors == []
        finally:
            br.close()
