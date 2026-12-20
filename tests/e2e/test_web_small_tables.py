"""Issue #361 in a real browser at 1280x800 and 390x844: the small tables (Alerts overrides, pairing requests, Settings sessions, API
tokens, SSH viewer keys) sort by header (Sort by on phones) and filter with the shared TTYSort helper. A table alone on its tab keeps
its view in the URL hash; the tables that share a tab with another (overrides, sessions) never touch the hash."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import json
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port
from tests.e2e.test_web_theme_view import IDS, PW, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2esort2")
    port = free_port()
    data = tmp / "data"
    imp = tmp / "import.yaml"
    imp.write_text(yaml.safe_dump({
        "pages": {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 1]}]}},
        "dashboards": {"night": {"pages": ["main"]}, "day": {"pages": ["main"]}},
        "schedules": {"sched10": {"start": "22:00", "end": "06:00", "set": {"screen": "off"}},
                      "sched2": {"start": "21:00", "end": "05:00", "set": {"screen": "off"}}},
        "displays": {"node10": {"pages": ["main"]}, "node2": {"pages": ["main"]}, "Alpha": {"pages": ["main"]}},
        "problems": {"sources": {"zeta": {"never_flash": True}, "alpha": {"flash": {"crit": "until_ack"}}},
                     "displays": {"node10": {"never_flash": True}, "node2": {"never_flash": True}}},
        "rules": [{"match": {"source": "zeta"}, "action": "ignore"}, {"match": {"source": "alpha"}, "cap": "info"}],
    }))
    cfg = tmp / "cfg.yaml"
    cfg.write_text("{}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    r = subprocess.run([sys.executable, "-m", "ttywall", "config", "--data-dir", str(data), "import", str(imp)],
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


PAIRING = {"window": {"open": True, "until": 4102444800}, "server": {"https_url": None},
           "requests": [{"id": "r1", "code": "KQ7-2M1", "hostname": "pi-b", "address": "192.0.2.20", "cols": 240, "rows": 67},
                        {"id": "r2", "code": "AB3-9ZZ", "hostname": "pi-a", "address": "192.0.2.9", "cols": 160, "rows": 45}]}
KEYS = {"ssh_enabled": True, "viewer_keys": [
    {"id": 1, "name": "laptop", "type": "ssh-ed25519", "created": 1700000000, "keyboard": "off", "fingerprint": "SHA256:aaa"},
    {"id": 2, "name": "desk", "type": "ssh-ed25519", "created": 1600000000, "keyboard": "operate", "fingerprint": "SHA256:bbb"}]}


def filt(pg, panel, text):
    pg.fill(f"{panel} input[type=search]", text)


def sort(pg, panel, table, col, direction="ascending"):
    if pg.is_visible(f"#{table} th[data-sort={col}] button"):
        for _ in range(2):
            if pg.get_attribute(f"#{table} th[data-sort={col}]", "aria-sort") == direction:
                break
            btn = pg.locator(f"#{table} th[data-sort={col}] button")
            btn.evaluate("b => b.scrollIntoView({block: 'nearest'})")  # below the fold on a phone: Playwright's own scroll can race the tab code
            btn.click()
    else:
        pg.select_option(f"{panel} .sortsel select", f"{col}:{direction}")
    assert pg.get_attribute(f"#{table} th[data-sort={col}]", "aria-sort") == direction


def order(pg, table):
    return pg.eval_on_selector_all(f"#{table} tbody tr[data-id]:not([hidden])", "e => e.map(x => x.dataset.id)")


def post(pg, path, method, body):
    return pg.evaluate("""([p, m, b]) => fetch(p, {method: m, credentials: 'same-origin', headers: {'Content-Type': 'application/json',
      'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}, body: JSON.stringify(b)}).then(r => r.status)""",
                       [path, method, body])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_small_tables(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            # settings: tokens, sessions, SSH viewer keys
            pg.route("**/api/v1/viewer-keys", lambda r: r.fulfill(json=KEYS))
            pg.goto(base + "settings#tokens")
            pg.wait_for_selector("#tab-tokens")
            for name, scope in (("zed", "read"), ("alpha", "admin"), ("mid", "control")):  # the server is shared by both sizes
                assert post(pg, "api/v1/tokens", "POST", {"name": name + tag[0], "scope": scope}) == 201
            for t in pg.evaluate("() => fetch('api/v1/tokens', {credentials: 'same-origin'}).then(r => r.json()).then(d => d.tokens)"):
                if not t["name"].endswith(tag[0]):
                    assert post(pg, f"api/v1/tokens/{t['id']}", "DELETE", None) == 200
            pg.reload()
            pg.wait_for_selector("#tokens-table tbody tr[data-id]")
            assert order(pg, "tokens-table") == [n + tag[0] for n in ("alpha", "mid", "zed")]
            sort(pg, "#tab-tokens", "tokens-table", "id", "descending")
            assert order(pg, "tokens-table") == [n + tag[0] for n in ("zed", "mid", "alpha")]
            sort(pg, "#tab-tokens", "tokens-table", "scope", "ascending")
            assert order(pg, "tokens-table") == [n + tag[0] for n in ("alpha", "mid", "zed")]  # admin, control, read
            filt(pg, "#tab-tokens", "revoke")  # button labels are not matched
            assert order(pg, "tokens-table") == []
            filt(pg, "#tab-tokens", "mid")
            assert order(pg, "tokens-table") == ["mid" + tag[0]]
            assert pg.evaluate("location.hash").startswith("#tokens&sort=scope")
            shot(pg, f"tokens-sorted-{tag}")
            pg.goto(base + "settings#users")
            pg.wait_for_selector("#sessions-table tbody tr[data-id]", state="attached")
            assert set(order(pg, "sessions-table")) == {"admin"}
            sort(pg, "#tab-users", "sessions-table", "started", "descending")
            pg.fill("input[aria-controls=sessions-table]", "nobody")
            assert order(pg, "sessions-table") == []
            pg.fill("input[aria-controls=sessions-table]", "")
            assert order(pg, "sessions-table")
            assert pg.evaluate("location.hash") == "#users"  # sessions share the tab with the users table: not in the URL
            shot(pg, f"sessions-sorted-{tag}")
            ctx.close()
            ctx, pg = login(br, base, size)
            pg.route("**/api/v1/viewer-keys", lambda r: r.fulfill(json=KEYS))
            pg.goto(base + "settings#viewer-keys")
            pg.wait_for_selector("#vk-table tbody tr[data-id]", state="attached")
            assert order(pg, "vk-table") == ["desk", "laptop"]
            sort(pg, "#tab-viewer-keys", "vk-table", "added", "descending")
            assert order(pg, "vk-table") == ["laptop", "desk"]
            filt(pg, "#tab-viewer-keys", "bbb")
            assert order(pg, "vk-table") == ["desk"]
            shot(pg, f"viewerkeys-sorted-{tag}")
            # alerts overrides
            pg.goto(base + "alerts#overrides")
            pg.wait_for_selector("#ov-sources")
            pg.wait_for_selector("#ov-sources tbody tr[data-id]")
            assert order(pg, "ov-sources") == ["alpha", "zeta"]
            sort(pg, "#tab-overrides", "ov-sources", "id", "descending")
            assert order(pg, "ov-sources") == ["zeta", "alpha"]
            pg.fill("input[aria-controls=ov-sources]", "zeta")
            assert order(pg, "ov-sources") == ["zeta"]
            assert order(pg, "ov-displays") == ["node2", "node10"]
            pg.fill("input[aria-controls=ov-displays]", "no-such")
            assert order(pg, "ov-displays") == []
            assert pg.evaluate("location.hash") == "#overrides"
            pg.goto(base + "alerts")  # no tab in the URL: sorting an overrides table must not write one
            pg.wait_for_selector("#ov-displays tbody tr[data-id]", state="attached")
            pg.evaluate("document.querySelector('#ov-displays th[data-sort=behaviour] button').click()")
            assert pg.evaluate("location.hash") == ""
            shot(pg, f"overrides-sorted-{tag}")
            # pairing requests (answered by a stub; rebuilt on every refresh)
            pg.route("**/api/v1/pairing/requests", lambda r: r.fulfill(json=PAIRING))
            pg.goto(base + "displays#add")
            pg.wait_for_selector("#requests tbody tr[data-id]")
            assert order(pg, "requests") == ["AB3-9ZZ", "KQ7-2M1"]
            sort(pg, "#tab-add", "requests", "size", "descending")
            assert order(pg, "requests") == ["KQ7-2M1", "AB3-9ZZ"]
            filt(pg, "#tab-add", "approve")  # buttons are not matched
            assert order(pg, "requests") == []
            filt(pg, "#tab-add", "pi-a")
            assert order(pg, "requests") == ["AB3-9ZZ"]
            pg.wait_for_timeout(3500)  # the 3 s refresh keeps the view
            assert order(pg, "requests") == ["AB3-9ZZ"]
            assert pg.evaluate("location.hash").startswith("#add&sort=size")
            shot(pg, f"pairing-sorted-{tag}")
            assert not pg.errors, pg.errors
            ctx.close()
        finally:
            br.close()
