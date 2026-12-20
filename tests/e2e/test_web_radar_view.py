"""#365: the Displays page shows a display's remembered radar view and resets it, in a real browser at 1280x800 and
390x844. ``TTYWALL_E2E_SCREENS=<dir>`` keeps the screenshots."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_custom_keys import PW, SIZES, _login
from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture
def server(tmp_path):
    http, https = free_port(), free_port()
    cfg = tmp_path / "cfg.yaml"
    box = [{"widget": "problems", "at": [0, 0, 12, 12]}]
    cfg.write_text(yaml.safe_dump({
        "server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"}, "timezone": "UTC"},
        "pages": {"main": {"title": "Main", "boxes": box},
                  "radar": {"title": "Radar", "boxes": box, "graphics": {"scene": "radar", "source": "demo"}}},
        "displays": {"wall": {}},
        "plugins": [{"id": "demo", "type": "selftest", "interval": "2s", "items": []}],
    }))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_NO_DROP="1", TTYWALL_ADMIN_PASSWORD=PW, PYTHONPATH=os.path.join(ROOT, "src"))
    data = tmp_path / "data"
    data.mkdir()
    subprocess.run([sys.executable, "-m", "ttywall", "config", "--data-dir", str(data), "display", "add", "wall"],
                   cwd=ROOT, env=env, check=True, capture_output=True)
    # the radar view that a keyboard left behind: range 50 km, 18.5 km east and north (26 km NE), sweep off
    code = ("import sys; from ttywall.settings.store import ProcessSettings, SettingsStore;"
            "s = SettingsStore.open(ProcessSettings(data_dir=sys.argv[1]));"
            "s.runtime_write({'version': 1, 'acks': {}, 'mute': None, 'displays': "
            "{'wall': {'radar': {'radar': [92.6, 18.5, 18.5, False]}}}}); s.close()")
    subprocess.run([sys.executable, "-c", code, str(data)], cwd=ROOT, env=env, check=True)
    log = open(tmp_path / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "ttywall", "--config", str(cfg), "--data-dir", str(data)],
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
        pytest.fail("server did not start: " + (tmp_path / "server.log").read_text())
    yield base
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


@pytest.mark.parametrize("size", SIZES, ids=["desktop", "phone"])
def test_displays_page_shows_and_resets_the_radar_view(server, size):
    base, tag = server, str(size["width"])
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = _login(br, base, size)
            pg.goto(base + "displays")
            row = pg.locator('#displays tbody tr[data-id="wall"]')
            text = row.locator(".radar-view").inner_text()
            assert "radar view radar:" in text and "range 50 NM" in text and "offset 14 NM NE" in text and "sweep off" in text, text
            shot(pg, f"radar-view-shown-{tag}")
            row.locator("details.menu summary").click()
            # the page reloads itself after the command: wait for that reload, a goto of our own would abort it
            with pg.expect_navigation():
                with pg.expect_response(lambda r: r.url.endswith("/command") and r.request.method == "POST") as resp:
                    row.locator('button[data-act="reset-radar"]').click()
            assert resp.value.status == 200 and "reset_radar_view" in resp.value.request.post_data
            pg.wait_for_load_state("load")
            assert pg.locator("#displays .radar-view").count() == 0
            shot(pg, f"radar-view-reset-{tag}")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        finally:
            br.close()
