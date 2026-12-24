"""The incident history page (#543) in a real browser at 1280x800 and 390x844: linked from Problems, a bar per source
and the incidents of single objects, and the time span picker."""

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
    tmp = tmp_path_factory.mktemp("e2einc")
    port = free_port()
    data = tmp / "data"
    imp = tmp / "import.yaml"
    imp.write_text(yaml.safe_dump({
        "plugins": [{"id": "rack-checks", "type": "selftest", "interval": 1,
            "items": [{"key": "node/node1", "title": "node1 volume almost full on the backup partition", "severity": "warn"}],
            "events": [{"at": 2, "until": 4, "key": "node/ups-rack", "title": "ups-rack on battery", "severity": "crit"}]},
            {"id": "lan", "type": "selftest", "interval": 1, "items": [{"key": "a", "title": "a"}]}],
    }))
    cfg = tmp / "cfg.yaml"
    cfg.write_text("server:\n  timezone: UTC\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    for args in (["import", str(imp)],):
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
def test_incidents_page(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            errors = []
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            pg.goto(base + "problems")
            pg.get_by_role("link", name="Incident history").click()
            for _ in range(60):
                if pg.locator("#incidents tr.sev-crit td", has_text="open").count() == 0 \
                        and pg.locator("#incidents tr.sev-crit").count():
                    break
                pg.wait_for_timeout(500)
                pg.reload()
            assert pg.locator("#incidents tr.sev-crit").count() == 1
            assert pg.locator("#incidents tr.sev-warn").count() == 1
            assert pg.locator("#incident-sources svg.histbar rect.crit").count() == 1
            pg.select_option("select[name=hours]", "168")
            pg.get_by_role("button", name="Show").click()
            pg.wait_for_url("**hours=168**")
            assert pg.locator("#incidents tbody tr").count() == 2
            # the page itself never scrolls sideways (a wide table scrolls inside itself)
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors, errors
            shot(pg, f"incidents-{tag}")
        finally:
            br.close()
