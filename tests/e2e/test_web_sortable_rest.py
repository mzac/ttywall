"""Issue #199 in a real browser at 1280x800 and 390x844: Displays, Users, History and Alerts rules sort by header and
filter with the shared TTYSort helper; Dashboards, Themes and Schedules have a filter field."""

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


def sort(pg, panel, table, col, direction="ascending"):
    if pg.is_visible(f"#{table} th[data-sort={col}] button"):
        for _ in range(2):
            if pg.get_attribute(f"#{table} th[data-sort={col}]", "aria-sort") == direction:
                break
            pg.click(f"#{table} th[data-sort={col}] button")
    else:
        pg.select_option(f"{panel} .sortsel select", f"{col}:{direction}")
    assert pg.get_attribute(f"#{table} th[data-sort={col}]", "aria-sort") == direction


def order(pg, table):
    return pg.eval_on_selector_all(f"#{table} tbody tr[data-id]:not([hidden])", "e => e.map(x => x.dataset.id)")


def filt(pg, panel, text):
    pg.fill(f"{panel} input[type=search]", text)


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_remaining_tables(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            # displays: by name, natural, filter
            pg.goto(base + "displays#displays")
            pg.wait_for_selector("#displays tbody tr[data-id]")
            assert order(pg, "displays") == ["Alpha", "node2", "node10"]
            sort(pg, "#tab-displays", "displays", "name", "descending")
            assert order(pg, "displays") == ["node10", "node2", "Alpha"]
            filt(pg, "#tab-displays", "node")
            assert order(pg, "displays") == ["node10", "node2"]
            filt(pg, "#tab-displays", "rename")   # the row's buttons and menus are not part of the filtered text
            assert order(pg, "displays") == []
            assert not pg.is_visible("#displays tbody tr[data-id]")
            filt(pg, "#tab-displays", "node")
            shot(pg, f"displays-sorted-{tag}")
            # dashboards, themes, schedules: filter fields
            pg.goto(base + "displays#dashboards")
            pg.wait_for_selector("#dashboards tbody tr[data-id]")
            filt(pg, "#tab-dashboards", "nig")
            assert order(pg, "dashboards") == ["night"]
            pg.goto(base + "schedules")
            pg.wait_for_selector("#schedules tbody tr[data-id]")
            filt(pg, "main", "sched2")
            assert order(pg, "schedules") == ["sched2"]
            pg.goto(base + "themes")
            pg.wait_for_selector("#themes tbody tr[data-id]")
            assert pg.locator("main input[type=search]").count() == 1
            # alerts rules: sorted by # by default; the filter finds a rule
            pg.goto(base + "alerts#rules")
            pg.wait_for_selector("#rule-rows tbody tr[data-id]")
            assert order(pg, "rule-rows") == ["1", "2"]
            sort(pg, "#tab-rules", "rule-rows", "id", "descending")
            assert order(pg, "rule-rows") == ["2", "1"]
            filt(pg, "#tab-rules", "zeta")
            assert order(pg, "rule-rows") == ["1"]
            # the sorted view is in the hash (#rules&sort=...): after a reload the Rules tab still has no Save bar
            assert pg.evaluate("location.hash").startswith("#rules&")
            pg.reload()
            pg.wait_for_selector("#rule-rows tbody tr[data-id]", state="attached")
            assert order(pg, "rule-rows") == ["1"]
            assert not pg.is_visible("#alerts-savebar")
            # a filtered-out row is not drawn (the phone's cards set their own display)
            assert not pg.is_visible("#rule-rows tbody tr[data-id='2']")
            shot(pg, f"rules-sorted-{tag}")
            # history: newest revision first, reversible; audit log filterable
            pg.goto(base + "history")
            revs = order(pg, "revisions")
            assert len(revs) >= 1 and revs == sorted(revs, key=int, reverse=True)
            assert pg.get_attribute("#revisions th[data-sort=id]", "aria-sort") == "descending"
            sort(pg, "main", "revisions", "id", "ascending")
            assert order(pg, "revisions") == sorted(revs, key=int)
            filt(pg, "main section:nth-of-type(2)", "no-such-actor")
            assert order(pg, "audit") == []
            shot(pg, f"history-sorted-{tag}")
            # users: sort and filter (a second user through the API)
            pg.goto(base + "settings#users")
            pg.wait_for_selector("#users-table tbody tr[data-id]")
            pg.evaluate("""() => fetch('api/v1/users', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json',
              'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content},
              body: JSON.stringify({name: 'bob', password: 'a-long-password-77', role: 'viewer'})})""")
            pg.reload()
            pg.wait_for_selector("#users-table tbody tr[data-id]")
            sort(pg, "#tab-users", "users-table", "id", "descending")
            assert order(pg, "users-table") == ["bob", "admin"]
            filt(pg, "#tab-users", "adm")
            assert order(pg, "users-table") == ["admin"]
            shot(pg, f"users-sorted-{tag}")
            ctx.close()
        finally:
            br.close()
