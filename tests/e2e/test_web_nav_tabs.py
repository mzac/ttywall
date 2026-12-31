"""Displays and Add display are sections of /displays, Pages and Dashboards of /pages (#756, #761), each pair in its
side menu: hash, keyboard, old addresses, modals above everything, at 1280x800 and 390x844. ``TTYWALL_E2E_SCREENS=<dir>``
keeps screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_theme_view import CHROMIUM, IDS, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

TABS = ("displays", "add", "pages", "dashboards")
MENUS = {"#displays-tabs": ("displays", "add"), "#pages-tabs": ("pages", "dashboards")}
PAGE_OF = {"displays": "displays", "add": "displays", "pages": "pages", "dashboards": "pages"}


def shown(pg):
    pg.wait_for_timeout(150)  # the hash change is handled asynchronously
    return [t for t in TABS if pg.locator(f"#tab-{t}").is_visible()]


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_sections_and_old_addresses(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays")
            for menu, tabs in MENUS.items():
                pg.goto(base + PAGE_OF[tabs[0]])
                assert [a.get_attribute("data-tab") for a in pg.locator(menu + " a[data-tab]").all()] == list(tabs)
                assert pg.locator("nav.sidemenu").count() == 1
            # no displays: the Add tab is the default; /pages opens with the pages
            pg.goto(base + "displays")
            assert shown(pg) == ["add"]
            pg.goto(base + "pages")
            assert shown(pg) == ["pages"]
            # deep links
            for t in TABS:
                pg.goto(base + PAGE_OF[t] + "#" + t)
                pg.reload()
                assert shown(pg) == [t], t
                assert pg.locator(f"#tabl-{t}").get_attribute("aria-selected") == "true"
                # the tab name is also a table id: the browser must not scroll the heading and tab bar away
                menu = "#displays-tabs" if t in MENUS["#displays-tabs"] else "#pages-tabs"
                assert pg.locator(menu).bounding_box()["y"] >= 0, t
            # keyboard: arrows move and wrap inside the menu
            for first, second in MENUS.values():
                pg.goto(base + PAGE_OF[first] + "#" + first)
                pg.focus("#tabl-" + first)
                pg.keyboard.press("ArrowRight")
                assert shown(pg) == [second] and pg.evaluate("location.hash") == "#" + second
                pg.keyboard.press("ArrowRight")
                assert shown(pg) == [first]
                pg.keyboard.press("ArrowLeft")
                assert shown(pg) == [second]
            # old addresses and bookmarks lead to /pages, with what the hash says
            for old, new, tab in (("dashboards", "pages#dashboards", "dashboards"), ("displays#pages", "pages#pages", "pages"),
                                  ("displays#dashboards", "pages#dashboards", "dashboards"),
                                  ("displays#pages&show=unused", "pages#pages&show=unused", "pages")):
                pg.goto(base + "about")
                pg.goto(base + old)
                pg.wait_for_url(base + new.split("&")[0] + "*")
                assert shown(pg) == [tab], old
                assert all(part in pg.url for part in new.split("&")), (old, pg.url)   # the list sort adds itself
            pg.evaluate("localStorage.clear()")   # the list remembers its filter
            # followed while already on the Displays page: only the hash changes
            pg.goto(base + "displays")
            pg.evaluate("location.hash = 'pages'")
            pg.wait_for_url(base + "pages#pages")
            assert shown(pg) == ["pages"]
            # a link into the page editor
            pg.goto(base + "displays?page=first#pages")
            pg.wait_for_url(base + "pages?page=first#pages*")
            pg.wait_for_selector(".modal.modal-editor #page-form")
            assert pg.input_value("#page-id") == "first"
            pg.goto(base + "pages")
            pg.click("#tabl-pages")
            # every action of a page or dashboard row is on screen (cards on phones, no sideways scrolling in the table)
            for t in ("dashboards", "pages"):
                pg.click(f"#tabl-{t}"); assert shown(pg) == [t]
                for b in pg.locator(f"#{t} tbody tr[data-id]").first.locator("button, a.button").all():
                    box = b.bounding_box()
                    assert box and box["x"] + box["width"] <= size["width"], (t, b.inner_text())
            # the New page button sits above the list and is on screen without scrolling the page far
            nb = pg.locator("#page-new").bounding_box(); tb = pg.locator("#pages").bounding_box()
            assert nb["y"] < tb["y"] and nb["y"] < 600 and nb["x"] + nb["width"] <= size["width"]
            # a modal opens above the tab bar and closes back into the Pages tab
            pg.click("#page-new")
            pg.click("#page-newboxes")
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
                pg.goto(base + PAGE_OF[t] + "#" + t); assert shown(pg) == [t]
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), t
                shot(pg, f"nav-tabs-{t}-{tag}")
            ctx.close()
        finally:
            br.close()


# last in this file: it adds a display, and the test above expects none
@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_used_by_chip_opens_the_display_settings(base, size):  # noqa: F811
    """A display chip on the Pages page leads to that display's settings on the Displays page."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            did = pg.evaluate("""async () => { const h = {'Content-Type': 'application/json',
              'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content};
              const name = 'chip-' + window.innerWidth;
              const d = await (await fetch('api/v1/displays', {method: 'POST', headers: h, body: JSON.stringify({name})})).json();
              const id = d.display.id;
              await fetch('api/v1/displays/' + id + '/assignment', {method: 'PUT', headers: h, body: JSON.stringify({pages: ['first']})});
              return id; }""")
            pg.goto(base + "pages")
            pg.click(f"#pages tbody tr[data-id=first] a.used-display[href*='display={did}']")
            pg.wait_for_url(base + f"displays#display={did}&section=content")
            pg.wait_for_selector(".modal #assign-form")
            # from inside the page editor too
            pg.goto(base + "pages")
            pg.click("#pages tbody tr[data-id=first] button:has-text('View')")   # a page of the configuration file
            pg.click(f"#page-usedby a.used-display[href*='display={did}']")
            pg.wait_for_url(base + f"displays#display={did}&section=content")
            pg.wait_for_selector(".modal #assign-form")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
