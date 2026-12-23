"""The Timers page in a real browser (#105, #204): the empty state, a form per kind, start/pause/reset on the live cards,
the quick timer and the side menu (a select on phones). 1280x800 and 390x844. Synthetic data only. Skipped when
/usr/bin/chromium or Playwright is missing."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.helpers import section
from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-timers-password-77"
DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2etimers")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"displays": {"wall": {}},
                                   "pages": {"fixed": {"grid": {"cols": 12, "rows": 12},
                                                       "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--config", str(cfg), "--data-dir", str(tmp / "data")], cwd=ROOT, env=env, stdout=log,
                            stderr=subprocess.STDOUT)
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


def login(br, base, size, user="admin", password=PW):
    pg = br.new_context(viewport=size).new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
    pg.goto(base + "login")
    pg.fill("#username", user)
    pg.fill("#password", password)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    pg.goto(base + "timers")
    return pg, errors


def card(pg, name):
    return pg.locator("#live .live-card", has_text=name)


def saved(pg, table, text):
    pg.wait_for_selector("#def-box", state="hidden")
    pg.wait_for_selector(f"#{table} tbody td:has-text('{text}')")


def define(pg, errors):
    """From nothing: the empty state starts a quick timer (and makes the source), then one of each kind."""
    pg.wait_for_selector("#timer-empty")
    pg.click("#empty-countdown")                                     # refused after its source was made: a second try works
    pg.fill("#d-label", "First")
    pg.fill("#d-time", "09:30")
    pg.click("#d-more summary")
    pg.fill("#d-id", "Not an id!")
    pg.click("#def-save")
    pg.wait_for_selector(".modal #form-error:has-text('id')")
    assert [e for e in errors if "422" not in e] == []
    errors.clear()                                                   # the refusal itself is logged by the browser
    pg.fill("#d-id", "first")
    pg.click("#def-save")
    pg.wait_for_selector("#def-box", state="hidden")
    section(pg, "countdowns")
    pg.click("#countdowns button:has-text('Delete')")
    pg.click(".modal button.danger")
    section(pg, "running")
    pg.click("#empty-quick")
    card(pg, "quick timer").locator("button:has-text('Remove')").click()
    pg.wait_for_selector("#timer-empty")

    section(pg, "countdowns")
    pg.click(".def-add[data-kind=countdown]")
    assert pg.is_hidden("#d-hours") and pg.is_hidden("#d-days")      # only what a one-off countdown uses
    pg.click("#def-save")                                            # nothing filled in: said, nothing saved
    pg.wait_for_selector(".modal #form-error:has-text('name')")
    pg.fill("#d-label", "Stand-up")
    pg.select_option("#d-mode", "week")
    pg.click("#d-weekdays")
    pg.fill("#d-time", "09:30")
    assert "Ends" in pg.inner_text("#d-preview")
    pg.click("#def-save")
    saved(pg, "countdowns", "weekdays at 09:30")
    pg.wait_for_selector("#countdowns td.next:has-text('(in ')")
    pg.click("#countdowns button:has-text('Edit')")                  # the form reads back what it wrote
    assert pg.input_value("#d-time") == "09:30" and pg.locator("#d-days [aria-pressed=true]").count() == 5
    pg.click("#d-days [data-day=fri]")
    pg.click("#def-save")
    saved(pg, "countdowns", "Mon, Tue, Wed, Thu at 09:30")

    section(pg, "stopwatches")
    pg.click(".def-add[data-kind=stopwatch]")
    assert pg.is_hidden("#d-hours") and pg.is_hidden("#d-time")
    pg.fill("#d-label", "Test run")
    pg.click("#def-save")
    saved(pg, "durations", "Test run")
    pg.click(".def-add[data-kind=timer]")
    pg.fill("#d-label", "Tea")
    pg.fill("#d-min", "5")
    pg.click("#def-save")
    saved(pg, "durations", "5 min")
    pg.click(".def-add[data-kind=timer]")
    pg.fill("#d-label", "Gone")
    pg.click("#def-save")
    saved(pg, "durations", "Gone")
    pg.locator("#durations tbody tr", has_text="Gone").locator("button:has-text('Delete')").click()
    pg.click(".modal button.danger")
    pg.wait_for_selector("#durations tbody td:has-text('Gone')", state="detached")


def run(base, size, first):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg, errors = login(br, base, size)
            phone = size["width"] < 900
            assert pg.locator("select.sidenav-select").is_visible() == phone
            if first:
                define(pg, errors)
            section(pg, "running")
            tea = card(pg, "Tea")
            tea.wait_for()
            assert "ready" in tea.inner_text() and "05:00" in tea.inner_text()
            tea.locator("button:has-text('Start')").click()
            pg.wait_for_selector("#live .live-card:has-text('Tea'):has-text('running')")
            assert "ends " in tea.inner_text() and "(in 5 min)" in tea.inner_text()
            pause = tea.locator("button:has-text('Pause')")
            pause.focus()
            pg.wait_for_timeout(2500)        # the list refreshes each second without taking the focus away
            assert pause.evaluate("e => e === document.activeElement")
            pause.click()
            pg.wait_for_selector("#live .live-card:has-text('Tea'):has-text('paused')")
            tea.locator("button:has-text('Resume')").click()
            tea.locator("button:has-text('+1 min')").click()
            pg.wait_for_selector("#live .live-card:has-text('Tea'):has-text('05:5')")
            section(pg, "quick")
            pg.fill("#quick-label", "Pasta")
            pg.fill("#quick-minutes", "12")
            pg.click("#quick-form button[type=submit]")
            pasta = card(pg, "Pasta")
            pasta.wait_for()                 # starting one goes to "Running now"
            assert "11:5" in pasta.inner_text() or "12:00" in pasta.inner_text()
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth") <= size["width"]
            shot(pg, f"timers-page-{size['width']}")
            pasta.locator("button:has-text('Remove')").click()
            pg.wait_for_selector("#live .live-card:has-text('Pasta')", state="detached")
            tea.locator("button:has-text('Reset')").click()
            pg.wait_for_selector("#live .live-card:has-text('Tea'):has-text('ready')")
            for name in ("show", "ha", "countdowns"):
                section(pg, name)
                pg.wait_for_selector(f"#tab-{name}")
                assert pg.evaluate("document.documentElement.scrollWidth") <= size["width"]
                shot(pg, f"timers-{name}-{size['width']}")
            assert errors == [], errors
        finally:
            br.close()


def test_timers_page_desktop(base):
    run(base, DESKTOP, True)


def test_timers_page_phone(base):
    run(base, PHONE, False)
