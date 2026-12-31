"""The Alerts page with sub-tabs in a real browser at desktop and phone size: tabs and hash, the shared Save bar,
the dirty marker, cross-tab validation, overrides as lists with dialogs, rules, the text budget, locked mode.

Skipped when /usr/bin/chromium or Playwright is missing. ``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, Watch, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-alerts-password-88"
SIZES = ({"width": 1280, "height": 800}, {"width": 390, "height": 844})
IDS = ["desktop", "phone"]
TABS = ("flashing", "ack-mute", "overrides", "rules")


def start(tmp, extra: dict | None = None):
    http = free_port()
    cfg = tmp / "cfg.yaml"
    doc = {"server": {"http": {"listen": f"127.0.0.1:{http}"}, "timezone": "UTC"},
           "displays": {"wall": {"pages": ["main"]}},
           "pages": {"main": {"title": "Main", "grid": {"cols": 12, "rows": 12},
                              "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
           "plugins": [{"id": "demo", "type": "selftest", "interval": "2s",
                        "items": [{"key": "demo/disk", "title": "Demo disk", "severity": "crit"}]}]}
    doc.update(extra or {})
    cfg.write_text(yaml.safe_dump(doc))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTPS_LISTEN="", TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "ttywall", "--config", str(cfg), "--data-dir", str(tmp / "data")],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{http}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(base + "livez", timeout=1).read()
            return proc, base
        except OSError:
            time.sleep(0.05)
    proc.kill()
    pytest.fail("server did not start")


@pytest.fixture
def srv(tmp_path):
    proc, base = start(tmp_path)
    yield base
    proc.terminate()
    proc.wait(10)


@pytest.fixture
def locked_srv(tmp_path):
    proc, base = start(tmp_path, {"problems": {"flash": {"crit": "until_ack"}},
                                  "rules": [{"match": {"source": "demo"}, "action": "ignore"}]})
    yield base
    proc.terminate()
    proc.wait(10)


def login(br, base, size):
    ctx = br.new_context(viewport=size)
    pg = ctx.new_page()
    pg.goto(base + "login")
    pg.fill("#username", "admin")
    pg.fill("#password", PW)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    return ctx, pg


def api(pg, method, path, body=None):
    return pg.evaluate("""async ([m, p, b]) => {
      const t = document.querySelector('meta[name=csrf-token]').content;
      const r = await fetch('/api/v1/' + p, {method: m, credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': t}, body: b === null ? undefined : JSON.stringify(b)});
      return {status: r.status, body: await r.json().catch(() => ({}))};
    }""", [method, path, body])


def until(pg, expr: str, timeout: float = 5.0) -> None:
    """Poll a JS expression from Python (page.wait_for_function evals a string, which the page's CSP refuses)."""
    end = time.time() + timeout
    while time.time() < end:
        if pg.evaluate(expr):
            return
        time.sleep(0.05)
    raise AssertionError("timed out: " + expr)


def shown(pg):
    return pg.evaluate("[...document.querySelectorAll('[data-tabpanel]')].filter(p => !p.hidden).map(p => p.id)")


def no_overflow(pg):
    return pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_alerts_tabs(srv, size):
    base, phone = srv, size["width"] < 640
    sfx = "phone" if phone else "desktop"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            w = Watch(pg)

            # 1. tabs follow the hash
            pg.goto(base + "alerts")
            assert shown(pg) == ["tab-flashing"]
            assert pg.get_attribute("#tabl-flashing", "aria-selected") == "true"
            for t in TABS:
                pg.goto(base + "alerts#" + t)
                assert shown(pg) == ["tab-" + t], t
            pg.goto(base + "alerts#nonsense")
            assert shown(pg) == ["tab-flashing"]
            pg.focus("#tabl-flashing")
            pg.keyboard.press("ArrowRight")
            until(pg, "!document.getElementById('tab-ack-mute').hidden")
            assert shown(pg) == ["tab-ack-mute"]

            # 2. the Save bar belongs to two tabs
            for t, vis in zip(TABS, (True, True, False, False)):
                pg.goto(base + "alerts#" + t)
                assert pg.is_visible("#alerts-savebar") is vis, t

            # 3. flashing: the minutes box appears only for "then solid after", dirty marker, save, persistence
            pg.goto(base + "alerts")
            assert pg.is_hidden("#calm-warn")
            pg.select_option("#flash-warn", "calm_after")
            assert pg.is_visible("#calm-warn")
            pg.fill("#calm-warn", "7")
            assert "unsaved change" in pg.inner_text("#alerts-dirty")
            shot(pg, f"alerts-after-flashing-{sfx}")
            pg.click("#alerts-save")
            pg.wait_for_selector("#save-result:has-text('Saved')")
            assert pg.inner_text("#alerts-dirty") == "Saved." and pg.is_hidden("#alerts-savebar .savebar-discard")
            pg.reload()
            assert pg.input_value("#flash-warn") == "calm_after" and pg.input_value("#calm-warn") == "7"

            # 4. a validation error on another tab switches to it
            pg.click("#tabl-ack-mute"); pg.fill("#mute-default", ""); pg.click("#tabl-flashing")
            pg.click("#alerts-save")
            until(pg, "location.hash === '#ack-mute'")
            pg.wait_for_selector("#form-error:has-text('mute')")
            until(pg, "document.activeElement.id === 'mute-default'")
            pg.fill("#mute-default", "30")

            # 5. the master switch
            pg.goto(base + "alerts")
            assert "Flashing is on" in pg.inner_text("#flash-state")
            with pg.expect_event("load"):
                pg.click("#flash-now")
            assert "Flashing is off" in pg.inner_text("#flash-state")
            with pg.expect_event("load"):
                pg.click("#flash-now")
            assert "Flashing is on" in pg.inner_text("#flash-state")

            # 6. acknowledge and mute
            pg.goto(base + "alerts#ack-mute")
            assert "Not muted" in pg.inner_text("#mute-state")
            assert api(pg, "POST", "mute", {"minutes": 10})["status"] in (200, 201, 204)
            pg.reload()
            assert "Muted until" in pg.inner_text("#mute-state")
            api(pg, "DELETE", "mute")
            pg.check("#ack-forever")
            assert pg.is_disabled("#ack-ttl")
            pg.uncheck("#ack-forever")
            assert pg.is_enabled("#ack-ttl") and pg.input_value("#ack-ttl") == "1440"
            shot(pg, f"alerts-ack-mute-{sfx}")

            # 7. overrides
            pg.goto(base + "alerts#overrides")
            assert "no source overrides" in pg.inner_text("#ov-sources")
            assert "no display overrides" in pg.inner_text("#ov-displays")
            shot(pg, f"alerts-overrides-empty-{sfx}")
            pg.goto(base + "alerts")
            pg.select_option("#flash-unknown", "until_ack")   # unsaved edit that must survive an override save
            pg.goto(base + "alerts#overrides")
            pg.click("#ov-source-add")
            pg.wait_for_selector(".modal #ovs-source")
            pg.click("#ovs-save")
            pg.wait_for_selector(".modal #form-error:has-text('at least one')")
            pg.select_option("#ovs-warn", "calm_after")
            assert pg.is_visible("#ovs-warn-min") and pg.is_hidden("#ovs-crit-min")
            # three severities stay compact, on a phone too (stacked pairs must not grow to their flex-basis)
            assert pg.evaluate("document.getElementById('ovs-modes').getBoundingClientRect().height") < 330
            pg.select_option("#ovs-warn", "")
            pg.check("#ovs-never")
            assert pg.is_disabled("#ovs-warn")
            assert pg.evaluate(UNLABELLED) == []
            shot(pg, f"alerts-overrides-dialog-{sfx}")
            pg.click("#ovs-save")
            pg.wait_for_selector(".modal", state="detached")
            assert "demo" in pg.inner_text("#ov-sources") and "never flashes" in pg.inner_text("#ov-sources")
            assert pg.inner_text("#ov-count") == "1"
            st = api(pg, "GET", "settings/problems")["body"]
            assert json.dumps(st).count('"never_flash": true') == 1 and st["settings"]["sources"]["demo"]["never_flash"] is True
            assert pg.is_disabled("#ov-source-add")  # every source has one now

            pg.click("#ov-display-add")
            pg.wait_for_selector(".modal #ovd-display")
            pg.select_option("#ovd-signal", "header")
            pg.click("#ovd-save")
            pg.wait_for_selector(".modal", state="detached")
            assert "whole-screen signal: header bar only" in pg.inner_text("#ov-displays")
            assert pg.inner_text("#ov-count") == "2"
            shot(pg, f"alerts-overrides-{sfx}")
            pg.click("#ov-displays button:has-text('Edit')")
            pg.wait_for_selector(".modal #ovd-signal")
            assert pg.input_value("#ovd-signal") == "header" and pg.is_disabled("#ovd-display")
            pg.click("#ovd-cancel"); pg.wait_for_selector(".modal", state="detached")
            pg.click("#ov-displays button:has-text('Remove')")
            pg.wait_for_selector(".modal[role=alertdialog]")
            pg.click(".modal button:has-text('Remove override')")
            pg.wait_for_selector("#ov-displays:has-text('no display overrides')")
            pg.click("#ov-sources button:has-text('Remove')")
            pg.click(".modal button:has-text('Remove override')")
            pg.wait_for_selector("#ov-sources:has-text('no source overrides')")
            # the unsaved Flashing edit was neither saved nor lost
            assert api(pg, "GET", "settings/problems")["body"]["settings"]["flash"].get("unknown") != "until_ack"
            assert no_overflow(pg)

            # 8. rules
            pg.goto(base + "alerts#rules")
            assert pg.is_visible("#rule-add")
            pg.click("#rule-add")
            pg.wait_for_selector(".modal #rule-source")
            assert pg.is_visible("#rule-for")
            # the fifth field is in view without scrolling the dialog (not merely inside the window: nothing covers it)
            assert pg.evaluate("""(() => { const e = document.getElementById('rule-for'), r = e.getBoundingClientRect();
              return r.bottom <= innerHeight && document.elementFromPoint(r.left + r.width / 2, r.bottom - 3) === e; })()""")
            txt = pg.inner_text(".modal")
            assert "(glob" not in txt and "k=v, k=v" not in txt
            shot(pg, f"alerts-rule-dialog-{sfx}")
            pg.fill("#rule-key", "pod/ci/*"); pg.check("#rule-ignore")
            assert pg.is_disabled("#rule-cap")
            pg.click("#rule-save")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.inner_text("#rule-count") == "1" and "pod/ci/*" in pg.inner_text("#rule-rows")
            shot(pg, f"alerts-rules-{sfx}")
            pg.click("#rule-rows button:has-text('Delete')")
            pg.click(".modal button:has-text('Delete rule')")
            pg.wait_for_selector("#rule-rows:has-text('no rules')")
            assert pg.is_hidden("#rule-count")

            # 9. text budget
            pg.goto(base + "alerts")
            for t in ("flashing", "ack-mute"):
                assert pg.locator(f"#tab-{t} p.dim").count() == 0
            for t in ("overrides", "rules"):
                ps = pg.locator(f"#tab-{t} p.dim")
                assert ps.count() == 1 and len(ps.inner_text()) < 120
            # the info tips (#560) hold the longer explanations: only the text always on the page counts
            body = pg.evaluate("(() => { const c = document.body.cloneNode(true);"
                               " c.querySelectorAll('.info-tip').forEach(t => t.remove()); return c.textContent; })()")
            assert "stored default" not in body and "this moment" not in body

            # 10. phone: no sideways page scroll, every control named
            for t in TABS:
                pg.goto(base + "alerts#" + t)
                assert no_overflow(pg), t
                assert pg.evaluate(UNLABELLED) == [], t
            shot(pg, f"alerts-rules-{sfx}")
            pg.goto(base + "alerts#flashing"); shot(pg, f"alerts-flashing-{sfx}")
            assert w.take() == []
            ctx.close()
        finally:
            br.close()


def test_alerts_locked(locked_srv):
    base = locked_srv
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, SIZES[0])
            for t in ("flashing", "ack-mute", "overrides", "rules"):
                pg.goto(base + "alerts#" + t)
                assert "Managed by the configuration file" in pg.inner_text("#tab-" + t), t
            for t in ("flashing", "ack-mute", "overrides", "rules"):
                pg.goto(base + "alerts#" + t)
                assert pg.is_hidden("#alerts-savebar")
            pg.goto(base + "alerts#overrides")
            assert pg.is_disabled("#ov-source-add") and pg.is_disabled("#ov-display-add")
            pg.goto(base + "alerts#rules")
            assert pg.is_disabled("#rule-add")
            assert pg.locator("#rule-rows button:has-text('View')").count() == 1
            assert pg.locator("#rule-rows button:has-text('Edit')").count() == 0
            pg.click("#rule-rows button:has-text('View')")
            pg.wait_for_selector(".modal #rule-source")
            assert pg.is_hidden("#rule-save") and pg.is_enabled("#rule-cancel") and pg.is_disabled("#rule-source")
            pg.click("#rule-cancel"); pg.wait_for_selector(".modal", state="detached")
            pg.goto(base + "alerts")
            assert pg.is_enabled("#flash-now") and pg.is_disabled("#flash-crit")
            ctx.close()
        finally:
            br.close()


def _refuse(pg, pattern, method, field, message):
    """Answer the write route with a 422 that names ``field`` (the server's own refusals are tested in tests/web)."""
    body = json.dumps({"error": {"code": "invalid", "message": message, "field": field}})
    pg.route(pattern, lambda route: route.fulfill(status=422, content_type="application/json", body=body)
             if route.request.method == method else route.continue_())


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_alerts_error_field_marks_inputs(srv, size):
    """#411: a refusal naming a setting marks that input with its message next to it: the main form on another tab,
    a per-source override dialog and the rule dialog."""
    base, sfx = srv, ("phone" if size["width"] < 640 else "desktop")
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            # the shared Save bar: ack_ttl lives on another tab
            pg.goto(base + "alerts")
            _refuse(pg, "**/api/v1/settings/problems", "PUT", "ack_ttl", "ack_ttl: must be a duration")
            pg.click("#alerts-save")
            until(pg, "location.hash === '#ack-mute'")
            until(pg, "document.activeElement.id === 'ack-ttl'")
            assert pg.get_attribute("#ack-ttl", "aria-invalid") == "true"
            assert "must be a duration" in pg.inner_text("#tab-ack-mute .field-msg")
            shot(pg, f"alerts-field-ack-{sfx}")
            pg.fill("#ack-ttl", "60")   # typing clears the mark and the text
            assert pg.locator(".field-msg").count() == 0
            assert pg.get_attribute("#ack-ttl", "aria-invalid") is None

            # a per-source override: sources.<id>.flash.<sev>
            pg.goto(base + "alerts#overrides")
            pg.unroute_all()
            _refuse(pg, "**/api/v1/settings/problems", "PUT", "sources.demo.flash.warn", "flash.warn: not a mode")
            pg.click("#ov-source-add")
            pg.wait_for_selector(".modal #ovs-source")
            pg.select_option("#ovs-warn", "until_ack")
            pg.click("#ovs-save")
            pg.wait_for_selector(".modal #ovs-warn[aria-invalid=true]")
            assert "not a mode" in pg.inner_text(".modal .field-msg")
            until(pg, "document.activeElement.id === 'ovs-warn'")
            shot(pg, f"alerts-field-override-{sfx}")
            assert no_overflow(pg)
            # the minutes of "then solid after" and the never-flash checkbox (its text goes after the whole label)
            pg.unroute_all()
            _refuse(pg, "**/api/v1/settings/problems", "PUT", "sources.demo.flash.warn.calm_after", "calm_after: too short")
            pg.select_option("#ovs-warn", "calm_after")
            pg.click("#ovs-save")
            pg.wait_for_selector(".modal #ovs-warn-min[aria-invalid=true]")
            assert pg.locator(".modal .field-msg").count() == 1 and pg.get_attribute("#ovs-warn", "aria-invalid") is None
            assert pg.evaluate("document.querySelector('#ovs-warn-wrap + .field-msg') !== null")
            pg.unroute_all()
            _refuse(pg, "**/api/v1/settings/problems", "PUT", "sources.demo.never_flash", "never_flash: true or false")
            pg.select_option("#ovs-warn", "")
            pg.check("#ovs-never")
            pg.click("#ovs-save")
            pg.wait_for_selector(".modal #ovs-never[aria-invalid=true]")
            assert pg.evaluate("document.querySelector('label.inline + .field-msg') !== null")
            assert "true or false" in pg.inner_text(".modal .field-msg")
            shot(pg, f"alerts-field-never-{sfx}")
            assert no_overflow(pg)

            # the rule dialog: 0.cap -> rule-cap (a fresh load drops the edited override dialog)
            pg.goto(base + "alerts#rules")
            pg.reload()
            pg.unroute_all()
            _refuse(pg, "**/api/v1/settings/rules", "PUT", "0.cap", "rule 0: cap: bad severity")
            pg.click("#rule-add")
            pg.wait_for_selector(".modal #rule-source")
            pg.fill("#rule-key", "pod/ci/*")
            pg.select_option("#rule-cap", "warn")
            pg.click("#rule-save")
            pg.wait_for_selector(".modal #rule-cap[aria-invalid=true]")
            assert "bad severity" in pg.inner_text(".modal .field-msg")
            until(pg, "document.activeElement.id === 'rule-cap'")
            shot(pg, f"alerts-field-rule-{sfx}")
            assert no_overflow(pg)
        finally:
            br.close()
