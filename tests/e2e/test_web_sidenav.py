"""Settings, Displays and Alerts share one side menu: vertical on wide screens, one scrolling row on phones;
hash deep links, keyboard, the three Users-and-access entries. ``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_theme_view import CHROMIUM, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

SIZES = ({"width": 1280, "height": 800}, {"width": 1920, "height": 1080}, {"width": 390, "height": 844})
IDS = ["desktop", "wide", "phone"]
SETTINGS = ("general", "backup", "import-export", "mqtt", "users", "webhooks", "tokens", "viewer-keys")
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
            assert [a.get_attribute("data-tab") for a in pg.locator("#settings-tabs a").all()] == list(SETTINGS)
            nav = pg.locator("#settings-tabs")
            assert nav.get_attribute("role") == "tablist"
            assert nav.get_attribute("aria-orientation") == ("vertical" if vertical else "horizontal")
            assert shown(pg) == ["general"]
            for t in SETTINGS:
                pg.goto(base + "settings#" + t); pg.reload()
                assert shown(pg) == [t], t
                assert pg.locator(f"#tabl-{t}").get_attribute("aria-selected") == "true"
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
                ys = [a.bounding_box()["y"] for a in pg.locator("#settings-tabs a").all()]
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
                pg.evaluate("document.body.style.paddingBottom = '2000px'; window.scrollTo(0, 120)")
                assert pg.evaluate("scrollY") == 120 and nav.bounding_box()["y"] >= 0
                pg.click("#tabl-tokens"); shown(pg)
                assert pg.evaluate("scrollY") == 0
            else:   # one row, scrolls sideways, the page itself does not
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
            # keyboard
            pg.goto(base + "settings#general"); pg.focus("#tabl-general")
            pg.keyboard.press("ArrowDown"); assert shown(pg) == ["backup"]
            pg.keyboard.press("End"); assert shown(pg) == ["viewer-keys"]
            pg.keyboard.press("ArrowDown"); assert shown(pg) == ["general"]
            pg.keyboard.press("ArrowUp"); assert shown(pg) == ["viewer-keys"]
            pg.keyboard.press("Home"); assert shown(pg) == ["general"]
            # no unlabelled controls in the menu or panels
            assert pg.evaluate("""() => [...document.querySelectorAll('main button, main input, main select, main textarea')].filter(e => e.type !== 'hidden'
              && !(e.labels && e.labels.length) && !e.getAttribute('aria-label') && !e.textContent.trim() && !e.title && !e.value).length""") == 0
            shot(pg, f"sidenav-settings-{tag}")
            pg.goto(base + "settings#tokens"); shot(pg, f"sidenav-tokens-{tag}")
            for path, tabs in (("alerts", ALERTS),):
                pg.goto(base + path)
                assert pg.locator("#alerts-tabs").get_attribute("aria-orientation") == ("vertical" if vertical else "horizontal")
                if vertical:   # "Acknowledge and mute" is the longest label: still one line
                    assert pg.locator("#tabl-ack-mute").bounding_box()["height"] < 45
                for t in tabs:
                    pg.goto(base + f"{path}#{t}"); pg.reload()
                    assert shown(pg) == [t]
                shot(pg, f"sidenav-alerts-{tag}")
            pg.goto(base + "displays#dashboards"); shot(pg, f"sidenav-displays-{tag}")
            assert pg.locator("#displays-tabs").get_attribute("aria-orientation") == ("vertical" if vertical else "horizontal")
            assert pg.errors == []
        finally:
            br.close()
