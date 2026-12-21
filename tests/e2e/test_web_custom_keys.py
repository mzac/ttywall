"""Custom keys (#155) in a real browser: the key table in the dashboard editor and in Display settings > Keyboard,
with inline validation, at 1280x800 and 390x844. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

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

PW = "e2e-admin-password-155"
SIZES = ({"width": 1280, "height": 800}, {"width": 390, "height": 844})


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2ekeys")
    http, https = free_port(), free_port()
    cfg = tmp / "cfg.yaml"
    box = [{"widget": "problems", "at": [0, 0, 12, 12]}]
    cfg.write_text(yaml.safe_dump({
        "server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"}, "timezone": "UTC"},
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


def _key_row(pg, host, i, key, action, target=None):
    row = pg.locator(f"#{host} tbody tr").nth(i)
    row.locator("input.key").fill(key)
    row.locator("select").nth(0).select_option(action)
    if target:
        row.locator("select").nth(1).select_option(target)
    return row


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_custom_keys_in_the_browser(server, size):
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            w = Watch(pg)
            # ---- the dashboard editor ----------------------------------------------------------------------
            pg.goto(base + "displays#dashboards")
            pg.click("#dash-new")
            dash = f"keys{tag}"
            pg.fill("#dash-id", dash)
            for name in ("main", "second"):
                pg.select_option("#dash-addpage", name); pg.click("#dash-addbtn")
            pg.click("#dash-keys-add")
            _key_row(pg, "dash-keys", 0, "n", "page", "second")
            assert "n is built in (next page)" in pg.inner_text("#dash-keys .kerr")
            assert pg.get_attribute("#dash-keys input.key", "aria-invalid") == "true"
            shot(pg, f"custom-keys-dashboard-invalid-{tag}")
            pg.click("#dash-form button[type=submit]")  # refused in the browser, nothing is sent
            pg.wait_for_selector("#form-error:not(:empty)")
            assert "n is built in" in pg.inner_text("#form-error")
            _key_row(pg, "dash-keys", 0, "k", "page", "second")
            assert pg.inner_text("#dash-keys .kerr") == ""
            pg.click("#dash-keys-add")
            _key_row(pg, "dash-keys", 1, "j", "screen", "toggle")
            pg.click("#dash-keys-add")
            _key_row(pg, "dash-keys", 2, "F1", "identify")  # F1 = f1: built in
            assert "f1 is built in (help)" in pg.inner_text("#dash-keys tbody tr >> nth=2")
            pg.locator("#dash-keys tbody tr").nth(2).locator("input.key").fill("F6")  # F6 = f6: bindable
            assert pg.inner_text("#dash-keys tbody tr >> nth=2 >> .kerr") == ""
            # a page the dashboard does not show is not offered; removing a page flags the key that names it
            pg.locator("#dash-pages tbody tr", has_text="second").locator("button:has-text('Remove')").click()
            assert "not one of the pages" in pg.inner_text("#dash-keys tbody tr >> nth=0")
            pg.select_option("#dash-addpage", "second"); pg.click("#dash-addbtn")
            pg.fill("#dash-goto", "a")  # built in (acknowledge): the server refuses it with the reason
            pg.click("#dash-form button[type=submit]")
            pg.wait_for_selector("#form-error:not(:empty)")
            assert "goto_key" in pg.inner_text("#form-error")
            pg.fill("#dash-goto", "g")
            shot(pg, f"custom-keys-dashboard-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            pg.click("#dash-form button[type=submit]")
            pg.wait_for_selector(f"#dashboards tbody tr:has-text('{dash}')")
            assert w.take() == [] or all("ERR_ABORTED" in x for x in w.take())

            # reopen: the keys are there
            pg.locator("#dashboards tbody tr", has_text=dash).locator("button:has-text('Edit')").click()
            pg.wait_for_selector("#dash-keys tbody tr >> nth=2")
            assert pg.locator("#dash-keys input.key").evaluate_all("els => els.map(e => e.value)") == ["f6", "j", "k"]
            assert pg.input_value("#dash-goto") == "g"
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            pg.click("#dash-cancel")

            # ---- Display settings > Keyboard ----------------------------------------------------------------
            pg.goto(base + "displays#add")
            pg.fill("#new-name", f"keywall{tag}"); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
            stop = threading.Event()
            fake_display(server["https"], key, stop)
            try:
                row = None
                for _ in range(50):
                    pg.goto(base + "displays")
                    row = pg.locator("#displays tbody tr", has_text=f"keywall{tag}")
                    if row.count() and "connected" in row.inner_text():
                        break
                    time.sleep(0.2)
                if size["width"] < 600:
                    row.locator("details.menu summary").click() if row.locator("details.menu").count() else None
                row.locator("button[data-act=assign]").click()
                pg.wait_for_selector("#assign-box:not([hidden])")
                pg.select_option("#assign-dashboard", dash)
                pg.click("#asec-tab-keyboard")
                pg.click("#kb-keys-add")
                r = _key_row(pg, "kb-keys", 0, "q", "page", "main")
                assert "q is built in (close)" in r.inner_text()
                _key_row(pg, "kb-keys", 0, "h", "page", "main")
                pg.click("#kb-keys-add")
                _key_row(pg, "kb-keys", 1, "k", "dashboard")
                assert pg.inner_text("#kb-keys .kerr") == ""
                pg.click("#kb-keys-add")
                _key_row(pg, "kb-keys", 2, "z", "rotate", "toggle")
                pg.click("#kb-keys-add")
                _key_row(pg, "kb-keys", 3, "h", "identify")  # a second h
                assert "used twice" in pg.inner_text("#kb-keys tbody tr >> nth=3")
                pg.locator("#kb-keys tbody tr").nth(3).locator("button:has-text('Remove')").click()
                note = pg.locator("#kb-keys p.field-help")
                assert "F12 identifies the display" in note.inner_text()  # the default F-keys (#282)
                note.scroll_into_view_if_needed()
                shot(pg, f"custom-keys-display-{tag}")
                assert pg.evaluate(UNLABELLED) == []
                pg.click("#assign-form button[type=submit]")
                pg.wait_for_url(lambda u: True)
                time.sleep(0.5)
                pg.goto(base + "displays")
                row = pg.locator("#displays tbody tr", has_text=f"keywall{tag}")
                if size["width"] < 600 and row.locator("details.menu").count():
                    row.locator("details.menu summary").click()
                row.locator("button[data-act=assign]").click()
                pg.wait_for_selector("#assign-box:not([hidden])")
                pg.click("#asec-tab-keyboard")
                assert pg.locator("#kb-keys input.key").evaluate_all("els => els.map(e => e.value)") == ["h", "k", "z"]
                assert pg.locator("#kb-keys tbody tr").nth(0).locator("select").nth(1).input_value() == "main"
            finally:
                stop.set()
        finally:
            br.close()


def test_dashboard_save_keeps_header_overrides(server):
    """#11: a dashboard's ``header`` (no form yet) survives a save in the dashboard editor; the browser view uses it."""
    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, SIZES[0])
            pg.goto(base + "displays#dashboards")
            put = """b => fetch('/api/v1/dashboards/hdr', {method: 'PUT', credentials: 'same-origin',
                headers: {'Content-Type': 'application/json',
                          'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content},
                body: JSON.stringify(b)}).then(r => r.status)"""
            assert pg.evaluate(put, {"pages": ["main"], "header": {"clock": "off", "spinner": True}}) == 201
            pg.reload()
            pg.wait_for_selector("#dashboards tbody tr:has-text('hdr')")
            pg.locator("#dashboards tbody tr", has_text="hdr").locator("button:has-text('Edit')").click()
            pg.fill("#dash-title-in", "Header kept")
            with pg.expect_navigation():  # a save reloads the page
                pg.click("#dash-form button[type=submit]")
            got = pg.evaluate("fetch('/api/v1/dashboards').then(r => r.json())")
            doc = next(o["doc"] for o in got["dashboards"] if o["id"] == "hdr")
            assert doc["header"] == {"clock": "off", "spinner": True} and doc["title"] == "Header kept"
            view = pg.evaluate("fetch('/api/v1/view?dashboard=hdr&cols=80&rows=24').then(r => r.json())")
            top = "".join(run[0] for run in view["lines"][0])
            assert "MAIN" in top and ":" not in top, top  # clock off: no time in the header
            ctx.close()
        finally:
            br.close()
