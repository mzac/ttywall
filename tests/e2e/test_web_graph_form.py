"""The graph widget's options as a form in the page editor (#330). At 1280x800 and 390x844."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port, shot
from tests.e2e.test_web_page_editor import DESKTOP, PHONE, PW, open_editor

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
OPT = "#page-boxes input[aria-label='box options as JSON']"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2egraph")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "gw", "type": "selftest", "wan_series": True}]}))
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
    proc.wait(10)


@pytest.mark.parametrize("size,name", [(DESKTOP, "desktop"), (PHONE, "phone")])
def test_graph_form(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, size, "graph-" + name)
            pg.select_option("#pe-pick", "0")
            pg.select_option("#pe-widget", "problems")
            assert not pg.locator("#pe-graph").is_visible()
            pg.select_option("#pe-widget", "gw.graph")
            assert pg.locator("#pe-graph").is_visible()
            assert pg.locator("#pe-graph-title").input_value() == "INTERNET"      # defaults show
            assert pg.locator("#pe-graph-strip").is_checked()
            assert pg.locator("#pe-graph-down").input_value() == "wan.rx"
            pg.fill("#pe-graph-title", "FIBRE"); pg.press("#pe-graph-title", "Tab")
            pg.fill("#pe-graph-link", "Backup line"); pg.press("#pe-graph-link", "Tab")
            assert pg.locator("#pe-graph-subtitle").input_value() == ""
            pg.fill("#pe-graph-subtitle", "Backup line via node1"); pg.press("#pe-graph-subtitle", "Tab")
            pg.fill("#pe-graph-hours", "6"); pg.press("#pe-graph-hours", "Tab")
            pg.uncheck("#pe-graph-strip")
            pg.select_option("#pe-graph-pixels", "off")
            pg.click("#pe-graph summary")
            pg.fill("#pe-graph-loss", ""); pg.press("#pe-graph-loss", "Tab")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert o == {"title": "FIBRE", "link": "Backup line", "subtitle": "Backup line via node1", "hours": 6, "strip": False, "pixels": "off", "loss": ""}, o
            shot(pg, "graph-form-" + name)
            pg.check("#pe-graph-strip")
            pg.fill("#pe-graph-title", "INTERNET"); pg.press("#pe-graph-title", "Tab")
            o = json.loads(pg.locator(OPT).first.input_value())
            assert "strip" not in o and "title" not in o, o                          # a default is not written
            pg.click("#pe-undo")
            assert pg.locator("#pe-graph-title").input_value() == "FIBRE"            # the form follows undo
            pg.fill("#pe-graph-subtitle", ""); pg.press("#pe-graph-subtitle", "Tab")
            assert "subtitle" not in json.loads(pg.locator(OPT).first.input_value())  # empty = built, not written
            pg.click("#pe-adv > summary")
            pg.locator(OPT).first.fill(json.dumps({"title": "X", "stats": False, "extra": 1}))
            assert pg.locator("#pe-graph-title").input_value() == "X"
            assert not pg.locator("#pe-graph-stats").is_checked()
            pg.check("#pe-graph-stats")
            assert json.loads(pg.locator(OPT).first.input_value()) == {"title": "X", "extra": 1}   # other keys kept
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
