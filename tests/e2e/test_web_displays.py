"""The Displays page: sub-tabs (Displays / Add display), the hash, pairing switching back to the list, and no
sideways scrolling at 1280x800 and 390x844."""

from __future__ import annotations

import json
import os
import ssl
import threading
import urllib.request

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, NEW_PW, fake_display, server  # noqa: F401  (the server fixture)

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

SIZES = ({"width": 1280, "height": 800}, {"width": 390, "height": 844})
NOSCROLL = "document.documentElement.scrollWidth <= window.innerWidth"


def _login(br, base, size):
    ctx = br.new_context(viewport=size)
    pg = ctx.new_page()
    pg.goto(base + "login")
    pg.fill("#username", "admin"); pg.fill("#password", NEW_PW); pg.keyboard.press("Enter")
    try:
        pg.wait_for_url(lambda u: not u.endswith("/login"), timeout=3000)
    except Exception:  # first run in this server: admin/admin, then the forced change
        pg.fill("#password", "admin"); pg.keyboard.press("Enter")
        pg.wait_for_url(base + "password")
        pg.fill("#current", "admin"); pg.fill("#new", NEW_PW); pg.fill("#again", NEW_PW); pg.click("button[type=submit]")
        pg.wait_for_url(lambda u: not u.endswith("/password"))
    return ctx, pg


def _pair_request(https_port: int) -> None:
    sc = ssl.create_default_context(); sc.check_hostname, sc.verify_mode = False, ssl.CERT_NONE
    req = urllib.request.Request(f"https://127.0.0.1:{https_port}/api/v1/pair/start", method="POST",
                                 data=json.dumps({"hostname": "pi-hall", "cols": 80, "rows": 24}).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, context=sc, timeout=5).read()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_displays_tabs(server, size):  # noqa: F811
    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            # the server has one file-declared display with no device yet; a fresh page opens on the list
            pg.goto(base + "displays")
            assert pg.get_attribute("#tabl-displays", "aria-selected") in ("true", "false")
            # a key with a name is created on the Add tab
            pg.goto(base + "displays#add")
            assert pg.is_visible("#tab-add") and not pg.is_visible("#tab-displays")
            assert pg.get_attribute("#tabl-add", "aria-selected") == "true"
            pg.fill("#new-name", f"tabwall{size['width']}"); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            assert pg.evaluate(NOSCROLL)
            # keyboard: arrow keys move between the tabs and the hash follows
            pg.focus("#tabl-add"); pg.keyboard.press("ArrowLeft")
            assert pg.evaluate("location.hash") == "#displays"
            pg.wait_for_selector("#tab-displays", state="visible")
            assert not pg.is_visible("#tab-add")
            pg.keyboard.press("ArrowRight")
            pg.wait_for_selector("#tab-add", state="visible")
            assert pg.evaluate("location.hash") == "#add"

            # the list: one row per display, no sideways scroll
            pg.goto(base + "displays")
            assert pg.is_visible("#displays") and pg.locator("#displays tbody tr[data-id]").count() >= 2
            assert pg.evaluate(NOSCROLL)

            # pairing: approving a request switches to the list and highlights the new row
            pg.goto(base + "displays#add")
            pg.click("#window-open")
            pg.wait_for_selector("#window-state:has-text('open until')")
            _pair_request(server["https"])
            pg.wait_for_selector("#requests button[data-act=approve]", timeout=10000)
            pg.fill("#requests .req-name", f"hall-wall{size['width']}")
            pg.click("#requests button[data-act=approve]")
            pg.wait_for_selector("#tab-displays:not([hidden])")
            assert pg.evaluate("location.hash") == "#displays"
            pg.wait_for_selector("#displays tbody tr.fresh:has-text('hall-wall" + str(size['width']) + "')")
            assert pg.evaluate(NOSCROLL)
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_client_update_badge(server, size):  # noqa: F811
    """#154: a display whose client differs from the served one shows a badge and the upgrade command."""
    from tests.e2e.test_web_m10 import shot

    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "displays#add")
            name = f"upd{size['width']}"
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
            stop = threading.Event()
            fake_display(server["https"], key, stop, {"client": "ttywall-tty/0.1.0", "sha256": "c" * 64, "build": "0.1.0+cccccccccccc"})
            try:
                row = None
                for _ in range(60):
                    pg.goto(base + "displays")
                    row = pg.locator("tr", has_text=name)
                    if row.locator("[data-status]").count():
                        break
                    pg.wait_for_timeout(100)
                badge = row.locator("[data-status]")
                assert badge.get_attribute("data-status") == "update_available"
                assert badge.inner_text() == "update available"
                row.locator("details.upgrade summary").click()
                cmd = row.locator("details.upgrade").inner_text()
                assert "/client/install.sh" in cmd and "--upgrade" in cmd and "| sha256sum -c" in cmd
                assert "client build 0.1.0+cccccccccccc → " in cmd
                lines = row.locator("pre.cmd").inner_text().splitlines()  # copy-paste gives three separate commands
                assert len(lines) == 3 and lines[0].startswith("curl ") and lines[2].endswith("--upgrade")
                shot(pg, f"client-update-{size['width']}")
                assert pg.evaluate(NOSCROLL)
                # #279: this client did not offer updates; the badge leads to the dialog section, the button says so
                assert "updates not allowed on this device" in row.inner_text()
                row.locator("a.upd-link").click()
                pg.wait_for_selector("#asec-update", state="visible")
                assert "&section=update" in pg.evaluate("location.hash")
                panel = pg.locator(f"#asec-update [data-upd]:not([hidden])")
                assert panel.count() == 1 and "--allow-updates" in panel.inner_text()
                shot(pg, f"client-update-section-{size['width']}")
                assert pg.evaluate(NOSCROLL)
                panel.locator("button[data-update-client]").click()
                pg.wait_for_selector("#asec-update [data-upd]:not([hidden]) p.upd-state", timeout=10000)
                assert "not allowed on this device" in pg.inner_text("#asec-update [data-upd]:not([hidden])")
                shot(pg, f"client-update-refused-{size['width']}")
            finally:
                stop.set()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_network_checks_line(server, size):  # noqa: F811
    """#310: the network checks a display reports in its S frame show under its state, a failed one marked."""
    from tests.e2e.test_web_m10 import shot

    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "displays#add")
            name = f"net{size['width']}"
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
            stop = threading.Event()
            net = {"clock": True, "gateway": False, "dns": True, "link": "eth0 up, ethernet 1000 Mb/s",
                   "clock_source": "systemd-timesyncd", "clock_synced_ago": 125}
            fake_display(server["https"], key, stop, status={"screen": "on", "net": net})
            try:
                line = None
                for _ in range(60):
                    pg.goto(base + "displays")
                    line = pg.locator("tr", has_text=name).locator(".sub.net")
                    if line.count():
                        break
                    pg.wait_for_timeout(100)
                text = line.inner_text()
                assert text.startswith("eth0 up, ethernet 1000 Mb/s")
                assert "clock ok" in text and "gateway FAILED" in text and "dns ok" in text
                assert line.locator(".warn-text").inner_text() == "gateway FAILED"
                assert "time by systemd-timesyncd, synced 2m ago" in text  # #391
                shot(pg, f"net-checks-{size['width']}")
                assert pg.evaluate(NOSCROLL)
            finally:
                stop.set()
            # once the display is offline its last checks are old news: the line goes
            for _ in range(60):
                pg.goto(base + "displays")
                if pg.locator("tr", has_text=name).locator(".badge.bad").count():
                    break
                pg.wait_for_timeout(200)
            assert pg.locator("tr", has_text=name).locator(".sub.net").count() == 0
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_clock_off_line(server, size):  # noqa: F811
    """#278: a display whose reported time is 10 minutes behind is flagged on the Displays page."""
    import time

    from tests.e2e.test_web_m10 import shot

    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "displays#add")
            name = f"clk{size['width']}"
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
            stop = threading.Event()
            fake_display(server["https"], key, stop, status={"screen": "on", "time": time.time() - 600})
            try:
                line = None
                for _ in range(60):
                    pg.goto(base + "displays")
                    line = pg.locator("tr", has_text=name).locator(".clock-off")
                    if line.count():
                        break
                    pg.wait_for_timeout(100)
                assert line.inner_text().startswith("clock behind by 10m")
                shot(pg, f"clock-off-{size['width']}")
                assert pg.evaluate(NOSCROLL)
            finally:
                stop.set()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_console_rotation_shown(server, size):  # noqa: F811
    """#147: a display whose console is turned shows it beside its size."""
    from tests.e2e.test_web_m10 import shot

    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "displays#add")
            name = f"tall{size['width']}"
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
            stop = threading.Event()
            fake_display(server["https"], key, stop, {"cols": 135, "rows": 120, "rotate": 1})
            try:
                row = None
                for _ in range(60):
                    pg.goto(base + "displays")
                    row = pg.locator("tr", has_text=name)
                    if "turned" in row.inner_text():
                        break
                    pg.wait_for_timeout(100)
                assert "135x120 · portrait (turned 90°)" in row.inner_text()
                shot(pg, f"console-rotate-{size['width']}")
                assert pg.evaluate(NOSCROLL)
            finally:
                stop.set()
        finally:
            br.close()
