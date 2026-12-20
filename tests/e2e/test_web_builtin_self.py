"""#461: the built-in self source is a read-only row on the Sources page; Make editable stores it."""

from __future__ import annotations

import os

import pytest

from tests.e2e.test_web_theme_view import CHROMIUM, IDS, SIZES, base, login, shot  # noqa: F401  (base is a fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def test_builtin_row_then_make_editable(base):  # noqa: F811
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for size, tag in zip(SIZES, IDS):
                if tag == "phone":
                    continue
                ctx, pg = login(br, base, size)
                pg.goto(base + "sources")
                assert pg.locator('#sources-body tr[data-id="self"][data-builtin]').is_visible()
                shot(pg, f"sources-builtin-{tag}")
                ctx.close()
            tag = "phone"
            ctx, pg = login(br, base, SIZES[1])
            pg.goto(base + "sources")
            row = pg.locator('#sources-body tr[data-id="self"]')
            assert row.count() == 1 and row.get_attribute("data-builtin") == "yes"
            assert "built-in" in row.inner_text()
            assert row.locator('button[data-act="edit"]').count() == 0
            assert row.locator('a[href="/settings#g-selfsource"]').is_visible()
            shot(pg, f"sources-builtin-{tag}")
            row.locator('button[data-act="builtin-edit"]').click()
            pg.get_by_role("button", name="Make editable").last.click()
            pg.wait_for_selector('#sources-body tr[data-id="self"]:not([data-builtin])')
            row = pg.locator('#sources-body tr[data-id="self"]')
            assert row.count() == 1 and row.get_attribute("data-origin") == "ui"
            assert row.locator('button[data-act="edit"]').is_visible()
            shot(pg, f"sources-editable-{tag}")
            assert not pg.errors
        finally:
            br.close()
