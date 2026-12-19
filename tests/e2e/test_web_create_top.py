"""Issue #231: every list in the web interface starts with its create action. With 30 pages and 30 dashboards the
New buttons are on screen without scrolling at 1280x800 and 390x844, wrap without sideways scrolling, and still work.
``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots."""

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

N = 30

# (page, tab or None, create button, the list it creates into)
CREATE = (("displays", "dashboards", "dash-new", "dashboards"),
          ("displays", "pages", "page-new", "pages"),
          ("themes", None, "theme-new", "themes"),
          ("schedules", None, "sched-new", "schedules"),
          ("alerts", "overrides", "ov-source-add", "ov-sources"),
          ("alerts", "overrides", "ov-display-add", "ov-displays"),
          ("alerts", "rules", "rule-add", "rule-rows"))


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2ect")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    pg = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}
    pages = {f"page{i:02d}": pg for i in range(N)}
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "clk", "type": "clock"}], "pages": pages,
                                   "dashboards": {f"dash{i:02d}": {"pages": ["page00"]} for i in range(N)}}))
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


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_create_buttons_on_top(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            for page, tab, btn, table in CREATE:
                pg.goto(base + page + (f"#{tab}" if tab else ""))
                pg.wait_for_load_state("networkidle")
                # the create button comes before its list in the document
                before = pg.evaluate("""([b, t]) => !!(document.getElementById(b).compareDocumentPosition(
                    document.getElementById(t)) & Node.DOCUMENT_POSITION_FOLLOWING)""", [btn, table])
                assert before, (page, btn)
            # the long lists: the buttons are in the first screen, inside the width, and the list is long
            for tab, btns, table in (("pages", ("page-new", "page-newcam", "page-newclock"), "pages"),
                                     ("dashboards", ("dash-new",), "dashboards")):
                pg.goto(base + "displays#" + tab)
                pg.wait_for_selector(f"#{table} tbody tr[data-id]")
                assert pg.locator(f"#{table} tbody tr[data-id]").count() == N
                assert pg.evaluate("window.scrollY") == 0
                for b in btns:
                    bb = pg.locator("#" + b).bounding_box()
                    assert bb and bb["y"] >= 0 and bb["y"] + bb["height"] <= size["height"], (b, bb)
                    assert bb["x"] >= 0 and bb["x"] + bb["width"] <= size["width"], (b, bb)
                    assert bb["height"] >= 24, (b, bb)  # tappable
                assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), tab
                shot(pg, f"create-top-{tab}-{tag}")
            # New page is the primary action and still opens the editor
            assert "primary" in pg.locator("#page-new").get_attribute("class")
            pg.goto(base + "displays#pages")
            pg.click("#page-new")
            pg.wait_for_selector(".modal.modal-editor #page-form")
            assert pg.errors == [], pg.errors
            ctx.close()
        finally:
            br.close()
