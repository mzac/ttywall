"""The shared modal (issue #5) in a real browser at desktop and phone size: dialog semantics, focus trap, Esc,
focus return, the unsaved-changes question, confirm modals instead of confirm(), the full-screen sheet on phones,
and add/edit on the admin pages (sources, users, schedules, themes, displays).

Skipped when /usr/bin/chromium or Playwright is missing."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, add_source, free_port

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-modal-password-77"
SIZES = ({"width": 1280, "height": 800}, {"width": 390, "height": 844})


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2emodal")
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--data-dir", str(tmp / "data")], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(url + "livez", timeout=1).read()
            break
        except OSError:
            time.sleep(0.05)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield url
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def login(br, base, size):
    ctx = br.new_context(viewport=size)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("dialog", lambda d: (pg.errors.append("native dialog: " + d.message), d.dismiss()))  # confirm()/prompt() are gone
    pg.goto(base + "login")
    pg.fill("#username", "admin")
    pg.fill("#password", PW)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    return ctx, pg


def active_in_modal(pg):
    return pg.evaluate("!!document.activeElement.closest('.modal')")


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_modal_behaviour(base, size):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            phone = size["width"] < 640
            pg.goto(base + "sources")
            add_source(pg, "homeassistant")
            pg.wait_for_selector(".modal [id=src-id]")
            m = pg.locator(".modal")
            assert m.get_attribute("role") == "dialog" and m.get_attribute("aria-modal") == "true"
            title = pg.inner_text(".modal-head h2")
            assert "Home Assistant" in title or "homeassistant" in title.lower()
            assert pg.get_attribute(".modal", "aria-labelledby") == pg.get_attribute(".modal-head h2", "id")
            assert pg.evaluate("document.querySelector('main').inert") is True  # the page behind is inert
            assert active_in_modal(pg)
            assert pg.evaluate(UNLABELLED) == []
            box = m.bounding_box()
            if phone:  # a full-screen sheet
                assert box["width"] >= size["width"] - 1 and box["height"] >= size["height"] - 1
            else:
                assert box["width"] < size["width"] and box["x"] > 0
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            # focus stays inside while tabbing around
            for _ in range(40):
                pg.keyboard.press("Tab")
                assert active_in_modal(pg)
            for _ in range(40):
                pg.keyboard.press("Shift+Tab")
                assert active_in_modal(pg)
            # unchanged form: Esc closes at once, focus returns to the opener
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.evaluate("document.activeElement.id") == "new-source"
            assert pg.evaluate("document.querySelector('main').inert") is False
            # changed form: Esc asks; "Keep editing" keeps the typed text; "Discard changes" closes
            add_source(pg, "homeassistant")
            pg.fill("#src-id", "typed-name")
            pg.keyboard.press("Escape")
            pg.wait_for_selector(".modal:has-text('Discard changes?')")
            assert pg.locator(".modal").count() == 2
            assert pg.evaluate("document.activeElement.textContent") == "Keep editing"  # the safe answer has the focus
            pg.keyboard.press("Escape")  # Esc on the question = keep editing
            pg.wait_for_function("document.querySelectorAll('.modal').length === 1")
            assert pg.input_value("#src-id") == "typed-name"
            pg.click("#src-cancel")
            pg.click("button:has-text('Discard changes')")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.evaluate("document.activeElement.id") == "new-source"
            # the close button and the page's error line inside the dialog
            add_source(pg, "homeassistant")
            pg.click("#source-form button[type=submit]")
            pg.wait_for_selector(".modal #form-error:not(:empty)")
            pg.click(".modal-x")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.evaluate("document.querySelector('main').contains(document.getElementById('form-error'))")

            # a source is added, then deleted through a confirm modal
            add_source(pg, "homeassistant")
            pg.fill("#src-id", "clk")
            pg.click(".modal-x")
            pg.click("button:has-text('Discard changes')")
            add_source(pg, "clock")
            pg.fill("#src-id", "clk")
            pg.click("#source-form button[type=submit]")
            pg.wait_for_selector("#sources-admin tbody tr:has-text('clk')")
            pg.click("#sources-admin tbody tr:has-text('clk') >> button[data-act=delete]")
            pg.wait_for_selector(".modal[role=alertdialog]:has-text('Delete the source clk')")
            assert pg.evaluate("document.activeElement.textContent") == "Cancel"
            pg.click(".modal button:has-text('Cancel')")
            pg.wait_for_selector(".modal", state="detached")
            assert pg.locator("#sources-admin tbody tr:has-text('clk')").count() == 1
            pg.click("#sources-admin tbody tr:has-text('clk') >> button[data-act=delete]")
            pg.click(".modal button:has-text('Delete source')")
            pg.wait_for_selector("#sources-admin tbody tr:has-text('clk')", state="detached")

            # alerts: a rule is added in a dialog, listed, and deleted through a confirm modal
            pg.goto(base + "alerts#rules")
            pg.click("#rule-add")
            pg.wait_for_selector(".modal #rule-source")
            assert pg.evaluate(UNLABELLED) == []
            pg.fill("#rule-key", "pod/ci/*")
            pg.check("#rule-ignore")
            pg.click("#rule-save")
            pg.wait_for_selector(".modal", state="detached")
            assert "ignore" in pg.inner_text("#rule-rows") and "pod/ci/*" in pg.inner_text("#rule-rows")
            pg.click("#rule-rows button:has-text('Delete')")
            pg.wait_for_selector(".modal[role=alertdialog]")
            pg.click(".modal button:has-text('Delete rule')")
            pg.wait_for_selector("#rule-rows:has-text('no rules')")
            pg.reload()
            assert "no rules" in pg.inner_text("#rule-rows")

            # users: add in a dialog
            pg.goto(base + "users")
            assert pg.is_hidden("#nu-name")
            pg.click("#user-add")
            pg.wait_for_selector(".modal #nu-name")
            who = f"viewer{pg.viewport_size['width']}"   # one server for both sizes
            pg.fill("#nu-name", who)
            pg.fill("#nu-password", "a-long-enough-password")
            with pg.expect_navigation():   # saved: the page reloads, without asking about the dialog
                pg.click("#user-form button[type=submit]")
            pg.wait_for_selector(f"#users-table tbody tr:has-text('{who}')")
            pg.wait_for_load_state("load")   # the page was reloaded: a goto before "load" can be cancelled by its scripts

            # schedules and themes: add and edit dialogs
            pg.goto(base + "schedules")
            pg.click("#sched-new")
            pg.wait_for_selector(".modal #sched-id")
            pg.fill("#sched-id", "night")
            pg.select_option("#set-screen", "off")
            pg.click("#sched-form button[type=submit]")
            pg.wait_for_selector("#schedules tbody tr:has-text('night')")
            pg.click("#schedules tbody tr:has-text('night') >> button:has-text('Edit')")
            pg.wait_for_selector(".modal #sched-id[disabled]")
            pg.click("#sched-cancel")  # untouched: closes without a question
            pg.wait_for_selector(".modal", state="detached")
            pg.click("#schedules tbody tr:has-text('night') >> button:has-text('Delete')")
            pg.click(".modal button:has-text('Delete schedule')")
            pg.wait_for_selector("#schedules tbody tr:has-text('night')", state="detached")
            pg.goto(base + "themes")
            pg.click("#theme-new")
            pg.wait_for_selector(".modal #theme-id")
            assert pg.evaluate("document.querySelector('.modal-body').scrollWidth <= document.querySelector('.modal-body').clientWidth + 1")
            pg.click("#theme-cancel")
            pg.wait_for_selector(".modal", state="detached")

            # displays: Add display stays on the page; a dashboard-less display row has nothing to rename yet
            pg.goto(base + "displays#add")
            pg.fill("#new-name", "wall1")
            pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            pg.goto(base + "displays")
            row = "#displays tbody tr:has-text('wall1')"
            pg.click(row + " >> details.menu > summary"); pg.click(row + " >> button[data-act=rename]")
            pg.wait_for_selector(".modal input")
            assert pg.evaluate("document.activeElement.tagName") == "INPUT"
            pg.fill(".modal input", "wall2")
            pg.keyboard.press("Enter")
            pg.wait_for_selector("#displays tbody tr:has-text('wall2')")
            pg.click("#displays tbody tr:has-text('wall2') >> button[data-act=assign]")
            pg.wait_for_selector(".modal #assign-dashboard")
            pg.click("#assign-cancel")
            pg.wait_for_selector(".modal", state="detached")
            pg.click("#displays tbody tr:has-text('wall2') >> details.menu > summary"); pg.click("#displays tbody tr:has-text('wall2') >> button[data-act=delete]")
            pg.click(".modal button:has-text('Delete display')")
            pg.wait_for_selector("#displays tbody tr:has-text('wall2')", state="detached")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
