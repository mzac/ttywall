"""Issues #229 and #199 in a real browser at 1280x800 and 390x844: the Pages list (and dashboards, themes, schedules)
is alphabetical by default (natural, case-insensitive), sortable by header (aria-sort, keyboard), has a Sort by select on
phones, and remembers the sort in localStorage and in the URL hash next to the tab name."""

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

# (name, title, cols, rows, boxes)
PAGES = [("page10", "Ten", 12, 12, 1), ("zeta", "Alpha title", 6, 6, 1), ("Alpha", "Zulu title", 24, 12, 2),
         ("page2", "Two", 12, 12, 1), ("mid", "", 8, 8, 1)]
PAGE_ORDER = ["Alpha", "mid", "page2", "page10", "zeta"]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2esort")
    port = free_port()
    data = tmp / "data"
    imp = tmp / "import.yaml"
    pages = {n: {"title": t, "grid": {"cols": c, "rows": r}, "boxes": [{"widget": "problems", "at": [0, k, c, 1]} for k in range(b)]}
             for n, t, c, r, b in PAGES}
    pages = {n: ({k: v for k, v in d.items() if k != "title"} if not d["title"] else d) for n, d in pages.items()}
    imp.write_text(yaml.safe_dump({
        "pages": pages,
        "dashboards": {"night": {"pages": ["page2", "page10"], "every": 30}, "Day": {"pages": ["Alpha"], "every": 5},
                       "dash10": {"pages": ["mid"]}, "dash2": {"pages": ["mid"]}},
        "schedules": {"sched10": {"start": "22:00", "end": "06:00", "set": {"screen": "off"}},
                      "sched2": {"start": "21:00", "end": "05:00", "set": {"screen": "off"}}},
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
    """Sort like a person: header buttons on a wide screen, the Sort by select on a phone (the header row is hidden there)."""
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


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_pages_sorted_sortable_remembered(base, size, request):
    tag = request.node.callspec.id
    phone = size["width"] < 700
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays#pages")
            pg.wait_for_selector("#pages tbody tr[data-id]")
            # alphabetical, natural, case-insensitive: page2 before page10, Alpha first
            assert order(pg, "pages") == PAGE_ORDER
            assert pg.get_attribute("#pages th[data-sort=id]", "aria-sort") == "ascending"
            shot(pg, f"pages-default-{tag}")
            if phone:
                assert pg.is_visible("#tab-pages .sortsel select")
                pg.select_option("#tab-pages .sortsel select", "id:descending")
            else:
                assert not pg.is_visible("#tab-pages .sortsel select")
                pg.click("#pages th[data-sort=id] button")  # click again reverses
            assert order(pg, "pages") == PAGE_ORDER[::-1]
            assert pg.get_attribute("#pages th[data-sort=id]", "aria-sort") == "descending"
            assert "sort=id" in pg.evaluate("location.hash") and pg.evaluate("location.hash").startswith("#pages&")
            # keyboard on another column: grid size (numeric: 6x6 < 8x8 < 12x12 ...)
            if phone:
                sort(pg, "#tab-pages", "pages", "grid")
            else:
                pg.focus("#pages th[data-sort=grid] button")
                pg.keyboard.press("Enter")
            assert pg.get_attribute("#pages th[data-sort=grid]", "aria-sort") == "ascending"
            assert order(pg, "pages") == ["zeta", "mid", "page2", "page10", "Alpha"]
            assert pg.get_attribute("#pages th[data-sort=id]", "aria-sort") == "none"
            # title: empty titles first, then by title
            sort(pg, "#tab-pages", "pages", "title")
            assert order(pg, "pages") == ["mid", "zeta", "page10", "page2", "Alpha"]
            # filter
            pg.fill("#tab-pages input[type=search]", "page")
            assert order(pg, "pages") == ["page10", "page2"]
            pg.fill("#tab-pages input[type=search]", "")
            # remembered after a reload; the tab stays selected, the hash carries the sort
            pg.reload()
            pg.wait_for_selector("#pages tbody tr[data-id]")
            assert pg.is_visible("#pages")
            assert pg.get_attribute("#pages th[data-sort=title]", "aria-sort") == "ascending"
            assert order(pg, "pages")[0] == "mid"
            shot(pg, f"pages-title-{tag}")
            # to another tab and back: the remembered sort shows in the hash again
            pg.evaluate("location.hash = 'dashboards'")
            pg.wait_for_function("location.hash === '#dashboards'")
            pg.evaluate("location.hash = 'pages'")
            pg.wait_for_function("location.hash.startsWith('#pages&') && location.hash.includes('sort=title')")
            # a link wins over the remembered view
            pg.goto(base + "displays#pages&sort=boxes&dir=descending")
            pg.wait_for_selector("#pages tbody tr[data-id]")
            assert order(pg, "pages")[0] == "Alpha"
            # back to the default
            sort(pg, "#tab-pages", "pages", "id")
            assert order(pg, "pages") == PAGE_ORDER and pg.evaluate("location.hash") == "#pages"
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_other_lists_sorted(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays#dashboards")
            pg.wait_for_selector("#dashboards tbody tr[data-id]")
            assert order(pg, "dashboards") == ["dash2", "dash10", "Day", "night"]
            sort(pg, "#tab-dashboards", "dashboards", "every")
            assert order(pg, "dashboards")[-1] == "night"
            shot(pg, f"dashboards-{tag}")
            pg.goto(base + "schedules")
            pg.wait_for_selector("#schedules tbody tr[data-id]")
            assert order(pg, "schedules") == ["sched2", "sched10"]
            sort(pg, "main", "schedules", "start")
            assert order(pg, "schedules") == ["sched2", "sched10"]  # 21:00 before 22:00
            sort(pg, "main", "schedules", "start", "descending")
            assert order(pg, "schedules") == ["sched10", "sched2"]
            pg.goto(base + "themes")
            pg.wait_for_selector("#themes tbody tr[data-id]")
            names = order(pg, "themes")
            assert len(names) > 1 and names == sorted(names, key=lambda s: s.lower())
            assert pg.get_attribute("#themes th[data-sort=id]", "aria-sort") == "ascending"
            # a filter field now (issue #199); the Sort by select shows on phones only
            assert pg.is_visible("main input[type=search]")
            assert pg.is_visible("main .sortsel select") == (size["width"] < 700)
            shot(pg, f"themes-{tag}")
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()
