"""Issues #142 and #140 in a real browser at 1280x800 and 390x844: the Sources page is sorted by name, sortable by
clicking or keyboard (aria-sort), filterable and remembers both; deleting a used source shows where it is used."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port
from tests.e2e.test_web_theme_view import IDS, SIZES, login, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

from tests.e2e.test_web_theme_view import PW  # noqa: E402
NAMES = ["zulu", "alpha", "Mike", "node-clock", "bravo", "node10", "node2", "yank", "xray"]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    yield from _server(tmp_path_factory, [])


@pytest.fixture(scope="module")
def base_cats(tmp_path_factory):
    # #254: two more sources of a second category (network)
    yield from _server(tmp_path_factory, [{"id": "net-a", "type": "ping", "targets": ["192.0.2.1"]}, {"id": "net-b", "type": "ping", "targets": ["192.0.2.2"]}])


def _server(tmp_path_factory, extra):
    tmp = tmp_path_factory.mktemp("e2esrc")
    port = free_port()
    data = tmp / "data"
    imp = tmp / "import.yaml"
    plugins = [{"id": n, "type": "clock"} for n in NAMES]
    plugins[1]["type"] = "selftest"
    plugins[1]["interval"] = "2s"
    plugins[3]["enabled"] = False
    plugins += extra
    imp.write_text(yaml.safe_dump({
        "general": {"self_source": False},  # #461: no built-in self row among the sorted test sources
        "plugins": plugins,
        "pages": {"home": {"title": "Home", "grid": {"cols": 12, "rows": 12},
                           "boxes": [{"widget": "zulu.clock", "title": "Time", "at": [0, 0, 6, 6]}]},
                  "yank-page": {"title": "Yank page", "grid": {"cols": 12, "rows": 12}, "boxes": [
                      {"widget": "yank.clock", "title": "Y1", "at": [0, 0, 6, 6]}, {"widget": "yank.clock", "at": [6, 0, 6, 6]},
                      {"widget": "problems", "at": [0, 6, 12, 6]}]},
                  "xray-page": {"title": "Xray page", "grid": {"cols": 12, "rows": 12}, "boxes": [
                      {"widget": "xray.clock", "title": "X1", "at": [0, 0, 12, 6]}, {"widget": "problems", "at": [0, 6, 12, 6]}]},
                  "broken": {"title": "Broken", "grid": {"cols": 12, "rows": 12}, "boxes": [
                      {"widget": "ghost.clock", "title": "Lost", "at": [0, 0, 12, 6]}, {"widget": "problems", "at": [0, 6, 12, 6]}]}},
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


def sort_click(pg, key):
    """Click a column header; on phones the headers are hidden (cards), so the Sort by select does the same."""
    if pg.is_visible(f"th[data-sort={key}] button"):
        pg.click(f"th[data-sort={key}] button")
        return
    cur = pg.get_attribute(f"th[data-sort={key}]", "aria-sort")
    pg.select_option("#src-sortsel", f"{key}:{'descending' if cur == 'ascending' else 'ascending'}")


def order(pg):
    # without the greyed row of the turned-off built-in self source (#757)
    return pg.eval_on_selector_all("#sources-body tr[data-id]:not([hidden]):not([data-builtin])", "e => e.map(x => x.dataset.id)")


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_sources_sorted_filtered_remembered(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            # case-insensitive, natural order: node2 before node10
            assert order(pg) == ["alpha", "bravo", "Mike", "node-clock", "node2", "node10", "xray", "yank", "zulu"]
            assert pg.get_attribute("th[data-sort=id]", "aria-sort") == "ascending"
            shot(pg, f"sources-default-{tag}")
            # click reverses, keyboard (Enter on the focused header button) sorts by another column
            sort_click(pg, "id")
            assert order(pg)[0] == "zulu" and pg.get_attribute("th[data-sort=id]", "aria-sort") == "descending"
            if pg.is_visible("th[data-sort=state] button"):
                pg.focus("th[data-sort=state] button")
                pg.keyboard.press("Enter")
            else:
                sort_click(pg, "state")
            assert pg.get_attribute("th[data-sort=state]", "aria-sort") == "ascending"
            assert pg.get_attribute("th[data-sort=id]", "aria-sort") == "none"
            assert order(pg)[0] == "node-clock"  # by meaning: "disabled" before "fresh"
            sort_click(pg, "state")
            assert order(pg)[-1] == "node-clock"
            sort_click(pg, "state")
            # filter by name, type and state
            pg.fill("#src-filter", "selftest")
            assert order(pg) == ["alpha"]
            pg.fill("#src-filter", "DISABLED")
            assert order(pg) == ["node-clock"]
            pg.fill("#src-filter", "nothing like this")
            assert order(pg) == [] and pg.is_visible("#src-none")
            pg.click("#src-clear")
            assert len(order(pg)) == len(NAMES) and pg.input_value("#src-filter") == ""
            pg.fill("#src-filter", "o")
            shot(pg, f"sources-filter-{tag}")
            # chips: counts, filter, hash
            assert pg.get_attribute("[data-chip=all]", "aria-pressed") == "true"
            pg.fill("#src-filter", "")
            pg.click("[data-chip=disabled]")
            assert order(pg) == ["node-clock"] and "show=disabled" in pg.evaluate("location.hash")
            assert pg.get_attribute("[data-chip=disabled]", "aria-pressed") == "true"
            assert "(2)" in pg.inner_text("[data-chip=disabled]")   # and the turned-off built-in self
            pg.click("[data-chip=all]")
            assert len(order(pg)) == len(NAMES)
            if pg.is_visible("#src-sortsel"):  # phones: the Sort by select
                pg.select_option("#src-sortsel", "id:descending")
                assert order(pg)[0] == "zulu"
                shot(pg, f"sources-chips-{tag}")
                pg.select_option("#src-sortsel", "state:ascending")
            else:
                assert not pg.is_visible("#src-sortsel")
            pg.fill("#src-filter", "o")
            # remembered after a reload
            pg.fill("#src-filter", "clock")
            pg.reload()
            assert pg.get_attribute("th[data-sort=state]", "aria-sort") == "ascending"
            assert pg.input_value("#src-filter") == "clock"
            assert "sort=state" in pg.evaluate("location.hash") and "q=clock" in pg.evaluate("location.hash")
            # a link with the view in the hash wins over the remembered one
            pg.goto(base + "sources#sort=id&dir=descending&q=node")
            assert order(pg) == ["node10", "node2", "node-clock"]
            assert pg.get_attribute("th[data-sort=id]", "aria-sort") == "descending"
            pg.fill("#src-filter", "")
            sort_click(pg, "id")
            assert order(pg) == ["alpha", "bravo", "Mike", "node-clock", "node2", "node10", "xray", "yank", "zulu"]
            assert pg.evaluate("location.hash") == ""
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_delete_of_used_source_lists_pages(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click("#sources-body tr[data-id=zulu] button[data-act=delete]")
            pg.wait_for_selector("#in-use-list")
            txt = pg.inner_text("#in-use-list")
            assert 'page "Home"' in txt and 'box "Time"' in txt and "zulu.clock" in txt
            assert pg.get_attribute("#in-use-list a", "href") == "displays?page=home&box=1#pages"
            shot(pg, f"sources-in-use-{tag}")
            pg.click(".modal button.primary")
            pg.wait_for_selector(".modal", state="detached")
            # an unused source gets the ordinary confirmation and is deleted
            gone = "bravo" if size["width"] > 800 else "Mike"  # the server is shared by both sizes
            pg.click(f"#sources-body tr[data-id={gone}] button[data-act=delete]")
            pg.click(".modal button.danger")
            pg.wait_for_selector(f"#sources-body tr[data-id={gone}]", state="detached")
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_delete_source_and_remove_its_boxes(base, size, request):
    tag = request.node.callspec.id
    sid = "yank" if size["width"] > 800 else "xray"  # the server is shared by both sizes
    n = 2 if sid == "yank" else 1
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            pg.click(f"#sources-body tr[data-id={sid}] button[data-act=delete]")
            pg.wait_for_selector("#in-use-list")
            btn = pg.locator("#src-del-boxes")
            assert btn.inner_text() == ("Delete source and remove those 2 boxes" if n == 2 else "Delete source and remove that 1 box")
            assert "is still used by" in pg.inner_text(".modal") and "cannot be deleted" not in pg.inner_text(".modal")
            shot(pg, f"sources-remove-boxes-{tag}")
            btn.click()
            pg.wait_for_selector(f"#sources-body tr[data-id={sid}]", state="detached")
            pg.goto(base + "displays?page=" + sid + "-page#pages")  # deep link: the editor of that page opens
            pg.wait_for_selector("#page-box:visible")
            assert pg.input_value("#page-id") == sid + "-page"
            assert pg.locator("#page-boxes tbody tr.box").count() == 1  # only the problems box is left
            shot(pg, f"page-after-remove-{tag}")
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_box_with_missing_source_is_marked_in_editor_and_about(base, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays?page=broken&box=1#pages")
            pg.wait_for_selector("#page-box:visible")
            assert pg.locator("#pe-overlay .pe-b.missing").count() == 1
            assert "source deleted" in pg.inner_text("#pe-overlay .pe-b.missing")
            assert pg.locator("#page-boxes tbody tr.box.missing").count() == 1
            assert "deleted" in pg.inner_text("#pe-missing")
            assert pg.input_value("#pe-widget") == "ghost.clock"  # not a blank choice
            assert "source deleted" in pg.inner_text("#pe-widget option[data-gone]")
            pg.wait_for_function("document.getElementById('preview').textContent.indexOf('does not exist') >= 0")
            shot(pg, f"editor-missing-{tag}")
            pg.goto(base + "about")
            txt = pg.inner_text("main") if pg.locator("main").count() else pg.inner_text("body")
            assert "1 box points at missing sources" in txt and "ghost" in txt
            shot(pg, f"about-list-{tag}")
            pg.click("a[href^='displays?page=broken']")
            pg.wait_for_selector("#page-box:visible")
            shot(pg, f"about-missing-{tag}")
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_sources_category_chips(base_cats, size, request):
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base_cats, size)
            pg.goto(base_cats + "sources")
            chips = pg.eval_on_selector_all("#src-cats [data-catchip]", "e => e.map(x => x.dataset.catchip)")
            assert chips == ["all", "network", "time", "builtin"]  # #795: menu order, not by label
            assert pg.get_attribute("[data-catchip=all]", "aria-pressed") == "true"
            assert pg.eval_on_selector_all("#sources-body tr[data-id]:not([hidden]) td:nth-child(3)", "e => new Set(e.map(x => x.textContent)).size") == 3
            pg.click("[data-catchip=network]")
            assert order(pg) == ["net-a", "net-b"] and "cat=network" in pg.evaluate("location.hash")
            assert "(2)" in pg.inner_text("[data-catchip=network]")
            shot(pg, f"sources-category-{tag}")
            pg.reload()   # remembered
            assert pg.get_attribute("[data-catchip=network]", "aria-pressed") == "true" and order(pg) == ["net-a", "net-b"]
            pg.fill("#src-filter", "net-b")
            assert order(pg) == ["net-b"]
            pg.fill("#src-filter", "")
            pg.click("[data-catchip=all]")
            assert len(order(pg)) == len(NAMES) + 2
            # the Category column sorts (by label, then by name)
            sort_click(pg, "category")
            assert pg.get_attribute("th[data-sort=category]", "aria-sort") == "ascending"
            assert order(pg)[:2] == ["alpha", "bravo"] and order(pg)[-2:] == ["net-a", "net-b"]
            sort_click(pg, "category")
            assert order(pg)[:2] == ["net-a", "net-b"]
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_sources_cards_on_phone(base, size, request):
    """#198: a card per source at 640px or narrower (no sideways scrolling, actions reachable), the table above."""
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            phone = pg.viewport_size["width"] <= 640
            assert pg.evaluate("getComputedStyle(document.querySelector('#sources-body tr[data-id]')).display") == ("grid" if phone else "table-row")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            if phone:
                assert pg.evaluate("getComputedStyle(document.querySelector('#sources-admin thead')).display") == "none"
                row = pg.locator("#sources-body tr[data-id=alpha]")
                for act in ("edit", "test", "disable", "delete"):
                    b = row.locator(f"button[data-act={act}]")
                    assert b.is_visible()
                    assert pg.evaluate("e => { const r = e.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth }", b.element_handle())
                pg.click("[data-chip=disabled]")
                assert order(pg) == ["node-clock"]
                pg.fill("#src-filter", "zzz")
                assert order(pg) == []
            shot(pg, f"sources-cards-{tag}")
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_source_test_marks_refused_option(base, size, request):
    """#411: a Test refusal about one option (``field``) marks that input with the message next to it; typing clears it.
    The route is mocked: the server's own answer is tested in tests/web/test_m10.py."""
    import json

    from tests.e2e.test_web_m10 import add_source
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "sources")
            add_source(pg, "homeassistant")
            pg.wait_for_selector("#f-url")
            pg.route("**/api/v1/plugins/*/test", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"ok": False, "field": "url", "message": "url: must start with http:// or https://"})))
            pg.fill("#f-url", "ftp://192.0.2.10")
            pg.click("#src-test")
            pg.wait_for_selector("#f-url[aria-invalid=true]")
            assert "must start with" in pg.inner_text("#source-form .field-msg")
            assert "Failed" in pg.inner_text("#src-test-result")
            shot(pg, f"sources-test-field-{tag}")
            pg.fill("#f-url", "http://192.0.2.10")
            assert pg.locator("#source-form .field-msg").count() == 0
            assert pg.get_attribute("#f-url", "aria-invalid") is None
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_used_by_links_stay_under_an_ingress_path_prefix(base, size, request):
    """#754: the links of the "Source in use" dialog and of About's missing sources are relative, so a click stays under
    the path prefix (a browser route strips it like the Home Assistant Supervisor does)."""
    tag = request.node.callspec.id
    prefix = "api/hassio_ingress/tok/"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            ctx.route(f"**/{prefix}**", lambda route: route.fulfill(
                response=route.fetch(url=route.request.url.replace(prefix, ""))))
            pg.goto(base + prefix + "sources")
            pg.click("#sources-body tr[data-id=zulu] button[data-act=delete]")
            pg.click("#in-use-list a")
            pg.wait_for_selector("#page-box:visible")
            assert pg.url.startswith(base + prefix + "displays?page=home&box=1")
            assert pg.input_value("#page-id") == "home"
            shot(pg, f"ingress-in-use-link-{tag}")
            pg.goto(base + prefix + "about")
            pg.click("a[href^='displays?page=broken']")
            pg.wait_for_selector("#page-box:visible")
            assert pg.url.startswith(base + prefix + "displays?page=broken&box=1")
            assert pg.input_value("#page-id") == "broken"
            assert pg.errors == []
            ctx.close()
        finally:
            br.close()
