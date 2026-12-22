"""Issue #230 in a real browser at 1280x800 and 390x844: Rename on the source, dashboard, theme and schedule lists shows
what will change before it does it."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sortable_lists import base  # noqa: F401  (fixture: dashboards, schedules)
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def rename(pg, row, new, expect, tag):
    pg.click(f"{row} button:has-text('Rename')")
    pg.fill(".modal input", new)
    pg.click(".modal button:has-text('Next')")
    pg.wait_for_selector(".modal p")
    assert expect in pg.inner_text(".modal")
    shot(pg, f"rename-{new}-{tag}")
    with pg.expect_navigation():
        pg.click(".modal-actions button:has-text('Rename')")


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_rename_from_the_lists(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            api = "([m, u, b]) => fetch(u, {method: m, headers: {'Content-Type': 'application/json', 'X-CSRF-Token': " \
                  "document.querySelector('meta[name=csrf-token]').content}, body: b}).then(r => r.status)"
            pg.goto(base + "sources")
            assert pg.evaluate(api, ["POST", "api/v1/plugins",
                                     f'{{"id": "clk-{tag}", "type": "clock", "config": {{}}}}']) == 201
            pg.reload()
            rename(pg, f"tr[data-id='clk-{tag}']", f"new-{tag}", "Nothing else names it", tag)
            pg.wait_for_selector(f"tr[data-id='new-{tag}']")
            pg.goto(base + "displays#dashboards")
            old = "night" if tag == "desktop" else "Day"
            rename(pg, f"#dashboards tbody tr[data-id='{old}']", f"dash-{tag}", "becomes", tag)
            pg.wait_for_selector(f"#dashboards tbody tr[data-id='dash-{tag}']")
            pg.goto(base + "schedules")
            old = "sched10" if tag == "desktop" else "sched2"
            rename(pg, f"#schedules tbody tr[data-id='{old}']", f"s-{tag}", "becomes", tag)
            pg.wait_for_selector(f"#schedules tbody tr[data-id='s-{tag}']")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            shot(pg, f"rename-schedules-{tag}")
            assert not pg.errors, pg.errors
            ctx.close()
        finally:
            br.close()
