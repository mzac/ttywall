"""Issue #144 in a real browser at 1280x800 and 390x844: Displays > Pages > "New from template" asks which source fills
each role, creates normal pages and a dashboard, and the new pages are in the list and open in the page editor. A
display's Settings offers the same templates and picks the new dashboard."""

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
    tmp = tmp_path_factory.mktemp("e2etpl")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "clk", "type": "clock"}], "pages": {}, "dashboards": {}}))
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


def _post(pg, path, doc):
    return pg.evaluate("""([p, d]) => { const t = document.querySelector('meta[name=csrf-token]'); return fetch('/api/v1/' + p,
      {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': t ? t.content : ''}, body: JSON.stringify(d)}).then(r => r.status); }""",
                       [path, doc])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_add_from_template(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "pages")
            pg.wait_for_selector("#page-new")
            for sid, typ in ((f"hz-{tag}", "hazards"), (f"wx-{tag}", "weather")):
                cfg = {"name": "Home"} if typ == "weather" else {}
                assert _post(pg, "plugins", {"id": sid, "type": typ, "config": cfg, "enabled": False}) == 201
            pg.reload()
            pg.click("#page-new")
            pg.click("#page-newtpl")
            pg.wait_for_selector("#tpl-go")
            roles = pg.eval_on_selector_all(".tpl-roles [data-role]", "n => n.map(s => s.dataset.role)")
            assert roles == ["weather", "station", "hazards", "indoor", "outdoor"]
            pg.select_option(".tpl-roles [data-role=weather]", f"wx-{tag}")
            assert pg.input_value(".tpl-roles [data-role=station]") == ""      # no weatherflow source: those boxes are left out
            pg.fill("#tpl-name", f"wx{tag}")
            shot(pg, f"template-dialog-{tag}")
            pg.click("#tpl-go")
            pg.wait_for_selector(f"#pages tbody tr[data-id='wx{tag}-now']", state="attached")
            for k in ("now", "hours", "days", "charts", "around"):
                assert pg.query_selector(f"#pages tbody tr[data-id='wx{tag}-{k}']") is not None
            # editable like any page: the editor opens on it and shows the source the role was given
            pg.click(f"#pages tbody tr[data-id='wx{tag}-now'] .act")
            pg.wait_for_selector("#page-box:not([hidden])")
            assert pg.input_value("#page-id") == f"wx{tag}-now"
            shot(pg, f"template-page-{tag}")
            pg.click("#page-cancel")
            # the same name again: refused, nothing overwritten
            pg.click("#page-new")
            pg.click("#page-newtpl")
            pg.wait_for_selector("#tpl-go")
            pg.fill("#tpl-name", f"wx{tag}")
            pg.click("#tpl-go")
            pg.wait_for_selector(".tpl-form .error:has-text('already in use')")
            assert not [e for e in pg.errors if "409" not in e]
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_pick_a_template_when_assigning_a_display(base, size, request):
    """A display's Settings offers "New dashboard from a template": the dashboard is created, chosen and, with Save, shown."""
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays")
            assert _post(pg, "plugins", {"id": f"wa-{tag}", "type": "weather", "config": {}, "enabled": False}) == 201
            assert _post(pg, "displays", {"name": f"lobby-{tag}"}) == 201
            pg.reload()
            pg.click(f"#displays tbody tr:has-text('lobby-{tag}') >> button[data-act=assign]")
            pg.click("#assign-newtpl")
            pg.wait_for_selector("#tpl-go")
            pg.select_option("#tpl-pick", label="Weather (graphics)")
            pg.select_option(".tpl-roles [data-role=weather]", f"wa-{tag}")
            pg.fill("#tpl-name", f"g{tag}")
            shot(pg, f"template-assign-dialog-{tag}")
            pg.click("#tpl-go")
            pg.wait_for_selector("#assign-newtpl-info:has-text('Created')")
            assert pg.input_value("#assign-dashboard") == f"g{tag}"
            shot(pg, f"template-assign-chosen-{tag}")
            with pg.expect_event("load"):   # the Save reloads the page
                pg.click("#assign-form button[type=submit]")
            got = pg.evaluate("() => fetch('/api/v1/displays').then(r => r.json())")
            assert f"g{tag}" in [d.get("dashboard") for d in got["displays"] if d["name"] == f"lobby-{tag}"]
            assert not pg.errors
            ctx.close()
        finally:
            br.close()
