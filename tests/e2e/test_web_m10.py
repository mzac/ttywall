"""M10 in a real browser (Playwright + /usr/bin/chromium): first login, the DNS-rebinding guard, sources with the
generated form and write-only secrets, alerts and rules, MQTT, YAML import dry run, history, display assignment and
the text mirror, at desktop and phone sizes; no console errors, no failed requests, every control labelled.

Skipped when /usr/bin/chromium or Playwright is missing. ``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import yaml

CHROMIUM = "/usr/bin/chromium"
pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

NEW_PW = "e2e-admin-password-42"
SECRET = "e2e-secret-token-value-5150"
MQTT_PW = "e2e-mqtt-password-6060"
ROOT = Path(__file__).resolve().parents[2]


def add_source(pg, type_):
    """Open the source picker, search for the type and click its tile."""
    pg.click("#new-source")
    pg.wait_for_selector(".sp-search")
    pg.fill(".sp-search", type_)
    pg.click(f".sp-tile[data-type='{type_}']")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    http, https = free_port(), free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({
        "server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"},
                   "timezone": "UTC"},
        "displays": {"wall": {"pages": ["main"]}},
        "pages": {"main": {"title": "Main", "grid": {"cols": 12, "rows": 12},
                           "boxes": [{"widget": "problems", "at": [0, 0, 8, 12]},
                                     {"widget": "demo.summary", "at": [8, 0, 4, 12]}]},
                  "spare": {"title": "Spare", "grid": {"cols": 12, "rows": 12},
                            "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
        "plugins": [{"id": "demo", "type": "selftest", "interval": "2s",
                     "items": [{"key": "demo/disk", "title": "Demo disk", "severity": "crit",
                                "detail": "volume full \x1b[31m<b>x</b>"}]}],
    }))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env["TTYWALL_NO_DROP"] = "1"  # the tests run as root from a source tree the image user could not read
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
    yield {"base": base, "http": http, "https": https, "tmp": tmp, "proc": proc}
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()
    text = (tmp / "server.log").read_text(errors="replace")
    for s in (SECRET, MQTT_PW, NEW_PW):
        assert s not in text, "a secret reached the log"


def fake_display(https_port: int, key: str, stop: threading.Event, hello: dict | None = None,
                 status: dict | None = None) -> threading.Thread:
    """A display (wire v2) that sends hello (and one ``S`` frame when ``status`` is given) and drains the stream
    until ``stop``."""

    def run() -> None:
        import asyncio

        import aiohttp

        async def main() -> None:
            sc = ssl.create_default_context()
            sc.check_hostname, sc.verify_mode = False, ssl.CERT_NONE
            async with aiohttp.ClientSession() as s, s.ws_connect(
                    f"https://127.0.0.1:{https_port}/api/v1/display/ws",
                    headers={"Authorization": "Bearer " + key}, ssl=sc) as ws:
                await ws.send_bytes(b"J" + json.dumps({"proto": 2, "client": "e2e/0", "cols": 100, "rows": 30,
                                                       "term": "xterm", "caps": [], "hostname": "e2e",
                                                       **(hello or {})}).encode())
                if status is not None:
                    await ws.send_bytes(b"S" + json.dumps(status).encode())
                while not stop.is_set():
                    try:
                        await asyncio.wait_for(ws.receive(), 0.5)
                    except asyncio.TimeoutError:
                        pass

        asyncio.run(main())

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


class Watch:
    """Console errors, page errors and failed requests of a page (GETs aborted by a navigation are not)."""

    def __init__(self, page) -> None:
        self.problems: list[str] = []
        page.on("console", lambda m: self.problems.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
        page.on("pageerror", lambda e: self.problems.append(f"pageerror: {e}"))
        page.on("requestfailed", self._failed)

    def _failed(self, r) -> None:
        # a GET aborted by the browser (the page navigated or reloaded) is not an error: event streams, API
        # reads and static files such as the logo are cut off that way; a missing file is a response, not this
        if r.url.endswith("/api/v1/events") or "ERR_ABORTED" in (r.failure or "") and r.method == "GET":
            return
        self.problems.append(f"request failed: {r.method} {r.url} {r.failure}")

    def take(self) -> list[str]:
        out, self.problems = self.problems, []
        return out


UNLABELLED = """() => Array.from(document.querySelectorAll('input:not([type=hidden]), select, textarea'))
  .filter(e => e.offsetParent !== null)
  .filter(e => !(e.labels && e.labels.length) && !e.getAttribute('aria-label') && !e.getAttribute('aria-labelledby'))
  .map(e => e.outerHTML.slice(0, 120))"""


def shot(page, name: str) -> None:
    d = os.environ.get("TTYWALL_E2E_SCREENS")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(d) / f"{name}.png"), full_page=True)


def test_m10_in_a_browser(server):
    base = server["base"]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=[
            "--no-sandbox", f"--host-resolver-rules=MAP rebind.example.com 127.0.0.1"])
        try:
            _run(br, base, server)
        finally:
            br.close()


def _run(br, base: str, server) -> None:
    # ---- DNS rebinding: a name that is not an IP literal / localhost cannot use the default login --------------
    ctx = br.new_context(viewport={"width": 1280, "height": 800})
    pg = ctx.new_page()
    evil = f"http://rebind.example.com:{server['http']}/"
    pg.goto(evil + "login")
    assert pg.locator("#fill-default").count() == 0
    assert "DNS rebinding" in pg.inner_text("main")
    pg.fill("#username", "admin"); pg.fill("#password", "admin"); pg.click("button[type=submit]")
    pg.wait_for_selector("#form-error:has-text('IP address')")
    shot(pg, "rebind-refused")
    ctx.close()

    ctx = br.new_context(viewport={"width": 1280, "height": 800})
    pg = ctx.new_page()
    w = Watch(pg)
    # ---- first login: admin/admin, forced change with validation ----------------------------------------------
    pg.goto(base + "login")
    # keyboard: user name -> password -> Sign in
    pg.focus("#username"); pg.keyboard.press("Tab")
    assert pg.evaluate("document.activeElement.id") == "password"
    pg.keyboard.press("Tab")
    assert pg.evaluate("document.activeElement.textContent") == "Sign in"
    pg.click("#fill-default"); pg.click("button[type=submit]")
    pg.wait_for_url(base + "password")
    assert pg.evaluate(UNLABELLED) == []
    pg.fill("#current", "admin"); pg.fill("#new", NEW_PW); pg.fill("#again", NEW_PW + "x")
    pg.click("button[type=submit]")
    pg.wait_for_selector("#form-error:has-text('differ')")
    pg.fill("#again", NEW_PW); pg.click("button[type=submit]")
    pg.wait_for_url(base)
    assert w.take() == []

    # ---- sources: generated form, validation, write-only secret, Test, disable, delete --------------------------
    pg.goto(base + "sources")
    add_source(pg, "homeassistant")
    pg.wait_for_selector("#f-url")
    assert pg.evaluate(UNLABELLED) == []
    pg.click("#source-form button[type=submit]")  # no name, no URL: refused with a message
    pg.wait_for_selector("#form-error:not(:empty)")
    assert "id" in pg.inner_text("#form-error")
    w.take()  # the 422 answer is expected
    pg.fill("#src-id", "ha1"); pg.fill("#f-url", f"http://127.0.0.1:{free_port()}")
    pg.fill("input[data-secret=token]", SECRET)
    pg.click("#src-test")  # Test of the unsaved form: nothing listens there
    pg.wait_for_selector("#test-result:has-text('Failed')")
    assert SECRET not in pg.inner_text("#test-result")
    shot(pg, "sources-form")
    with pg.expect_event("load"):
        pg.click("#source-form button[type=submit]")
    pg.wait_for_selector("tr[data-id=ha1]")
    assert SECRET not in pg.content()
    pg.click("tr[data-id=ha1] button[data-act=edit]")
    pg.wait_for_selector("#f-url")
    assert pg.input_value("input[data-secret=token]") == ""
    assert "stored (leave blank to keep it)" in pg.inner_text("#source-form")
    pg.fill("#f-url", "http://192.0.2.10:8123")
    with pg.expect_event("load"):
        pg.click("#source-form button[type=submit]")
    pg.click("tr[data-id=ha1] button[data-act=edit]")
    pg.wait_for_selector("#f-url")
    assert pg.input_value("#f-url") == "http://192.0.2.10:8123"
    assert "stored (leave blank" in pg.inner_text("#source-form")  # saving blank kept the secret
    pg.click("#src-cancel")
    with pg.expect_event("load"):
        pg.click("tr[data-id=ha1] button[data-act=disable]")
    assert "disabled" in pg.inner_text("tr[data-id=ha1]")
    # a disabled source stands out: its row is tinted, Enable is a filled button, Disable (on others) is amber
    assert "row-off" in (pg.get_attribute("tr[data-id=ha1]", "class") or "")
    shot(pg, "sources-disabled")
    bg = pg.eval_on_selector("tr[data-id=ha1] td", "e => getComputedStyle(e).backgroundColor")
    en = pg.eval_on_selector("tr[data-id=ha1] button[data-act=enable]", "e => getComputedStyle(e).backgroundColor")
    assert bg not in ("rgba(0, 0, 0, 0)", "transparent") and en != bg
    # the file-managed source is locked and says why
    assert "managed by the configuration file" in pg.inner_text("tr[data-id=demo]")
    assert pg.locator("tr[data-id=demo] button[data-act=delete]").count() == 0
    shot(pg, "sources")
    assert w.take() == []

    # ---- alerts: calm to solid, signal, rules ----------------------------------------------------------------
    pg.goto(base + "alerts")
    assert pg.is_hidden("#calm-crit")  # minutes only for "then solid after"
    pg.select_option("#flash-crit", "calm_after")
    assert pg.is_visible("#calm-crit")
    pg.fill("#calm-crit", "5")
    pg.select_option("#screen-signal", "header")
    pg.click("#tabl-ack-mute")
    pg.fill("#mute-default", "")
    pg.click("#alerts-save")
    pg.wait_for_selector("#form-error:has-text('mute')")
    pg.fill("#mute-default", "30")
    pg.click("#alerts-save"); pg.wait_for_selector("#save-result:has-text('Saved')")
    pg.click("#tabl-rules")
    pg.click("#rule-add")  # rules are added and edited in a dialog (issue #5)
    pg.wait_for_selector(".modal #rule-source")
    pg.click("#rule-save")
    pg.wait_for_selector(".modal #form-error:has-text('effect')")
    pg.fill("#rule-source", "demo"); pg.fill("#rule-rename", "renamed")
    assert pg.evaluate(UNLABELLED) == []
    pg.click("#rule-save"); pg.wait_for_selector("#save-result:has-text('Rules saved')")
    pg.wait_for_selector(".modal", state="detached")
    assert pg.evaluate(UNLABELLED) == []
    shot(pg, "alerts")
    pg.reload()
    assert pg.input_value("#flash-crit") == "calm_after" and pg.input_value("#calm-crit") == "5"
    assert pg.input_value("#screen-signal") == "header"
    pg.click("#tabl-rules")
    assert 'rename to "renamed"' in pg.inner_text("#rule-rows")
    pg.click("#rule-rows button:has-text('Edit')")
    assert pg.input_value(".modal #rule-rename") == "renamed" and pg.input_value("#rule-source") == "demo"
    pg.click("#rule-cancel"); pg.wait_for_selector(".modal", state="detached")
    assert w.take() == []

    # ---- settings: MQTT write-only password, import dry run with a readable diff ------------------------------
    pg.goto(base + "settings#mqtt")
    pg.fill("#m-host", "192.0.2.50"); pg.fill("#m-password", MQTT_PW)
    pg.click("#mqtt-form button[type=submit]")
    pg.wait_for_selector("#save-result:has-text('MQTT saved')")
    pg.reload()
    assert pg.input_value("#m-host") == "192.0.2.50" and pg.input_value("#m-password") == ""
    assert "stored" in pg.inner_text("#m-password-state") and MQTT_PW not in pg.content()
    pg.click("#settings-tabs a[data-tab=import-export]")
    pg.wait_for_selector("#mqtt-form", state="hidden")
    assert pg.url.endswith("settings#import-export")
    pg.fill("#import-text", "plugins:\n- {id: imp, type: clock}\n")
    pg.click("#import-preview")
    pg.wait_for_selector("#import-result:has-text('DRY RUN')")
    out = pg.inner_text("#import-result")
    assert "\n" in out and "\u240a" not in out and "plugins/imp" in out
    pg.fill("#import-text", "plugins:\n- {id: imp, type: clock, token_file: /etc/hostname}\n")
    pg.click("#import-preview")
    pg.wait_for_selector("#form-error:has-text('configuration file')")
    w.take()
    exp = pg.request.get(base + "api/v1/config/export")
    assert exp.ok and SECRET not in exp.text() and MQTT_PW not in exp.text()
    assert "/secrets/ha1/token" in exp.text()
    assert pg.evaluate(UNLABELLED) == []
    shot(pg, "settings")
    assert w.take() == []

    # ---- displays: create a key, a display connects, mirror, assign ------------------------------------------
    pg.goto(base + "displays#add")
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
        # Open: the browser view follows the display live (its own size and page)
        href = row.locator("a:has-text('Open')").get_attribute("href")
        assert href == f"view?display={did}"
        vp = pg.context.new_page()
        vp.goto(base + href)
        vp.wait_for_selector("#view-info:has-text('100x30')", timeout=10000)
        # the info line is set before the first picture arrives: wait for the picture, not for a time
        vp.wait_for_function("() => document.querySelector('#view-screen').textContent.includes('renamed')", timeout=10000)
        mirror = vp.inner_text("#view-screen")
        assert "renamed" in mirror and "\x1b" not in mirror  # the rule saved above renamed the problem
        shot(vp, "displays-open")
        vp.close()
        row.locator("button[data-act=assign]").click()
        pg.click("#asec-tab-content")
        pg.check("#assign-pages input[value=spare]")
        pg.fill("#assign-rotate", "30")
        with pg.expect_event("load"):
            pg.click("#assign-form button[type=submit]")
        r = pg.request.get(base + f"api/v1/displays/{did}")
        assert r.ok
    finally:
        stop.set()
        t.join(5)
    assert w.take() == []

    # ---- history: preview and restore --------------------------------------------------------------------------
    pg.goto(base + "history")
    rows = pg.locator("#revisions tbody tr")
    assert rows.count() >= 3
    rows.nth(1).locator("button[data-act=preview]").click()
    pg.wait_for_selector("#rev-result:has-text('would change')")
    assert "\u240a" not in pg.inner_text("#rev-result")
    shot(pg, "history")
    assert w.take() == []

    # ---- settings: the metrics token is write-only ---------------------------------------------------------------
    pg.goto(base + "settings#general")
    pg.click("#settings-tabs a[data-tab=general]")
    assert "No token" in pg.inner_text("#g-metrics_token-state")
    assert not pg.is_visible("#g-metrics-clear")  # nothing to remove
    pg.fill("#g-metrics_token", "scrape-token-00001"); pg.click("#general-form button[type=submit]")
    pg.wait_for_selector("#g-metrics_token-state:has-text('A token is stored')")
    assert "scrape-token-00001" not in pg.content() and pg.input_value("#g-metrics_token") == ""
    shot(pg, "metrics-token")
    pg.click("#g-metrics-clear"); pg.click(".modal button:has-text('Remove')")
    pg.wait_for_selector("#g-metrics_token-state:has-text('No token')")

    # ---- settings: the built-in self source (#445) is on by default and can be turned off ---------------------------
    widgets = lambda: [w["widget"] for w in pg.evaluate("fetch('/api/v1/widgets').then(r => r.json())")["widgets"]]
    assert pg.is_checked("#g-selfsource") and "self.collectors" in widgets()
    shot(pg, "general-self-source")
    pg.uncheck("#g-selfsource")
    with pg.expect_response(lambda r: "/api/v1/settings/general" in r.url):
        pg.click("#general-form button[type=submit]")
    for _ in range(100):  # the server applies the change within a moment
        if "self.collectors" not in widgets():
            break
        time.sleep(0.1)
    assert "self.collectors" not in widgets()
    pg.goto(base + "settings#general"); pg.click("#settings-tabs a[data-tab=general]")
    assert not pg.is_checked("#g-selfsource")
    pg.check("#g-selfsource")
    with pg.expect_response(lambda r: "/api/v1/settings/general" in r.url):
        pg.click("#general-form button[type=submit]")

    # ---- every page at desktop and phone size: no sideways scrolling of the page, nothing broken ----------------
    for size, (wd, ht) in {"desktop": (1280, 800), "phone": (390, 844)}.items():
        pg.set_viewport_size({"width": wd, "height": ht})
        for name in ("", "problems", "sources", "displays", "alerts", "settings", "history"):
            pg.goto(base + name)
            pg.wait_for_load_state("networkidle")
            sw = pg.evaluate("document.documentElement.scrollWidth")
            assert sw <= wd, f"{name or 'status'} at {size} scrolls sideways ({sw} > {wd})"
            assert pg.evaluate(UNLABELLED) == [], name
            shot(pg, f"{name or 'status'}-{size}")
    assert w.take() == []
    ctx.close()


def test_paste_kubeconfig_and_choose_context(server):
    """Sources > Kubernetes: a pasted kubeconfig (text area, write-only) fills the context drop-down."""
    base = server["base"]
    kc = yaml.safe_dump({
        "current-context": "lab",
        "clusters": [{"name": "lab", "cluster": {"server": "https://192.0.2.5:6443"}}],
        "users": [{"name": "r", "user": {"token": "e2e-kubeconfig-leak-31337"}}],
        "contexts": [{"name": "lab", "context": {"cluster": "lab", "user": "r"}},
                     {"name": "prod", "context": {"cluster": "lab", "user": "r"}}]})
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = br.new_context(viewport={"width": 390, "height": 844}).new_page()
            pg.goto(base + "login")
            for pw in (NEW_PW, "admin"):
                pg.goto(base + "login")
                pg.fill("#username", "admin"); pg.fill("#password", pw)
                pg.click("button[type=submit]")
                pg.wait_for_load_state("networkidle")
                if "/login" not in pg.url:
                    break
            if pg.url.endswith("/password"):  # first run: the default password must be changed
                pg.fill("#current", "admin"); pg.fill("#new", NEW_PW); pg.fill("#again", NEW_PW)
                pg.click("button[type=submit]")
                pg.wait_for_url(base)
            pg.goto(base + "sources")
            add_source(pg, "kubernetes")
            pg.wait_for_selector("textarea[data-secret=kubeconfig_data]")
            assert pg.evaluate("document.querySelector('#f-context').tagName") == "INPUT"  # free text until a file is read
            pg.fill("textarea[data-secret=kubeconfig_data]", kc)
            pg.click("button.read-contexts")
            pg.wait_for_selector("#f-context option[value=prod]", state="attached")
            pg.select_option("#f-context", "prod")
            pg.fill("#src-id", "kpaste")
            with pg.expect_event("load"):
                pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("tr[data-id=kpaste]")
            assert "e2e-kubeconfig-leak-31337" not in pg.content()
            pg.click("tr[data-id=kpaste] button[data-act=edit]")
            pg.wait_for_selector("#f-context option[value=prod]", state="attached")
            assert pg.input_value("textarea[data-secret=kubeconfig_data]") == ""
            assert pg.input_value("#f-context") == "prod"
            assert "e2e-kubeconfig-leak-31337" not in pg.content()
        finally:
            br.close()
