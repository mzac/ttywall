"""Issues #222 and #359 in a real browser at 1280x800 and 390x844: the Schedules page draws today's windows per display
on a 24 hour axis (one lane per schedule), the status API carries the same as ``timeline``, the display's settings on
the Displays page show it too, and a bar opens that schedule's editor."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port
from tests.e2e.test_web_theme_view import IDS, PW, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2etl")
    port = free_port()
    data = tmp / "data"
    imp = tmp / "import.yaml"
    imp.write_text(yaml.safe_dump({
        "pages": {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
        "schedules": {"night": {"start": "22:00", "end": "06:00", "set": {"screen": "off"}},
                      "lunch": {"start": "12:00", "end": "13:30", "displays": ["lobby"], "set": {"page": "main"}},
                      "other": {"start": "08:00", "end": "09:00", "displays": ["rack"], "set": {"theme": "dark16"}}},
    }))
    cfg = tmp / "cfg.yaml"
    cfg.write_text("server:\n  timezone: UTC\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    for args in (["import", str(imp)], ["display", "add", "lobby"]):
        r = subprocess.run([sys.executable, "-m", "ttywall", "config", "--data-dir", str(data), *args],
                           cwd=ROOT, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--config", str(cfg), "--data-dir", str(data)], cwd=ROOT, env=env, stdout=log,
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


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_schedules_timeline(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            # a browser in another zone still shows the server's (UTC) times
            ctx.new_cdp_session(pg).send("Emulation.setTimezoneOverride", {"timezoneId": "Asia/Tokyo"})
            pg.goto(base + "schedules")
            pg.wait_for_selector("#why .tl")
            # lobby: night + lunch; other schedules (for another display) are not drawn
            lanes = pg.eval_on_selector_all("#why .tl-name", "es => es.map(e => e.textContent)")
            assert sorted(lanes) == ["lunch", "night"]
            assert pg.locator("#why .tl-win[data-window='lunch']").count() == 1
            # night crosses midnight both ways: a piece at the start of the day (to 06:00) and one at the end (from 22:00)
            assert pg.locator("#why .tl-win[data-window='night']").count() == 2
            assert pg.locator("#why .tl-now").count() == 2
            api = pg.evaluate("fetch('/api/v1/schedules/status').then(r => r.json())")
            tl = api["displays"][0]["timeline"]
            assert {ln["schedule"] for ln in tl["lanes"]} == {"night", "lunch"}
            assert tl["to"] - tl["from"] == 86400
            lunch = next(ln for ln in tl["lanes"] if ln["schedule"] == "lunch")["windows"][0]
            assert lunch["to"] - lunch["from"] == 90 * 60
            pg.locator("#why .tl").first.scroll_into_view_if_needed()
            shot(pg, f"schedules-timeline-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            # a bar opens that schedule's editor
            # (the marker is at the server's time, which the test cannot set: whatever time of day it is, a marker
            # moved over the middle of the bar must not take the click, #559/#561)
            moved = pg.evaluate("""() => {
                const w = document.querySelector("#why .tl-win[data-window='lunch']"), r = w.getBoundingClientRect();
                const m = w.parentElement.querySelector('.tl-now'), tr = w.parentElement.getBoundingClientRect();
                m.style.left = ((r.left + r.width / 2 - tr.left) / tr.width * 100) + '%';
                const q = m.getBoundingClientRect();
                return document.elementFromPoint(q.left + q.width / 2, r.top + r.height / 2) === w;
            }""")
            assert moved, "the now marker swallows clicks on the window under it"
            assert pg.eval_on_selector_all("#why .tl-now", "ms => ms.map(m => getComputedStyle(m).pointerEvents)") == ["none"] * 2
            pg.locator("#why .tl-win[data-window='lunch']").click()
            pg.wait_for_selector("#sched-box:not([hidden])")
            assert pg.input_value("#sched-id") == "lunch"
            pg.keyboard.press("Escape")
            # the same timeline in the display's settings; its bars link to the schedule
            pg.goto(base + "displays")
            pg.locator("#displays button[data-act='assign']").first.click()
            pg.wait_for_selector("#assign-tl .tl-win")
            link = pg.locator("#assign-tl a.tl-win[data-window='lunch']")
            assert link.get_attribute("href") == "schedules#schedule=lunch"
            # 90 minutes is a narrow bar: the start only, in the server's zone; the tooltip has all of it
            assert link.text_content() == "12:00"
            assert link.get_attribute("title").startswith("12:00 - 13:30: page: main")
            shot(pg, f"displays-timeline-{tag}")
            # an unsaved change in the dialog: following the bar asks first, "Keep editing" stays
            pg.fill("#assign-rotate", "17")
            link.click()
            pg.click("button:has-text('Keep editing')")
            assert pg.is_visible("#assign-box") and "/displays" in pg.url
            link.click()
            pg.click("button:has-text('Discard changes')")
            pg.wait_for_selector("#sched-box:not([hidden])")
            assert pg.input_value("#sched-id") == "lunch"
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()
