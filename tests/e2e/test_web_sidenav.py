"""One side menu for every page that has one (#756): vertical on wide screens; on phones one scrolling row, or
a select when there are more than four entries. Hash deep links, keyboard, Pages as its own entry, a path prefix. ``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_theme_view import CHROMIUM, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

SIZES = ({"width": 1280, "height": 800}, {"width": 1920, "height": 1080}, {"width": 390, "height": 844})
IDS = ["desktop", "wide", "phone"]
SETTINGS = ("general", "display-defaults", "display-connection", "users", "sign-in", "tokens", "viewer-keys", "mqtt",
            "webhooks", "backup", "import-export")
ALERTS = ("flashing", "ack-mute", "overrides", "rules")


def shown(pg):
    pg.wait_for_timeout(150)
    return [p for p in pg.evaluate("[...document.querySelectorAll('[data-tabpanel]')].filter(p => !p.hidden).map(p => p.dataset.tabpanel)")]


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_side_menu(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    vertical = size["width"] >= 900
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "settings")
            assert [a.get_attribute("data-tab") for a in pg.locator("#settings-tabs a[data-tab]").all()] == list(SETTINGS)
            assert pg.locator("#settings-tabs a:not([data-tab])").all_text_contents() == ["History", "About and log"]
            assert pg.locator("#settings-tabs .sidegrp").all_text_contents() == ["Server", "Access", "Integrations", "Data", "About"]
            nav = pg.locator("#settings-tabs")
            tablist = nav.locator("[role=tablist]")
            assert tablist.get_attribute("aria-orientation") == ("vertical" if vertical else "horizontal")
            picker = pg.locator("select.sidenav-select")
            assert nav.is_visible() == vertical and picker.is_visible() != vertical
            assert shown(pg) == ["general"]
            for t in SETTINGS:
                pg.goto(base + "settings#" + t); pg.reload()
                assert shown(pg) == [t], t
                assert pg.locator(f"#tabl-{t}").get_attribute("aria-selected") == "true"
                assert picker.input_value() == "#" + t
            # the old users page and hash still land on Users; tokens and keys have their own entries
            pg.goto(base + "users")
            assert pg.url.endswith("/settings#users") and shown(pg) == ["users"]
            assert pg.locator("#tab-users #users-table").count() == 1
            assert pg.locator("#tab-tokens #token-add").count() == 1 and pg.locator("#tab-viewer-keys #vk-add").count() == 1
            assert pg.locator("#tab-tokens #tokens-table").count() == 1 and pg.locator("#tab-viewer-keys #vk-note").count() == 1
            if vertical:   # menu on the left, panel on the right, menu stays in view
                pg.goto(base + "settings#mqtt")
                n, panel = nav.bounding_box(), pg.locator("#tab-mqtt").bounding_box()
                assert n["x"] + n["width"] <= panel["x"] + 1 and abs(n["y"] - panel["y"]) < 80
                ys = [a.bounding_box()["y"] for a in pg.locator("#settings-tabs a").all()]  # the page links too
                assert ys == sorted(ys) and len(set(ys)) == len(ys)
                # the long labels fit on one line, and each panel's heading starts level with the first entry
                for a in pg.locator("#settings-tabs a").all():
                    assert a.bounding_box()["height"] < 45
                for t in SETTINGS:
                    pg.goto(base + "settings#" + t); pg.reload(); shown(pg)
                    top = pg.evaluate(f"document.querySelector('#tab-{t} h2').getBoundingClientRect().top")
                    assert abs(top - nav.bounding_box()["y"]) < 2, t
                # the sticky menu stays in view while the panel scrolls: choosing an entry while scrolled down shows the panel's top
                pg.goto(base + "settings#users"); shown(pg)
                pg.evaluate("document.querySelector('#tab-users').style.minHeight = '2000px'; window.scrollTo(0, 120)")
                assert pg.evaluate("scrollY") == 120 and nav.bounding_box()["y"] >= 0
                pg.click("#tabl-tokens"); shown(pg)
                assert pg.evaluate("scrollY") == 0
                # keyboard: the arrows move between the sections; History and About are the next Tab stops
                pg.goto(base + "settings#general"); pg.focus("#tabl-general")
                pg.keyboard.press("ArrowDown"); assert shown(pg) == ["display-defaults"]
                pg.keyboard.press("End"); assert shown(pg) == ["import-export"]
                pg.keyboard.press("ArrowDown"); assert shown(pg) == ["general"]
                pg.keyboard.press("ArrowUp"); assert shown(pg) == ["import-export"]
                pg.keyboard.press("Home"); assert shown(pg) == ["general"]
                pg.keyboard.press("Tab")
                assert pg.evaluate("document.activeElement.textContent") == "History"
                pg.keyboard.press("Enter")
                pg.wait_for_url(base + "history")
                assert pg.inner_text("main > h1") == "Settings"
            else:   # thirteen entries: a select, the page does not scroll sideways
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
                pg.goto(base + "settings"); picker.select_option("#users")
                assert shown(pg) == ["users"] and pg.url.endswith("#users")
                picker.select_option("history")
                pg.wait_for_url(base + "history")
                assert picker.input_value() == "history"
                picker.select_option("settings#mqtt")
                pg.wait_for_url(base + "settings#mqtt")
                assert shown(pg) == ["mqtt"] and picker.input_value() == "#mqtt"
                pg.go_back()
                pg.wait_for_url(base + "history")
                assert picker.input_value() == "history"
            pg.goto(base + "settings#general")
            # no unlabelled controls in the menu or panels
            assert pg.evaluate("""() => [...document.querySelectorAll('main button, main input, main select, main textarea')].filter(e => e.type !== 'hidden'
              && !(e.labels && e.labels.length) && !e.getAttribute('aria-label') && !e.textContent.trim() && !e.title && !e.value).length""") == 0
            shot(pg, f"sidenav-settings-{tag}")
            pg.goto(base + "settings#tokens"); shot(pg, f"sidenav-tokens-{tag}")
            for path, tabs in (("alerts", ALERTS),):
                pg.goto(base + path)
                assert pg.locator("#alerts-tabs [role=tablist]").get_attribute("aria-orientation") == ("vertical" if vertical else "horizontal")
                assert pg.locator("#alerts-tabs").is_visible() and pg.locator("select.sidenav-select").count() == 0
                if vertical:   # "Acknowledge and mute" is the longest label: still one line
                    assert pg.locator("#tabl-ack-mute").bounding_box()["height"] < 45
                for t in tabs:
                    pg.goto(base + f"{path}#{t}"); pg.reload()
                    assert shown(pg) == [t]
                shot(pg, f"sidenav-alerts-{tag}")
            pg.goto(base + "displays#dashboards"); shot(pg, f"sidenav-displays-{tag}")
            assert pg.locator("#pages-tabs [role=tablist]").get_attribute("aria-orientation") == ("vertical" if vertical else "horizontal")
            assert pg.errors == []
        finally:
            br.close()


def menu(pg):
    """(labels of the visible side menu, the chosen one), without counts."""
    return tuple(pg.evaluate("""() => { const n = [...document.querySelectorAll('nav.sidemenu:not([hidden])')];
      if (n.length !== 1) return [n.length, null];
      const t = a => a.firstChild.textContent.trim(), on = n[0].querySelector('a.on');
      return [[...n[0].querySelectorAll('a')].map(t), on && t(on)]; }"""))


def marked(pg):
    return pg.evaluate("document.querySelector('nav.mainnav a[aria-current=page]').dataset.entry")


DISPLAYS = ["Displays", "Add display", "Walls", "Schedules"]
PAGES = ["Pages", "Dashboards", "Themes"]


@pytest.mark.parametrize("size", (SIZES[0], SIZES[2]), ids=("desktop", "phone"))
def test_displays_and_pages(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            for url, entry, labels, on in (
                    ("displays#pages", "Pages", PAGES, "Pages"), ("displays#dashboards", "Pages", PAGES, "Dashboards"),
                    ("themes", "Pages", PAGES, "Themes"), ("displays#displays", "Displays", DISPLAYS, "Displays"),
                    ("displays#add", "Displays", DISPLAYS, "Add display"), ("walls", "Displays", DISPLAYS, "Walls"),
                    ("schedules", "Displays", DISPLAYS, "Schedules"),
                    # old addresses
                    ("pages", "Pages", PAGES, "Pages"), ("dashboards", "Pages", PAGES, "Dashboards"),
                    ("displays#pages&sort=boxes&dir=descending", "Pages", PAGES, "Pages")):
                pg.goto(base + url); pg.reload()
                pg.wait_for_timeout(150)
                assert menu(pg) == (labels, on), url
                assert marked(pg) == entry and pg.inner_text("main > h1") == entry, url
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), url
                assert pg.evaluate("""() => { const a = document.querySelector('nav.sidemenu:not([hidden]) a.on'),
                  r = a.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; }"""), url
                shot(pg, f"sidenav-{url.split('&')[0].replace('#', '-')}-{tag}")
            # from the Displays entry to the Pages entry without a reload, and the keyboard inside the menu
            pg.goto(base + "displays")
            if size["width"] < 760:
                pg.click("#nav-toggle")
            pg.click("nav.mainnav a[data-entry=Pages]")
            pg.wait_for_timeout(150)
            assert menu(pg) == (PAGES, "Pages") and pg.title() == "Pages - ttywall" and pg.is_visible("#tab-pages")
            # the page help follows the entry
            if size["width"] >= 760:
                pg.click("#help-toggle")
                assert pg.inner_text("#help-title") == "Help: Pages"
                assert pg.locator("[data-help]:visible").evaluate_all("l => l.map(e => e.dataset.help)") == ["Pages"]
                pg.click("#help-close")
            pg.focus("#tabl-pages")
            pg.keyboard.press("ArrowDown"); assert shown(pg) == ["dashboards"]
            pg.keyboard.press("ArrowDown"); assert shown(pg) == ["pages"]   # never into the Displays menu
            pg.keyboard.press("Tab")
            assert pg.evaluate("document.activeElement.getAttribute('href')") == "themes"
            pg.keyboard.press("Enter")
            pg.wait_for_url(base + "themes")
            # a count the page changes is changed in the menu too
            count = pg.locator("nav.sidemenu [data-count=themes]")
            assert int(count.inner_text()) == pg.locator("#themes tbody tr[data-id]").count() > 0
            pg.click("nav.sidemenu a[href='displays#dashboards']")
            pg.wait_for_url(base + "displays#dashboards")
            pg.wait_for_timeout(150)
            assert shown(pg) == ["dashboards"] and menu(pg) == (PAGES, "Dashboards")
            assert pg.errors == []
        finally:
            br.close()


def test_path_prefix_and_light_theme(base):  # noqa: F811
    """Every side menu link is relative, so it stays under a prefix such as Home Assistant ingress."""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, SIZES[0])
            pg.emulate_media(color_scheme="light")
            for url in ("displays#pages", "walls", "schedules", "themes", "history", "about", "settings", "alerts"):
                pg.goto(base + url)
                hrefs = pg.evaluate("[...document.querySelectorAll('nav.sidemenu a')].map(a => a.getAttribute('href'))")
                assert hrefs and not [h for h in hrefs if h.startswith("/") or "://" in h], (url, hrefs)
                shot(pg, f"sidenav-light-{url.replace('#', '-')}")
            assert pg.errors == []
        finally:
            br.close()
