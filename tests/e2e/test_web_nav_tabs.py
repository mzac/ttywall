"""Displays and Add display (entry Displays), Pages and Dashboards (entry Pages) are sections of one page, each pair
in its own side menu (#756): hash, keyboard, redirects, modals above everything, at 1280x800 and 390x844. ``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_theme_view import CHROMIUM, IDS, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

TABS = ("displays", "add", "pages", "dashboards")
MENUS = {"#displays-tabs": ("displays", "add"), "#pages-tabs": ("pages", "dashboards")}


def shown(pg):
    pg.wait_for_timeout(150)  # the hash change is handled asynchronously
    return [t for t in TABS if pg.locator(f"#tab-{t}").is_visible()]


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_four_sections(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays")
            nav = pg.locator("nav.top, header nav, nav").first.inner_text()
            assert "Dashboards" not in nav.split("Displays")[1].split("Themes")[0]
            for menu, tabs in MENUS.items():
                assert [a.get_attribute("data-tab") for a in pg.locator(menu + " a[data-tab]").all()] == list(tabs)
            # no displays: the Add tab is the default
            assert shown(pg) == ["add"]
            # deep links
            for t in TABS:
                pg.goto(base + "displays#" + t)
                pg.reload()
                assert shown(pg) == [t], t
                assert pg.locator(f"#tabl-{t}").get_attribute("aria-selected") == "true"
                # the tab name is also a table id: the browser must not scroll the heading and tab bar away
                menu = "#displays-tabs" if t in MENUS["#displays-tabs"] else "#pages-tabs"
                assert pg.locator(menu).bounding_box()["y"] >= 0, t
            # keyboard: arrows move and wrap inside the menu that is shown
            for first, second in MENUS.values():
                pg.goto(base + "displays#" + first)
                pg.focus("#tabl-" + first)
                pg.keyboard.press("ArrowRight")
                assert shown(pg) == [second] and pg.evaluate("location.hash") == "#" + second
                pg.keyboard.press("ArrowRight")
                assert shown(pg) == [first]
                pg.keyboard.press("ArrowLeft")
                assert shown(pg) == [second]
            # the old URLs
            for old, new in (("pages", "pages"), ("dashboards", "dashboards")):
                pg.goto(base + old)
                assert pg.url.endswith("/displays#" + new), pg.url
                assert shown(pg) == [new]
            pg.click("#tabl-pages")
            # every action of a page or dashboard row is on screen (cards on phones, no sideways scrolling in the table)
            for t in ("dashboards", "pages"):
                pg.click(f"#tabl-{t}"); assert shown(pg) == [t]
                for b in pg.locator(f"#{t} tbody tr[data-id]").first.locator("button, a.button").all():
                    box = b.bounding_box()
                    assert box and box["x"] + box["width"] <= size["width"], (t, b.inner_text())
            # the New page buttons sit above the list and are on screen without scrolling the page far
            nb = pg.locator("#page-new").bounding_box(); tb = pg.locator("#pages").bounding_box()
            assert nb["y"] < tb["y"] and nb["y"] < 600
            for i in ("page-new", "page-newcam", "page-newclock"):
                bb = pg.locator("#" + i).bounding_box()
                assert bb["x"] + bb["width"] <= size["width"], i
            # a modal opens above the tab bar and closes back into the Pages tab
            pg.click("#page-new")
            pg.wait_for_selector(".modal.modal-editor #page-form")
            top = pg.evaluate("""() => { const m = document.querySelector('.modal'), r = m.getBoundingClientRect();
              const e = document.elementFromPoint(r.left + r.width / 2, r.top + 20); return !!(e && e.closest('.modal')); }""")
            assert top
            shot(pg, f"nav-tabs-editor-{tag}")
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal", state="detached")
            assert shown(pg) == ["pages"]
            pg.click("#tabl-dashboards")
            pg.click("#dash-new")
            pg.wait_for_selector("#dash-form")
            pg.select_option("#dash-addpage", index=0); pg.click("#dash-addbtn")
            for b in pg.locator("#dash-pages tbody tr").first.locator("button").all():  # Up/Down/Remove reachable
                box = b.bounding_box()
                assert box and box["x"] + box["width"] <= size["width"], b.inner_text()
            shot(pg, f"nav-tabs-dashedit-{tag}")
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(200)
            if pg.locator(".modal button", has_text="Discard").count():  # unsaved change: leave without saving
                pg.locator(".modal button", has_text="Discard").click()
            for t in TABS:
                pg.goto(base + "displays#" + t); assert shown(pg) == [t]   # the two menus are not on screen together
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), t
                shot(pg, f"nav-tabs-{t}-{tag}")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
