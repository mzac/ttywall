"""M11 in a real browser (Playwright + /usr/bin/chromium): the page editor with server-rendered previews at three
sizes, dashboards, themes with a custom palette and role mapping, schedules with the "why" table, and the extended
display assignment (dashboard, theme, font), at desktop and phone sizes; no console errors, no failed requests,
every control labelled, no sideways page scroll.

Skipped when /usr/bin/chromium or Playwright is missing. ``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, Watch, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-admin-password-43"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e11")
    http, https = free_port(), free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({
        "server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"}, "timezone": "UTC"},
        "pages": {"main": {"title": "Main", "grid": {"cols": 12, "rows": 12},
                           "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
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
    assert PW not in (tmp / "server.log").read_text(errors="replace")


def fake_display(https_port: int, key: str, stop: threading.Event) -> threading.Thread:
    """A display that reports a size and its console fonts, then drains the stream."""

    def run() -> None:
        import asyncio

        import aiohttp

        async def main() -> None:
            sc = ssl.create_default_context()
            sc.check_hostname, sc.verify_mode = False, ssl.CERT_NONE
            async with aiohttp.ClientSession() as s, s.ws_connect(
                    f"https://127.0.0.1:{https_port}/api/v1/display/ws", headers={"Authorization": "Bearer " + key},
                    ssl=sc) as ws:
                hello = {"proto": 2, "client": "e2e/0", "cols": 240, "rows": 67, "term": "linux", "caps": ["font"],
                         "hostname": "e2e", "font": "Uni2-Terminus16",
                         "fonts": ["Uni2-Terminus16", "Uni2-Terminus24x12", "Uni2-Terminus32x16"]}
                await ws.send_bytes(b"J" + json.dumps(hello).encode())
                while not stop.is_set():
                    try:
                        await asyncio.wait_for(ws.receive(), 0.5)
                    except asyncio.TimeoutError:
                        pass

        asyncio.run(main())

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def test_m11_in_a_browser(server):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            _run(br, server)
        finally:
            br.close()


def _run(br, server) -> None:
    base = server["base"]
    # a browser in another zone than the server: schedule times must still read as the server's
    ctx = br.new_context(viewport={"width": 1280, "height": 800}, timezone_id="Asia/Tokyo")
    pg = ctx.new_page()
    w = Watch(pg)
    take = w.take

    def take_filtered():  # a static file still loading when the page reloads is aborted by the browser: no failure
        return [p for p in take() if not ("ERR_ABORTED" in p and "/static/" in p)]

    w.take = take_filtered
    pg.goto(base + "login")
    pg.click("#fill-default"); pg.click("button[type=submit]")
    pg.wait_for_url(base + "password")
    pg.fill("#current", "admin"); pg.fill("#new", PW); pg.fill("#again", PW)
    pg.click("button[type=submit]")
    pg.wait_for_url(base)
    assert w.take() == []

    # ---- the page editor: a box table, previews rendered by the server at three sizes ---------------------------
    pg.goto(base + "pages")
    assert pg.url == base + "pages"
    pg.click("#page-new")
    pg.click("#page-newboxes")
    pg.wait_for_selector("#page-box:not([hidden])")
    pg.fill("#page-id", "second"); pg.fill("#page-title-in", "Second page")
    pg.select_option("#pe-pick", "0")  # nothing is selected when the editor opens
    pg.fill("#pe-title", "EVERYTHING")
    pg.click("#prev-go")
    pg.wait_for_selector("#preview:has-text('EVERYTHING')")
    assert "EVERYTHING" in pg.inner_text("#preview") and "\x1b" not in pg.inner_text("#preview")
    for size in ("160x45", "120x33"):
        pg.select_option("#prev-size", size)
        pg.wait_for_selector(f"#prev-info:has-text('{size}')")
        lines = pg.inner_text("#preview").rstrip("\n").split("\n")
        assert len(lines) == int(size.split("x")[1]) and "EVERYTHING" in "\n".join(lines)
    shot(pg, "page-editor")
    pg.click("#page-form button[type=submit]")
    pg.wait_for_selector("#pages tbody tr:has-text('second'), #form-error:not(:empty)")
    assert pg.inner_text("#form-error") == "", pg.inner_text("#form-error")
    assert pg.evaluate(UNLABELLED) == []
    assert w.take() == []

    # a page declared in the configuration file can be looked at, not edited or deleted
    main_row = pg.locator("#pages tbody tr", has_text="main")
    assert "managed by the configuration file" in main_row.inner_text()
    assert main_row.locator("button:has-text('Delete')").count() == 0
    main_row.locator("button:has-text('View')").click()
    pg.wait_for_selector("#page-box:not([hidden])")
    assert pg.is_disabled("#page-form button[type=submit]") and pg.is_disabled("#page-title-in")
    assert pg.is_disabled("#box-add") and pg.is_disabled("#pe-arrange")
    pg.click("#page-cancel")
    pg.wait_for_selector(".modal", state="detached")

    # ---- a dashboard from those pages ---------------------------------------------------------------------------
    pg.click("#tabl-dashboards")
    pg.click("#dash-new")
    pg.fill("#dash-id", "ops"); pg.fill("#dash-every", "20")
    pg.select_option("#dash-addpage", "main"); pg.click("#dash-addbtn")
    pg.select_option("#dash-addpage", "second"); pg.click("#dash-addbtn")
    pg.click("#dash-pages tbody tr >> nth=1 >> button:has-text('Up')")
    assert pg.inner_text("#dash-pages tbody tr >> nth=0").startswith("second")
    pg.check("#dash-hold")
    pg.select_option("#dash-ss", "starfield")  # #556: the dashboard's default saver
    pg.click("#dash-form button[type=submit]")
    pg.wait_for_selector("#dashboards tbody tr:has-text('ops')")
    dashes = pg.evaluate("fetch('/api/v1/dashboards').then(r => r.json())")
    ops = [o for o in dashes["dashboards"] if o.get("id") == "ops"]
    assert ops and ops[0]["doc"]["screensaver"] == "starfield", dashes
    assert "second, main" in pg.inner_text("#dashboards tbody tr:has-text('ops')")
    pg.click("#dash-new"); pg.fill("#dash-id", "bad")
    pg.click("#dash-form button[type=submit]")  # no page in it: refused with a message, nothing stored
    pg.wait_for_selector("#form-error:not(:empty)")
    w.take()
    shot(pg, "dashboards")

    # ---- themes: copy a built-in, change the palette and a role, preview, save ------------------------------------
    pg.goto(base + "themes")
    assert pg.locator("#themes tbody tr").count() >= 6
    pg.click("#themes tbody tr:has-text('amber') >> button:has-text('Copy')")
    pg.wait_for_selector("#theme-box:not([hidden])")
    pg.fill("#theme-id", "mine")
    pg.fill("#theme-palette input >> nth=1", "#ff0000")
    pg.select_option("#theme-roles select[data-role=crit]", "3")
    assert pg.locator("#theme-roles select[data-role=acked]").input_value() == "3"  # amber's own ack role came with the copy
    pg.select_option("#theme-roles select[data-role=bar_empty]", "5")  # the new roles are editable (17.3)
    pg.select_option("#theme-lines", "ascii")
    pg.click("#prev-go")
    pg.wait_for_selector("#preview:has-text('#= PROBLEMS')")
    assert "#= PROBLEMS" in pg.inner_text("#preview")  # the ascii line style reached the server rendering
    shot(pg, "themes-editor")
    pg.click("#theme-id"); pg.fill("#theme-id", "")  # no name: refused with a message
    pg.click("#theme-form button[type=submit]")
    pg.wait_for_selector("#form-error:not(:empty)")
    w.take()
    pg.fill("#theme-id", "mine")
    pg.fill("#theme-palette input >> nth=2", "#00ff00")
    pg.click("#theme-form button[type=submit]")
    pg.wait_for_selector("#themes tbody tr:has-text('mine')")
    assert pg.evaluate(UNLABELLED) == []
    shot(pg, "themes")
    assert w.take() == []

    # ---- schedules: a night window, then the "why" table ------------------------------------------------------------
    pg.goto(base + "schedules")
    pg.click("#sched-new")
    pg.fill("#sched-id", "night")
    # a window that is certainly not open now (the display below must be on whatever the time of day)
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    start, end = ((now + timedelta(hours=h)).strftime("%H:00") for h in (3, 5))
    pg.fill("#sched-start", start); pg.fill("#sched-end", end)
    pg.select_option("#set-screen", "off")
    pg.click("#sched-form button[type=submit]")
    pg.wait_for_selector("#schedules tbody tr:has-text('night')")
    row = pg.inner_text("#schedules tbody tr:has-text('night')")
    assert start in row and end in row and "screen off" in row.lower().replace("screen: off", "screen off")
    # nothing to set: said in words before anything is sent
    pg.click("#sched-new"); pg.fill("#sched-id", "empty"); pg.select_option("#set-screen", "")
    pg.click("#sched-form button[type=submit]")
    pg.wait_for_selector("#form-error:has-text('choose at least one thing')")
    # keyboard: no positive tabindex anywhere, and Tab walks the form in reading order
    assert pg.evaluate("Array.from(document.querySelectorAll('[tabindex]')).filter(e => e.tabIndex > 0).length") == 0
    pg.focus("#sched-id"); pg.keyboard.press("Tab")
    assert pg.evaluate("document.activeElement.id") == "sched-title-in"
    pg.keyboard.press("Escape")  # the form was changed: closing asks, and the answer is to discard
    pg.click("button:has-text('Discard changes')")
    pg.wait_for_selector("#sched-box", state="hidden")
    pg.click("#sched-new"); pg.fill("#sched-id", "broken"); pg.fill("#sched-start", "25:00")
    pg.click("#sched-form button[type=submit]")
    pg.wait_for_selector("#form-error:not(:empty)")
    w.take()
    shot(pg, "schedules")
    assert pg.evaluate(UNLABELLED) == []

    # ---- displays: a display connects with its fonts; dashboard, theme and font are assigned ----------------------
    pg.goto(base + "displays")
    pg.fill("#new-name", "e2e-wall"); pg.click("#create-key")
    pg.wait_for_selector("#new-key:has-text('ttw_')")
    key = next(t for t in pg.inner_text("#new-key").split() if t.startswith("ttw_"))
    stop = threading.Event()
    t = fake_display(server["https"], key, stop)
    try:
        did = None
        for _ in range(50):
            pg.goto(base + "displays")
            row = pg.locator("#displays tbody tr", has_text="e2e-wall")
            if row.count() and "connected" in row.inner_text():
                did = row.get_attribute("data-id")
                break
            time.sleep(0.2)
        assert did, "the fake display did not connect"
        row.locator("button[data-act=assign]").click()
        pg.wait_for_selector("#assign-box:not([hidden])")
        pg.click("#asec-tab-screen")
        opts = pg.eval_on_selector_all("#assign-font option", "o => o.map(x => x.textContent)")
        assert any("Uni2-Terminus24x12 -> 160x45" in o for o in opts) and any("Uni2-Terminus32x16 -> 120x33" in o for o in opts)
        pg.click("#asec-tab-content")
        pg.select_option("#assign-dashboard", "ops"); pg.select_option("#assign-theme", "mine")
        pg.click("#asec-tab-screen")
        pg.select_option("#assign-font", "Uni2-Terminus24x12")
        def until(js, tries=50):  # the page's CSP forbids wait_for_function's eval, so poll with evaluate
            for _ in range(tries):
                if pg.evaluate(js):
                    return
                time.sleep(0.1)
            raise AssertionError(js)
        until("document.getElementById('font-preview').naturalWidth > 0")
        w1 = pg.evaluate("document.getElementById('font-preview').naturalWidth")
        assert pg.evaluate("document.getElementById('font-preview').getBoundingClientRect().width") == w1
        shot(pg, "displays-font-preview")
        pg.select_option("#assign-font", "Uni2-Terminus32x16")  # choosing another font changes the sample
        until("document.getElementById('font-preview').naturalWidth > %d" % w1)
        pg.select_option("#font-zoom", "2")
        until("document.getElementById('font-preview').getBoundingClientRect().width == 2 * document.getElementById('font-preview').naturalWidth")
        pg.click("#font-compare")
        pg.wait_for_selector(".font-compare figure")
        assert pg.locator(".font-compare figure").count() >= 2
        until("[...document.querySelectorAll('.font-compare img')].every(i => i.complete && i.naturalWidth > 0)")
        assert "120x33" in pg.inner_text(".font-compare") or "x33" in pg.inner_text(".font-compare")
        shot(pg, "displays-font-compare")
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".font-compare", state="detached")
        assert "own bitmaps" in pg.inner_text("#font-preview-note")  # bundled Terminus: exact, not the approximation
        pg.set_viewport_size({"width": 390, "height": 844})  # phone: the 2:1 preview scrolls in its box, not the page
        until("document.documentElement.scrollWidth <= 390")
        pg.click("#font-compare")
        until("[...document.querySelectorAll('.font-compare img')].every(i => i.complete && i.naturalWidth > 0)")
        assert pg.evaluate("document.documentElement.scrollWidth") <= 390
        shot(pg, "displays-font-compare-phone")
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".font-compare", state="detached")
        pg.set_viewport_size({"width": 1280, "height": 800})
        pg.select_option("#font-zoom", "1")
        pg.select_option("#assign-font", "Uni2-Terminus24x12")
        assert pg.evaluate(UNLABELLED) == []
        shot(pg, "displays-assign")
        with pg.expect_event("load"):
            pg.click("#assign-form button[type=submit]")
        d = pg.request.get(base + f"api/v1/displays/{did}").json()
        assert (d["dashboard"], d["theme"], d["font"]) == ("ops", "mine", "Uni2-Terminus24x12")
        assert d["effective"]["dashboard"] == "ops"
        # the text mirror shows the display's real grid (a page of the dashboard is on, the one it was on stays)
        pg.goto(base + f"view?display={did}")
        try:
            pg.wait_for_selector("#view-info:has-text('240x67')", timeout=10000)
        except Exception:
            raise AssertionError(pg.inner_text("#view-info"))
        assert "TTYWALL" in pg.inner_text("#view-screen")
        pg.goto(base + "displays")
        # Control: a theme command that does not change the assignment
        pg.locator("#displays tbody tr", has_text="e2e-wall").locator("button[data-control]").click()
        pg.select_option("select[aria-label='theme now']", "amber")
        pg.click("button[aria-label='Use: theme now']")
        pg.wait_for_selector(".ctl-ok:has-text('done')")
        d = pg.request.get(base + f"api/v1/displays/{did}").json()
        assert d["theme"] == "mine" and d["effective"]["theme"] == "amber"
    finally:
        stop.set()
        t.join(5)
    assert w.take() == []

    # the "why" table shows times in the server's zone (UTC here), whatever the browser's zone (Tokyo) is
    pg.goto(base + "schedules")
    pg.wait_for_selector("#why h3")
    why = pg.inner_text("#why")
    if start > "00:00" and start > now.strftime("%H:%M"):  # today's start is still to come (not past midnight)
        assert f"{start} start night" in why, why

    # ---- every new page at desktop and phone size ------------------------------------------------------------------
    for size, (wd, ht) in {"desktop": (1280, 800), "phone": (390, 844)}.items():
        pg.set_viewport_size({"width": wd, "height": ht})
        for name in ("dashboards", "themes", "schedules", "displays"):
            pg.goto(base + name)
            pg.wait_for_load_state("networkidle")
            sw = pg.evaluate("document.documentElement.scrollWidth")
            assert sw <= wd, f"{name} at {size} scrolls sideways ({sw} > {wd})"
            assert pg.evaluate(UNLABELLED) == [], name
        pg.goto(base + "pages")
        pg.click("#page-new")
        pg.click("#page-newboxes")
        pg.wait_for_selector("#prev-info:has-text('240x67')")
        assert pg.evaluate("document.documentElement.scrollWidth") <= wd, f"page editor at {size} scrolls sideways"
        shot(pg, f"page-editor-{size}")
    assert w.take() == []
    ctx.close()
