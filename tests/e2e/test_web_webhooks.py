"""The Webhooks page (#151) in a real browser: add from a preset, the URL shown once, a real delivery to the URL, the
test form, no sideways scroll, at 1280x800 and 390x844. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots (LOOK at them)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, Watch, free_port, shot
from tests.e2e.test_web_m11 import fake_display

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-admin-password-151"
SIZES = ({"width": 1280, "height": 800}, {"width": 390, "height": 844})


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2ehook")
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
def test_webhooks_page(server, size):
    base, tag = server["base"], f"{size['width']}"
    hid = f"am{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            w = Watch(pg)
            assert "Webhooks" not in pg.locator("header nav, nav").first.inner_text()     # not in the top menu any more
            pg.goto(base + "webhooks")                                                    # the old URL leads to Settings
            pg.wait_for_url(base + "settings#webhooks")
            assert pg.locator("nav a.on[href=settings]").inner_text() == "Settings"
            assert pg.is_visible("#tab-webhooks")
            pg.wait_for_selector("#hooks-table tbody td.empty")
            pg.click("#hook-new")
            pg.fill("#f-id", hid)
            pg.select_option("#f-preset", "alertmanager")
            assert pg.is_visible("#rules-list") and not pg.is_visible("#f-rules")      # the form is the default
            assert pg.locator("#rules-list .wh-rule").count() >= 2
            assert pg.input_value("#rules-list .wh-cond input >> nth=0") == "status"
            pg.click("#mode-json")
            assert "alertname" in pg.input_value("#f-rules")
            assert "webhook receiver" in pg.inner_text("#f-help")
            pg.fill("#f-rules", "[{broken")
            pg.click("#hook-form button[type=submit]")
            assert "not valid JSON" in pg.inner_text("#form-error")
            pg.select_option("#f-preset", "alertmanager")
            pg.click("#mode-form")
            assert pg.evaluate(UNLABELLED) == []
            shot(pg, f"webhooks-form-{tag}")
            pg.click("#hook-form button[type=submit]")
            pg.wait_for_selector("#secret-box:not([hidden])")
            url = pg.inner_text("#secret-url")
            assert url.startswith(base + f"api/v1/hooks/{hid}/") and len(url.rsplit("/", 1)[1]) >= 30
            pg.wait_for_selector(f"#hooks-table tbody tr:has-text('{hid}')")
            shot(pg, f"webhooks-list-{tag}")
            # a sender, with no session: Alertmanager-shaped body, and a wrong secret
            body = json.dumps({"status": "firing", "alerts": [{"labels": {"alertname": "NodeDown", "severity": "critical"},
                                                                 "annotations": {"summary": "node1 is down"}}]}).encode()
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            assert json.load(urllib.request.urlopen(req, timeout=5)) == {"ok": True, "matched": 1}
            try:
                urllib.request.urlopen(urllib.request.Request(url[:-3] + "xyz", data=body), timeout=5)
                raise AssertionError("a wrong secret was accepted")
            except urllib.error.HTTPError as e:
                assert e.code == 404
            pg.click("#secret-close")
            pg.reload()
            assert not pg.is_visible("#secret-box")
            assert url.rsplit("/", 1)[1] not in pg.content()                 # the secret is not on the page again
            pg.wait_for_selector(f"#hooks-table tbody tr:has-text('ok')")
            pg.locator("#hooks-table tbody tr", has_text=hid).locator("button:has-text('Test')").click()
            assert "NodeDown" in pg.input_value("#t-body")                    # the preset's sample body
            pg.click("#t-go")
            pg.wait_for_selector("#t-out:has-text('Dry run')")
            assert "alert firing" in pg.inner_text("#t-out")
            pg.wait_for_selector("#deliv-table tbody tr:has-text('ok')")
            assert pg.evaluate(UNLABELLED) == []
            shot(pg, f"webhooks-test-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            pg.once("dialog", lambda d: d.accept())
            pg.locator("#hooks-table tbody tr", has_text=hid).locator("button:has-text('Delete')").click()
            pg.wait_for_selector("#hooks-table tbody td.empty")
            assert w.take() == [] or all("ERR_ABORTED" in x for x in w.take())
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_webhooks_rule_form(server, size):
    """Build a rule with the form, see the same data in JSON, save, reopen it in the form; odd rules stay JSON."""
    base, tag = server["base"], f"{size['width']}"
    hid = f"gf{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "settings#webhooks")
            pg.wait_for_selector("#hook-new")
            pg.click("#hook-new")
            pg.fill("#f-id", hid)
            pg.click("#rule-add")
            pg.fill("[aria-label='rule 1 name']", "person")
            pg.fill("[aria-label='condition 1 path']", "alarm.triggers[*].key")
            pg.select_option("[aria-label='condition 1 operator']", "in")
            pg.fill("[aria-label='condition 1 value']", "person, vehicle")
            pg.click("text=Add a condition")
            pg.fill("[aria-label='condition 2 path']", "status")
            pg.fill("[aria-label='condition 2 value']", "firing")
            pg.check("input[data-act=page]")
            assert {"second", "radar", "main"} <= set(pg.locator("select[aria-label=page] option").all_inner_texts())
            pg.select_option("select[aria-label=page]", "radar")
            pg.check("input[data-act=message]")
            pg.fill("[aria-label='message text']", "Seen at {alarm.name}")
            pg.select_option("[aria-label='message severity']", "warn")
            pg.uncheck("[aria-label='all displays']")
            pg.check("[aria-label='display wall']")
            pg.fill("[aria-label='rule 1 for']", "3m")
            pg.fill("[aria-label='rule 1 cooldown']", "20")
            assert pg.evaluate(UNLABELLED) == []
            assert not pg.is_visible("[aria-label='problem title']") and pg.is_visible("[aria-label='message text']")
            shot(pg, f"webhooks-ruleform-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            pg.click("#mode-json")
            rules = json.loads(pg.input_value("#f-rules"))
            assert rules == [{"name": "person", "when": ['alarm.triggers[*].key in ["person", "vehicle"]', 'status == "firing"'],
                              "do": {"page": "radar", "message": {"text": "Seen at {alarm.name}", "severity": "warn"}},
                              "displays": ["wall"], "for": "3m", "cooldown": 20}]
            pg.click("#mode-form")
            assert pg.input_value("[aria-label='condition 1 value']") == "person, vehicle"
            # the order counter action (#818) goes through the form unchanged
            pg.check("input[data-act=counter]")
            pg.fill("[aria-label='counter board']", "shop/counter")
            pg.fill("[aria-label='counter number']", "{order.number}")
            assert pg.evaluate(UNLABELLED) == []
            shot(pg, f"webhooks-counter-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            pg.click("#mode-json")
            assert json.loads(pg.input_value("#f-rules"))[0]["do"]["counter"] == \
                {"board": "shop/counter", "action": "call", "number": "{order.number}"}
            pg.click("#mode-form")
            assert pg.input_value("[aria-label='counter number']") == "{order.number}"
            pg.click("#hook-form button[type=submit]")
            pg.wait_for_selector("#secret-box:not([hidden])")
            pg.click("#secret-close")
            pg.locator("#hooks-table tbody tr", has_text=hid).locator("button:has-text('Edit')").click()
            assert pg.input_value("[aria-label='rule 1 name']") == "person"
            assert pg.is_checked("input[data-act=message]") and not pg.is_checked("input[data-act=camera]")
            # something the form cannot show stays in JSON, with a note
            pg.click("#mode-json")
            pg.fill("#f-rules", json.dumps([{"when": 'a =~ "x"', "do": {"identify": True}}]))
            pg.click("#mode-form")
            assert "needs the JSON editor" in pg.inner_text("#form-error")
            assert pg.is_visible("#f-rules")
            pg.fill("#f-rules", json.dumps([{"when": 'a == 1', "do": {"identify": True}, "colour": 1}]))
            pg.click("#mode-form")
            assert "colour" in pg.inner_text("#form-error")
            # a value the form would change (spaces around a text, identify false) stays JSON too
            for odd in ([{"when": 'a == " x"', "do": {"identify": True}}], [{"when": 'a == 1', "do": {"identify": False, "screen": "on"}}]):
                pg.fill("#f-rules", json.dumps(odd))
                pg.click("#mode-form")
                assert "needs the JSON editor" in pg.inner_text("#form-error") and pg.is_visible("#f-rules")
            # text that looks like a number keeps its quotes through the form
            keep = [{"when": ['n == "0"', 'k in ["1", 2]'], "do": {"identify": True}}]
            pg.fill("#f-rules", json.dumps(keep))
            pg.click("#mode-form")
            assert pg.input_value("[aria-label='condition 1 value']") == '"0"'
            pg.click("#mode-json")
            assert json.loads(pg.input_value("#f-rules")) == keep
            pg.click("#f-cancel")   # the typed rules are not saved: the editor asks first
            pg.get_by_role("button", name="Discard changes").click()
            pg.once("dialog", lambda d: d.accept())
            pg.locator("#hooks-table tbody tr", has_text=hid).locator("button:has-text('Delete')").click()
            pg.wait_for_selector("#hooks-table tbody td.empty")
        finally:
            br.close()
