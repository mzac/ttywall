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
            assert cell("zeta").strip() == "Not used"
            assert "dashboard Day" in cell("Alpha")
            assert "dashboard dash10" in cell("mid") and "dashboard dash2" in cell("mid")
            assert "Not used" not in cell("mid")
            assert pg.locator("#pages .badge.unused").count() == 1
            assert pg.get_attribute("#pages tbody tr[data-id='mid'] a.used-dashboard >> nth=0", "href") == "#dashboards&edit=dash10"
            api = pg.evaluate("fetch('/api/v1/pages').then(r => r.json())")
            by = {r["id"]: r["used_by"] for r in api["pages"]}
            assert by["zeta"] == []
            assert by["page2"] == [{"kind": "dashboard", "id": "night", "detail": "dashboard night"}]
            shot(pg, f"pages-used-by-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            # the "Not used (N)" chip shows only the pages nothing refers to
            chip = pg.locator("#page-chips [data-chip='unused']")
            assert "(1)" in chip.inner_text()
            chip.click()
            shown = pg.eval_on_selector_all("#pages tbody tr[data-id]:not([hidden])", "rs => rs.map(r => r.dataset.id)")
            assert shown == ["zeta"]
            shot(pg, f"pages-not-used-{tag}")
            pg.click("#page-chips [data-chip='all']")
            # the page editor says the same at the top
            pg.click("#pages tbody tr[data-id='mid'] button:has-text('Edit')")
            assert "dashboard dash10" in pg.inner_text("#page-usedby")
            ctx.close()
        finally:
            br.close()
