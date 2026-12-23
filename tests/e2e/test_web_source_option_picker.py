"""The picker of an option that names another source (``x-ttywall.source_types``, #570): the source forms (energy) and
the page editor's widget options (timer ``from``). At 1280x800 and 390x844."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, add_source, free_port, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, PW, open_editor

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _start(tmp, plugins):
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": plugins}))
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
            return url, proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    pytest.fail("server did not start: " + (tmp / "server.log").read_text())


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


HA = [{"id": i, "type": "homeassistant", "url": "http://127.0.0.1:9", "entities": ["sensor.example_power"]}
      for i in ("ha1", "ha2")]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    url, proc = _start(tmp_path_factory.mktemp("e2esrcpick"), [*HA, {"id": "tmr", "type": "timer"}])
    yield url
    _stop(proc)


@pytest.fixture(scope="module")
def empty(tmp_path_factory):
    url, proc = _start(tmp_path_factory.mktemp("e2esrcpick0"), [{"id": "clk", "type": "clock"}])
    yield url
    _stop(proc)


def _sources(br, base, size):
    pg = br.new_context(viewport=size).new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(base + "login")
    pg.fill("#username", "admin"); pg.fill("#password", PW)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    pg.goto(base + "sources")
    return pg, errors


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_energy_source_picker(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg, errors = _sources(br, base, size)
            add_source(pg, "energy")
            pg.fill("#src-id", "power-" + name)
            pg.fill("#f-source", "later-ha")  # a source that does not exist yet can be typed
            pg.click("button.pick-source")
            pg.wait_for_selector(".pick-list input[value='ha1']")
            assert pg.locator(".pick-list input[value='ha2']").count() == 1
            assert pg.locator(".pick-list input[value='tmr']").count() == 0  # only homeassistant sources
            assert pg.locator(".pick-list input[value='later-ha']").is_checked()  # the typed id is kept
            shot(pg, "source-option-picker-" + name)
            pg.check(".pick-list input[value='ha2']")
            pg.click(".pick-apply")
            assert pg.locator("#f-source").input_value() == "ha2"
            pg.fill("#f-pv", "sensor.example_pv")
            shot(pg, "source-option-form-" + name)
            pg.click("#source-form button[type=submit]")
            pg.wait_for_selector(f"#sources-body tr[data-id='power-{name}']")
            assert errors == [], errors
        finally:
            br.close()


def test_picker_without_a_source_yet(empty):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg, errors = _sources(br, empty, PHONE)
            add_source(pg, "energy")
            pg.click("button.pick-source")
            pg.wait_for_selector(".pick-list p")
            assert "No homeassistant source is configured yet" in pg.locator(".pick-list").inner_text()
            assert errors == [], errors
        finally:
            br.close()


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_timer_from_picker_in_the_page_editor(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "srcpick-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "tmr.list")
            pg.click("#pe-opts-form button.pick-source")
            pg.check(".pick-list input[value='ha1']")
            pg.check(".pick-list input[value='ha2']")
            pg.click(".pick-apply")
            assert pg.locator("#f-from").input_value() == "ha1\nha2"
            opts = pg.locator("#page-boxes input[aria-label='box options as JSON']").first.input_value()
            assert json.loads(opts)["from"] == ["ha1", "ha2"]
            shot(pg, "source-option-editor-" + name)
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
