"""Issue #220 in a real browser at 1280x800 and 390x844: the Pages list says where each page is used (dashboards,
displays, schedules) and marks pages used nowhere with a "not used" badge; the API carries the same as ``used_by``."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sortable_lists import base  # noqa: F401  (fixture: pages zeta unused, mid in two dashboards)
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_pages_used_by(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays#pages")
            pg.wait_for_selector("#pages tbody tr[data-id]")
            cell = lambda pid: pg.inner_text(f"#pages tbody tr[data-id='{pid}'] td[data-label='Used by']")  # noqa: E731
            assert cell("zeta").strip() == "not used"
            assert "dashboard: Day" in cell("Alpha")
            assert "dashboards: dash10, dash2" in cell("mid")
            assert "not used" not in cell("mid")
            assert pg.locator("#pages .badge.unused").count() == 1
            api = pg.evaluate("fetch('/api/v1/pages').then(r => r.json())")
            by = {r["id"]: r["used_by"] for r in api["pages"]}
            assert by["zeta"] == {"dashboards": [], "displays": [], "schedules": []}
            assert by["page2"]["dashboards"] == ["night"]
            shot(pg, f"pages-used-by-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            ctx.close()
        finally:
            br.close()
