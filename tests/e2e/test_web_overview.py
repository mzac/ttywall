"""The Overview page of issue #758 in a real browser at 1280x800 and 390x844: tiles as links, MQTT state, display rows
with Open, live updates that keep the focus and the scroll position, the viewer, the light theme and an empty install.
``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots. Skipped without chromium."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, ROOT
from tests.e2e.test_web_theme_view import IDS, SIZES, shot
from tests.e2e.test_web_top_bar import PW, fits, sign_in, start

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture
def server(tmp_path):
    proc, url, env = start(tmp_path, PW)

    def cli(*args, **extra):
        subprocess.run([sys.executable, "-m", "ttywall", *args, "--data-dir", str(tmp_path / "data")]
                       if args[0] == "users" else
                       [sys.executable, "-m", "ttywall", "config", "--data-dir", str(tmp_path / "data"), *args],
                       check=True, cwd=ROOT, env={**env, **extra}, capture_output=True)

    yield url, cli
    proc.terminate()
    proc.wait(10)


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_overview_and_live_update(server, size):
    url, cli = server
    tag = "phone" if size["width"] < 760 else "desktop"
    cli("display", "add", "living-room")
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = sign_in(br, url, size)
            pg.wait_for_selector("#displays tbody tr[data-id=living-room]")
            for tile, href in (("problems", "problems"), ("sources", "sources"), ("displays", "displays"),
                               ("mqtt", "settings#mqtt")):
                assert pg.get_attribute(f"#tile-{tile}", "href") == href
            assert pg.inner_text("#t-mqtt") == "not configured"
            row = pg.locator("#displays tbody tr[data-id=living-room]")
            assert row.locator("a", has_text="Open").get_attribute("href") == "view?display=living-room"
            fits(pg, size)
            shot(pg, f"overview-{tag}")
            # focus and scroll stay where they are while rows and tiles change
            pg.set_viewport_size({"width": size["width"], "height": 400})
            pg.focus("#sources button.srcopen[data-source=demo]")
            pg.evaluate("window.scrollTo(0, 150); window.kept = document.activeElement")
            y = pg.evaluate("window.scrollY")
            assert y > 0
            cli("display", "add", "office")
            cli("set", "mqtt", "{host: 192.0.2.10, instance: ttywall}")
            pg.wait_for_selector("#displays tbody tr[data-id=office]", timeout=40000)
            pg.wait_for_function("document.getElementById('t-mqtt').textContent === 'disconnected'", timeout=40000)
            assert pg.inner_text("#t-displays").replace(" ", "") == "0/2"
            assert pg.evaluate("document.activeElement === window.kept && window.kept.isConnected")
            assert pg.evaluate("window.scrollY") == y
            pg.set_viewport_size(size)
            fits(pg, size)
            pg.evaluate("document.documentElement.dataset.theme = 'light'")
            shot(pg, f"overview-light-{tag}")
            pg.click("#tile-sources")
            pg.wait_for_url(url + "sources")
            assert not pg.errors, pg.errors
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_viewer_and_empty_install(server, size):
    url, cli = server
    tag = "phone" if size["width"] < 760 else "desktop"
    cli("users", "add", "vera", "--role", "viewer", "--from-env", "VERA", VERA=PW)
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = sign_in(br, url, size, "vera")
            assert pg.locator("main a").evaluate_all("l => l.map(a => a.getAttribute('href'))") == ["problems"]
            assert "no displays" in pg.inner_text("#displays") and pg.inner_text("#t-dispnote") == "no displays yet"
            fits(pg, size)
            shot(pg, f"overview-empty-viewer-{tag}")
            ctx.close()
            ctx, pg = sign_in(br, url, size)
            assert pg.locator("#displays a", has_text="Add a display").get_attribute("href") == "displays#add"
            fits(pg, size)
            shot(pg, f"overview-empty-{tag}")
            assert not pg.errors, pg.errors
            ctx.close()
        finally:
            br.close()
