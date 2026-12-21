"""Home Assistant pickers in the page editor (#284): the entity, label and area options of the Home Assistant widgets
offer the lists the configured source reads (read-only; a fake Home Assistant, synthetic data). 1280x800 and 390x844."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, PW, open_editor
from tests.plugins.fakes.ha import FakeHA

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

TOKEN = "e2e-ha-page-token-5521"
OPT = "#page-boxes input[aria-label='box options as JSON']"


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    loop = asyncio.new_event_loop()
    ha = FakeHA(token=TOKEN)
    ready = threading.Event()
    box: dict = {}

    def run() -> None:
        asyncio.set_event_loop(loop)
        box["url"] = loop.run_until_complete(ha.start())
        ready.set()
        loop.run_forever()

    th = threading.Thread(target=run, daemon=True)
    th.start()
    assert ready.wait(10)
    tmp = tmp_path_factory.mktemp("e2eHApage")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "ha", "type": "homeassistant", "url": box["url"],
                                                "token_env": "E2E_HA_PAGE_TOKEN"}]}))
    envv = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    envv.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
                TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"), E2E_HA_PAGE_TOKEN=TOKEN)
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--config", str(cfg), "--data-dir", str(tmp / "data")], cwd=ROOT, env=envv,
                            stdout=open(tmp / "server.log", "wb"), stderr=subprocess.STDOUT)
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
    yield url, ha
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    asyncio.run_coroutine_threadsafe(ha.stop(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    th.join(5)


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_page_editor_pickers(env, size, name):
    base, ha = env
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "hapick-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "ha.entities")
            pg.wait_for_selector("#pe-opts-form button[data-choices=areas]")
            # one area (radio), from the area registry
            pg.click("#pe-opts-form button[data-choices=areas]")
            pg.wait_for_selector(".pick-list input[type=radio]")
            assert pg.locator(".pick-list input[type=radio]").count() >= 1
            first = pg.locator(".pick-list input[type=radio]").first
            area = first.get_attribute("value")
            first.check()
            shot(pg, "ha-page-areas-" + name)
            pg.click(".pick-apply")
            pg.wait_for_selector(".pick-list", state="detached")
            assert json.loads(pg.locator(OPT).first.input_value())["area"] == area
            # several entities (checkboxes)
            pg.click("#pe-opts-form button[data-choices=entities]")
            pg.wait_for_selector(".pick-list input[value='sensor.office_temperature']")
            pg.check(".pick-list input[value='sensor.office_temperature']")
            pg.click(".pick-apply")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o["entities"] == ["sensor.office_temperature"] and o["area"] == area, o
            pg.click("#pe-opts-form button[data-choices=labels]")
            pg.wait_for_selector(".pick-list input[value='ttywall-alert']")
            pg.check(".pick-list input[value='ttywall-alert']")
            pg.click(".pick-apply")
            assert json.loads(pg.locator(OPT).first.input_value())["label"] == "ttywall-alert"
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            shot(pg, "ha-page-form-" + name)
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
    assert ha.violations == []
