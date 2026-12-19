"""Issue #299 in a real browser at 1280x800 and 390x844: the "Not used" filter offers to delete the unused pages in view as
one change, and the used-by chips open the dashboard, display settings or schedule itself."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_m10 import CHROMIUM
from tests.e2e.test_web_sortable_lists import base  # noqa: F401
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _csrf_put(pg, path, doc):
    return pg.evaluate("""([p, d]) => { const t = document.querySelector('meta[name=csrf-token]'); return fetch('/api/v1/' + p,
      {method: 'PUT', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': t ? t.content : ''}, body: JSON.stringify(d)}).then(r => r.status); }""",
                       [path, doc])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_chips_open_the_object(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays#pages")
            pg.wait_for_selector("#pages tbody tr[data-id]", state="attached")
            assert pg.get_attribute("#pages tbody tr[data-id='mid'] a.used-dashboard >> nth=0", "href") == "#dashboards&edit=dash10"
            pg.click("#pages tbody tr[data-id='mid'] a.used-dashboard >> nth=0")
            pg.wait_for_selector("#dash-box:not([hidden])")
            assert pg.input_value("#dash-id") == "dash10"
            shot(pg, f"chip-dashboard-{tag}")
            pg.click("#dash-cancel")
            assert pg.evaluate("location.hash") == "#dashboards"
            # the same links opened cold (a new tab, a pasted URL): the list sort must not eat them first
            pg.goto(base + "displays#dashboards&edit=dash2")
            pg.wait_for_selector("#dash-box:not([hidden])")
            assert pg.input_value("#dash-id") == "dash2"
            pg.goto(base + "schedules#schedule=sched2")
            pg.wait_for_selector("#sched-box:not([hidden])")
            assert pg.evaluate("location.hash") == ""
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_bulk_delete_unused(base, size, request):  # noqa: F811
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays#pages")
            pg.wait_for_selector("#pages tbody tr[data-id]", state="attached")
            doc = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}
            for n in ("tmp-" + tag + "-a", "tmp-" + tag + "-b"):
                assert _csrf_put(pg, "pages/" + n, doc) in (200, 201)
            pg.reload()
            pg.wait_for_selector("#pages tbody tr[data-id]", state="attached")
            assert pg.is_hidden("#page-delunused")
            pg.click("#page-chips [data-chip='unused']")
            assert pg.is_visible("#page-delunused")
            assert pg.is_disabled("#page-delunused")   # nothing picked yet
            a, b = "tmp-" + tag + "-a", "tmp-" + tag + "-b"
            pg.check(f"#pages tr[data-id='{a}'] input.page-pick")   # #336: pick a, try all/none, keep b
            pg.click("#page-pickall")
            assert pg.is_checked(f"#pages tr[data-id='{b}'] input.page-pick")
            pg.click("#page-pickall")
            assert not pg.is_checked(f"#pages tr[data-id='{b}'] input.page-pick")
            pg.check(f"#pages tr[data-id='{a}'] input.page-pick")
            assert "1 picked page" in pg.inner_text("#page-delunused")
            assert not pg.is_visible("#pages tr[data-id='mid']")   # a used page is out of the "Not used" view, cards too
            shot(pg, f"bulk-delete-{tag}")
            pg.click("#page-delunused")
            pg.wait_for_selector("dialog[open], [role=dialog], [role=alertdialog]")
            shot(pg, f"bulk-delete-confirm-{tag}")
            assert "tmp-" in pg.inner_text("[role=dialog], [role=alertdialog]")
            pg.click("[role=dialog] button:has-text('Delete'), [role=alertdialog] button:has-text('Delete')")
            pg.wait_for_selector(f"#pages tr[data-id='{a}']", state="detached")
            pg.wait_for_selector("#pages tbody tr[data-id]", state="attached")
            ids = pg.eval_on_selector_all("#pages tbody tr[data-id]", "rs => rs.map(r => r.dataset.id)")
            assert a not in ids and b in ids and "zeta" in ids   # picked gone, unpicked kept
            assert "mid" in ids
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            ctx.close()
        finally:
            br.close()
