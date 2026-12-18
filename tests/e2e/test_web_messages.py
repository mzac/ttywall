"""The Messages page (#130) in a real browser: post, list, delete, the form fields, no sideways scroll, at 1280x800
and 390x844. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots (LOOK at them)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, Watch, free_port, shot
from tests.e2e.test_web_m11 import fake_display

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-admin-password-130"
SIZES = ({"width": 1280, "height": 800}, {"width": 390, "height": 844})


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2emsg")
    http, https = free_port(), free_port()
    cfg = tmp / "cfg.yaml"
    box = [{"widget": "problems", "at": [0, 0, 12, 12]}]
    cfg.write_text(yaml.safe_dump({
        "server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"}, "timezone": "UTC"},
        "displays": {"wall": {}, "desk": {}},
        "dashboards": {"ops": {"pages": ["main"]}},
        "pages": {"main": {"title": "Main", "boxes": box}, "second": {"title": "Second", "boxes": box},
                  "radar": {"title": "Radar", "boxes": box}},
        "plugins": [{"id": "demo", "type": "selftest", "interval": "2s",
                     "items": [{"key": "demo/disk", "title": "Demo disk", "severity": "crit", "detail": "full"}]}],
    }))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env["TTYWALL_NO_DROP"] = "1"
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "ttywall", "--config", str(cfg), "--data-dir", str(tmp / "data")],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{http}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(base + "livez", timeout=1).read()
            break
        except OSError:
            time.sleep(0.05)
    else:
        proc.kill()
        pytest.fail("server did not start: " + (tmp / "server.log").read_text())
    yield {"base": base, "https": https, "tmp": tmp}
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


def _login(br, base, size):
    ctx = br.new_context(viewport=size)
    pg = ctx.new_page()
    pg.goto(base + "login")
    pg.fill("#username", "admin"); pg.fill("#password", PW); pg.keyboard.press("Enter")
    try:
        pg.wait_for_url(lambda u: not u.endswith("/login"), timeout=3000)
    except Exception:
        pg.fill("#password", "admin"); pg.keyboard.press("Enter")
        pg.wait_for_url(base + "password")
        pg.fill("#current", "admin"); pg.fill("#new", PW); pg.fill("#again", PW); pg.click("button[type=submit]")
        pg.wait_for_url(lambda u: not u.endswith("/password"))
    return ctx, pg


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_messages_page(server, size):
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            w = Watch(pg)
            pg.goto(base + "messages")
            assert pg.locator("nav a.on").inner_text() == "Messages"
            pg.wait_for_selector("#msg-table tbody td.empty")
            shot(pg, f"messages-empty-{tag}")
            targets = pg.locator("#msg-target option").evaluate_all("els => els.map(e => e.value)")
            assert targets == ["all", "display:desk", "display:wall", "dashboard:ops"]
            pg.fill("#msg-text", "Dinner's ready")
            pg.fill("#msg-title", "Kitchen")
            pg.click("#msg-form button[type=submit]")
            pg.wait_for_selector("#msg-table tbody tr:has-text('Kitchen: Dinner')")
            pg.fill("#msg-text", "Change window 22:00 to 23:00")
            pg.select_option("#msg-severity", "warn")
            pg.select_option("#msg-target", "display:wall")
            pg.select_option("#msg-ttl", "until")
            assert pg.is_visible("#msg-until")
            pg.click("#msg-form button[type=submit]")                    # no time chosen: refused in the browser
            assert "pick the time" in pg.inner_text("#form-error")
            pg.select_option("#msg-ttl", "14400")
            pg.click("#msg-form button[type=submit]")
            pg.wait_for_selector("#msg-table tbody tr:has-text('display wall')")
            assert pg.locator("#msg-table tbody tr").count() == 2
            pg.fill("#msg-text", "<script>window.hacked=1</script>\x1b[31m")
            pg.click("#msg-form button[type=submit]")
            pg.wait_for_selector("#msg-table tbody tr:has-text('<script>')")
            assert pg.evaluate("window.hacked") is None
            shot(pg, f"messages-list-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            pg.locator("#msg-table tbody tr", has_text="Kitchen").locator("button:has-text('Delete')").click()
            pg.wait_for_selector("#msg-table tbody tr:has-text('Kitchen')", state="detached")
            pg.reload()
            assert pg.locator("#msg-table tbody tr").count() == 2           # the page shows what the server has
            pg.click("#msg-clear")
            pg.wait_for_selector("#msg-table tbody td.empty")
            assert w.take() == [] or all("ERR_ABORTED" in x for x in w.take())
        finally:
            br.close()
