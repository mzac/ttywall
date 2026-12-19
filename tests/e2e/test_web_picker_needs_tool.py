"""The source picker's "needs <program>" badge (#253) in a real browser, at desktop and phone size."""

from __future__ import annotations

import shutil

from tests.e2e.test_web_m10 import CHROMIUM, NEW_PW, free_port, server, shot, sync_playwright  # noqa: F401


def test_needs_tool_badge(server):  # noqa: F811
    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            for name, vp in (("desktop", {"width": 1280, "height": 800}), ("phone", {"width": 390, "height": 844})):
                pg = br.new_context(viewport=vp).new_page()
                pg.goto(base + "login")
                pg.fill("#username", "admin")
                first = name == "desktop"
                pg.fill("#password", "admin" if first else NEW_PW)
                pg.click("button[type=submit]")
                if first:
                    pg.wait_for_url(base + "password")
                    pg.fill("#current", "admin"); pg.fill("#new", NEW_PW); pg.fill("#again", NEW_PW)
                    pg.click("button[type=submit]")
                pg.wait_for_url(base)
                pg.goto(base + "sources")
                pg.click("#new-source")
                pg.wait_for_selector(".sp-search")
                pg.fill(".sp-search", "talos")
                tile = pg.locator(".sp-tile[data-type='talos']")
                tile.wait_for()
                assert (tile.locator(".sp-badge-need").count() == 1) == (shutil.which("talosctl") is None)
                if shutil.which("talosctl") is None:
                    assert tile.locator(".sp-badge-need").inner_text() == "needs talosctl"
                shot(pg, f"picker-needs-tool-{name}")
                tile.click()
                pg.wait_for_selector("#source-form")
                if shutil.which("talosctl") is None:
                    assert "talosctl was not found" in pg.inner_text("#source-form")
                shot(pg, f"picker-needs-tool-form-{name}")
                pg.context.close()
        finally:
            br.close()
