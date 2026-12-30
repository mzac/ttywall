"""Issue #93 in a real browser at 1280x800 and 390x844: the "Add a source" picker searches (title, type, category,
summary, keywords), filters by category, works with the keyboard, remembers recently used types and fits a phone."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sources_page import base  # noqa: F401 - the server fixture (nine clock/selftest sources)
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def shown(pg):
    return pg.eval_on_selector_all(".sp-tile", "e => e.map(x => x.dataset.type)")


def pick_cat(pg, phone, key):
    if phone:
        pg.select_option(".sp-catsel", key)
        pg.focus(".sp-search")
    else:
        pg.click(f".sp-cat[data-cat='{key}']")


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_picker(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    phone = size["width"] < 640
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            assert pg.locator("#new-type").count() == 0
            pg.click("#new-source")
            pg.wait_for_selector(".sp-search")
            assert pg.evaluate("document.activeElement.className") == "sp-search"  # the search box has the focus
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            # grouped by category, with the badge for what is already configured
            groups = pg.eval_on_selector_all(".sp-group h3", "e => e.map(x => x.textContent)")
            assert groups[0] == "Monitoring and metrics" and groups[-1] == "Built in"
            assert "Storage and backup" in groups and "DNS and domains" in groups and "Space and radio" in groups
            # the menu (a drop-down on a phone): headings, a count per group, in menu order
            headings = ["IT", "Work", "Home and world", "Build your own"]
            if phone:
                assert pg.is_hidden(".sp-cats") and pg.is_visible(".sp-catsel")
                assert pg.eval_on_selector_all(".sp-catsel optgroup", "e => e.map(x => x.label)") == headings
                assert "DNS and domains (6)" in pg.inner_text(".sp-catsel")
            else:
                assert pg.is_hidden(".sp-catsel")
                assert pg.eval_on_selector_all(".sp-cats .sidegrp", "e => e.map(x => x.textContent)") == headings
                assert pg.inner_text(".sp-cat[data-cat=dns] .count") == "6"
                assert pg.eval_on_selector(".sp-side", "e => e.scrollHeight > e.clientHeight && getComputedStyle(e).overflowY") == "auto"
            assert "added: 8" in pg.inner_text(".sp-tile[data-type=clock]")
            assert "added: 1" in pg.inner_text(".sp-tile[data-type=selftest]")
            shot(pg, f"picker-all-{tag}")
            # search by keyword: "ups" finds the NUT source; every word must match
            pg.fill(".sp-search", "ups")
            assert "nut" in shown(pg) and "clock" not in shown(pg)
            pg.fill(".sp-search", "vpn mesh")
            assert shown(pg) == ["tailscale"]
            pg.fill(".sp-search", "zzzz")
            assert shown(pg) == [] and "No source type matches" in pg.inner_text(".sp-list")
            # a category filter
            pg.fill(".sp-search", "")
            pick_cat(pg, phone, "dns")
            assert set(shown(pg)) == {"adguard", "dns", "domains", "pihole", "spatiumddi", "technitium"}
            assert pg.get_attribute(".sp-cat[data-cat=dns]", "aria-pressed") == "true"
            assert pg.input_value(".sp-catsel") == "dns"
            shot(pg, f"picker-dns-{tag}")
            pick_cat(pg, phone, "")
            # keyboard: Down moves into the tiles and along them, Up leaves them again
            pg.fill(".sp-search", "dns")
            pg.keyboard.press("ArrowDown")
            assert pg.evaluate("document.activeElement.classList.contains('sp-tile')")
            pg.keyboard.press("ArrowUp")
            assert pg.evaluate("document.activeElement.className") == "sp-search"
            # Down from a tile goes to the tile below it on screen, also into the next group
            pg.fill(".sp-search", "")
            pg.keyboard.press("ArrowDown")
            top = "document.activeElement.getBoundingClientRect().top"
            y0 = pg.evaluate(top)
            pg.keyboard.press("ArrowDown")
            assert pg.evaluate("document.activeElement.classList.contains('sp-tile')") and pg.evaluate(top) > y0
            pg.keyboard.press("ArrowUp")
            assert pg.evaluate(top) == y0
            pg.keyboard.press("End")
            assert pg.evaluate("document.activeElement === [...document.querySelectorAll('.sp-tile')].pop()")
            pg.keyboard.press("Home")
            assert pg.evaluate("document.activeElement === document.querySelector('.sp-tile')")
            pg.click(".sp-search")
            # Enter on the first match opens the source form; the picker is gone
            pg.fill(".sp-search", "clock")
            pg.keyboard.press("Enter")
            pg.wait_for_selector(".modal [id=src-id]")
            assert pg.locator(".sp-search").count() == 0
            assert "Clock" in pg.inner_text(".modal-head h2") or "clock" in pg.inner_text(".modal-head h2").lower()
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.evaluate("document.activeElement.id") == "new-source"
            # recently used comes first, then the categories
            pg.click("#new-source")
            pg.wait_for_selector(".sp-search")
            assert pg.eval_on_selector_all(".sp-group h3", "e => e.map(x => x.textContent)")[0] == "Recently used"
            assert pg.eval_on_selector(".sp-group .sp-tile", "e => e.dataset.type") == "clock"
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.errors == []
        finally:
            br.close()
