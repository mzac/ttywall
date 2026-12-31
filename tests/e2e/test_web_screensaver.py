"""Screensaver (#89) in Display settings and the schedule editor, in a real browser at 1280x800 and 390x844.
``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_bell import _open_settings
from tests.e2e.test_web_custom_keys import SIZES, _login, server  # noqa: F401  (module fixture)
from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_screensaver_setting_in_the_browser(server, size):  # noqa: F811
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            name = f"saverwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            assert pg.input_value("#assign-ss-style") == "off"  # off by default
            pg.select_option("#assign-ss-style", "starfield")
            assert "draws this one in pixels" in pg.inner_text("#assign-ss-pixels")  # #793
            pg.select_option("#assign-ss-style", "pipes")
            assert "draws this one in pixels" in pg.inner_text("#assign-ss-pixels")
            pg.select_option("#assign-ss-style", "fire")
            assert "draws this one in pixels" in pg.inner_text("#assign-ss-pixels")
            pg.select_option("#assign-ss-style", "scribe")     # #889: its picture in graphics mode
            assert "draws this one in pixels" in pg.inner_text("#assign-ss-pixels")
            pg.eval_on_selector("#assign-mode", "e => e.value = 'graphics'")
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-img:not([hidden])")
            assert pg.eval_on_selector("#assign-ss-img", "i => i.decode().then(() => i.naturalWidth)") == 480
            pg.locator("#assign-ss-imgnote").scroll_into_view_if_needed()
            shot(pg, f"screensaver-scribe-{tag}")
            pg.eval_on_selector("#assign-mode", "e => e.value = 'text'")
            pg.select_option("#assign-ss-style", "orb")        # #892: and its picture
            assert "draws this one in pixels" in pg.inner_text("#assign-ss-pixels")
            pg.eval_on_selector("#assign-mode", "e => e.value = 'graphics'")
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-img[src*='orb-']:not([hidden])")
            assert pg.eval_on_selector("#assign-ss-img", "i => i.decode().then(() => i.naturalWidth)") == 480
            pg.locator("#assign-ss-imgnote").scroll_into_view_if_needed()
            shot(pg, f"screensaver-orb-{tag}")
            pg.eval_on_selector("#assign-mode", "e => e.value = 'text'")
            pg.select_option("#assign-ss-style", "pipes")
            pg.select_option("#assign-ss-speed", "slow")
            pg.fill("#assign-ss-after", "3")
            pg.locator("#assign-ss-pixels").scroll_into_view_if_needed()
            shot(pg, f"screensaver-speed-{tag}")
            pg.fill("#assign-ss-resume", "20")  # #556 options
            pg.uncheck("#assign-ss-int-key")
            pg.check("#assign-ss-acked")
            pg.check("#assign-ss-with")
            pg.check(".assign-ss-pl[value=rain]")
            pg.locator("#assign-ss-style").scroll_into_view_if_needed()
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-pic:not([hidden]) span")
            assert "all clear since" in pg.inner_text("#assign-ss-pic")
            assert pg.input_value("#assign-ss-pstyle") == "pipes"  # the preview follows the style until one is picked
            before = pg.inner_text("#assign-ss-pic")
            pg.select_option("#assign-ss-pstyle", "wireframe")
            pg.click("#assign-ss-preview")
            pg.wait_for_function("t => document.querySelector('#assign-ss-pic').textContent !== t", arg=before)
            assert "\u2500" not in pg.inner_text("#assign-ss-pic")  # no pipes left
            shot(pg, f"screensaver-setting-{tag}")
            pg.eval_on_selector("#assign-mode", "e => e.value = 'graphics'")    # #89: the pixel version's picture
            pg.select_option("#assign-ss-pstyle", "plasma")
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-img:not([hidden])")
            assert pg.eval_on_selector("#assign-ss-img", "i => i.decode().then(() => i.naturalWidth)") == 480
            assert not pg.is_visible("#assign-ss-pic") and "still of what the display draws" in pg.inner_text("#assign-ss-imgnote")
            pg.locator("#assign-ss-imgnote").scroll_into_view_if_needed()
            shot(pg, f"screensaver-pixel-preview-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert pg.evaluate("(() => { const i = document.querySelector('#assign-ss-img').getBoundingClientRect(); return i.right <= window.innerWidth; })()")
            pg.eval_on_selector("#assign-mode", "e => e.value = 'text'")
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-pic:not([hidden]) span")
            assert not pg.is_visible("#assign-ss-img")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_event("load"):
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            assert pg.input_value("#assign-ss-style") == "pipes" and pg.input_value("#assign-ss-after") == "3"
            assert pg.input_value("#assign-ss-speed") == "slow" and "draws this one in pixels" in pg.inner_text("#assign-ss-pixels")
            assert pg.input_value("#assign-ss-resume") == "20" and not pg.is_checked("#assign-ss-int-key")
            assert pg.is_checked("#assign-ss-int-problem") and pg.is_checked("#assign-ss-acked") and pg.is_checked("#assign-ss-with")
            assert pg.is_checked(".assign-ss-pl[value=rain]") and not pg.is_checked(".assign-ss-pl[value=starfield]")
            pg.locator(".assign-ss-pl[value=rain]").scroll_into_view_if_needed()
            shot(pg, f"screensaver-options-{tag}")
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_screensaver_in_a_schedule(server, size):  # noqa: F811
    base, tag = server["base"], f"{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "schedules")
            pg.click("#sched-new")
            pg.wait_for_selector("#sched-box:not([hidden])")
            pg.fill("#sched-id", f"saver{tag}")
            pg.fill("#sched-start", "23:00"); pg.fill("#sched-end", "07:00")
            pg.select_option("#set-screensaver", "rain")
            shot(pg, f"screensaver-schedule-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            with pg.expect_response(lambda r: "/schedules/" in r.url and r.request.method == "PUT") as resp:
                pg.click("#sched-form button[type=submit]")
            assert resp.value.status in (200, 201)
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_a_saver_that_is_not_installed_survives_a_save(server, size):  # noqa: F811
    """A setting naming an external saver this server does not have (any more) is shown and kept by the form."""
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    put = """async ([url, doc]) => (await fetch(url, {method: 'PUT', body: JSON.stringify(doc), headers: {
        'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}})).status"""
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            name = f"gonewall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            url = base + f"api/v1/displays/{name}/assignment"
            assert pg.evaluate(put, [url, {"screensaver": {"style": "x-gone", "playlist": ["rain", "x-old"]}}]) == 200
            for _ in range(2):  # as set, and again after the form saved it
                _open_settings(pg, base, name, phone)
                pg.click("#asec-tab-screensaver")
                assert pg.input_value("#assign-ss-style") == "x-gone"
                assert pg.is_checked(".assign-ss-pl[value=x-old]") and pg.is_checked(".assign-ss-pl[value=rain]")
                pg.locator(".assign-ss-pl[value=x-old]").scroll_into_view_if_needed()
                shot(pg, f"screensaver-not-installed-{tag}")
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                pg.fill("#assign-ss-after", "4")
                with pg.expect_event("load"):
                    with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                        pg.click("#assign-form button[type=submit]")
                assert resp.value.status == 200
            assert errors == []
        finally:
            br.close()


OPTIONED = '''
from ttywall.plugin_api import Screensaver


class Word(Screensaver):
    api = 1
    name = "word"
    title = "a word"
    options_schema = {"type": "object", "properties": {
        "word": {"type": "string", "title": "Word", "description": "what is written", "default": "hello", "maxLength": 20},
        "rows": {"type": "integer", "title": "Rows", "minimum": 1, "maximum": 5, "default": 1},
        "colour": {"type": "string", "enum": ["white", "green"], "default": "white"},
        "bold": {"type": "boolean", "title": "Bold"}}}

    def start(self, ctx):
        self.o = ctx.options

    def draw(self, canvas):
        for y in range(self.o["rows"]):
            canvas.text(2, y + 1, self.o["word"], 2 if self.o["colour"] == "green" else 7)
'''


@pytest.fixture(scope="module")
def plugin_server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2esaver")
    (tmp / "plugins").mkdir()
    (tmp / "plugins" / "word.py").write_text(OPTIONED)
    http, https = free_port(), free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"},
                                              "timezone": "UTC"}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_NO_DROP="1", TTYWALL_PLUGIN_DIRS=str(tmp / "plugins"))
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
    yield {"base": base}
    proc.terminate()
    proc.wait(10)
    log.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_options_of_an_external_saver(plugin_server, size):
    base, tag, phone = plugin_server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            name = f"optwall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            pg.select_option("#assign-ss-style", "x-word")   # opens its options
            form = "#assign-ss-options details[data-saver=x-word] "
            pg.fill(form + "[data-name=ss-x-word-word]", "tty")
            pg.fill(form + "[data-name=ss-x-word-rows]", "3")
            pg.select_option(form + "[data-name=ss-x-word-colour]", "green")
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-pic:not([hidden]) span")
            assert pg.inner_text("#assign-ss-pic").count("tty") == 3    # the values of the form, not saved yet
            pg.locator(form + "[data-name=ss-x-word-word]").scroll_into_view_if_needed()
            shot(pg, f"screensaver-external-options-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_event("load"):
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            assert pg.input_value(form + "[data-name=ss-x-word-word]") == "tty"
            assert pg.input_value(form + "[data-name=ss-x-word-rows]") == "3"
            assert pg.input_value(form + "[data-name=ss-x-word-colour]") == "green"
            assert pg.input_value(form + "[data-name=ss-x-word-bold]") == ""
            pg.fill(form + "[data-name=ss-x-word-rows]", "9")           # out of range: refused, nothing saved
            pg.eval_on_selector("#assign-ss-options details", "d => d.open = false")
            sent = []
            pg.on("request", lambda r: sent.append(r.url) if r.method == "PUT" else None)
            pg.click("#assign-form button[type=submit]")
            assert pg.is_visible(form + "[data-name=ss-x-word-rows]")    # unfolded and marked, nothing sent
            assert sent == [] and errors == []
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_a_page_as_the_screensaver(server, size):  # noqa: F811
    """#905: a page is offered as a style, kept by the form, and started from the Control dialog."""
    base, tag, phone = server["base"], f"{size['width']}", size["width"] < 600
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            name = f"pagewall{tag}"
            pg.goto(base + "displays#add")
            pg.fill("#new-name", name); pg.click("#create-key")
            pg.wait_for_selector("#new-key:has-text('ttw_')")
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            style = pg.eval_on_selector("#assign-ss-style", "s => Array.from(s.options).map(o => o.value).find(v => v.startsWith('page:'))")
            pg.select_option("#assign-ss-style", style)
            assert "Shows that page" in pg.inner_text("#assign-ss-pixels")
            pg.check(f".assign-ss-pl[value='{style}']")
            pg.click("#assign-ss-preview")
            pg.wait_for_selector("#assign-ss-pic:not([hidden]) span")
            assert "all clear since" in pg.inner_text("#assign-ss-pic")
            pg.locator("#assign-ss-style").scroll_into_view_if_needed()
            shot(pg, f"screensaver-page-setting-{tag}")
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with pg.expect_event("load"):
                with pg.expect_response(lambda r: "/assignment" in r.url and r.request.method == "PUT") as resp:
                    pg.click("#assign-form button[type=submit]")
            assert resp.value.status == 200
            _open_settings(pg, base, name, phone)
            pg.click("#asec-tab-screensaver")
            assert pg.input_value("#assign-ss-style") == style and pg.is_checked(f".assign-ss-pl[value='{style}']")
            pg.goto(base + "schedules")
            assert pg.locator(f"#set-screensaver option[value='{style}']").count() == 1
            pg.goto(base + "pages#dashboards")
            assert pg.locator(f"#dash-ss option[value='{style}']").count() == 1
            assert errors == []
        finally:
            br.close()
