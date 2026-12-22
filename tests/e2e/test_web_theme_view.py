"""Issues #9 and #10 in a real browser at 1280x800 and 390x844: dark/light mode (follows the system, the toggle is
remembered, no flash of the wrong theme, WCAG AA contrast of the light palette, the terminal mirror stays dark) and the
read-only browser view of a dashboard (Open links, refresh, rotation, sized to the window)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-theme-view-password-77"
SIZES = ({"width": 1280, "height": 800}, {"width": 390, "height": 844})
IDS = ["desktop", "phone"]
SHOTS = os.environ.get("TTYWALL_E2E_SCREENS")


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2etv")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    pg = lambda w: {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": w, "at": [0, 0, 12, 12]}]}  # noqa: E731
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "clk", "type": "clock"}],
                                   "pages": {"first": pg("problems"), "second": pg("problems")},
                                   "dashboards": {"wall": {"pages": ["first", "second"], "every": 2}}}))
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


def login(br, base, size, scheme="dark"):
    ctx = br.new_context(viewport=size, color_scheme=scheme)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and pg.errors.append(m.text))
    pg.goto(base + "login")
    pg.fill("#username", "admin")
    pg.fill("#password", PW)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    return ctx, pg


def open_account(pg, size):
    """The account menu (#755): its own button on a wide screen, part of the Menu on a phone."""
    pg.click("#nav-toggle" if size["width"] <= 760 else "#usermenu > summary")


def shot(pg, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        pg.screenshot(path=os.path.join(SHOTS, name + ".png"))


def bg(pg, sel="body"):
    return pg.evaluate("s => getComputedStyle(document.querySelector(s)).backgroundColor", sel)


def lum(c):
    def f(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = c
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def rgb(s):
    return tuple(int(float(x)) for x in s[s.index("(") + 1:s.index(")")].split(",")[:3])


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_theme_follows_system_and_toggle_is_remembered(base, size):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            # the system says light, nothing chosen (auto): light
            ctx, pg = login(br, base, size, "light")
            assert rgb(bg(pg)) == (255, 255, 255)
            assert pg.locator("#theme-toggle").text_content() == "Theme: auto"
            assert pg.evaluate("document.documentElement.dataset.theme") is None
            shot(pg, f"theme-light-{size['width']}")
            # auto -> light -> dark -> auto, each one remembered
            open_account(pg, size)
            pg.click("#theme-toggle")   # the menu stays open while the choice cycles
            assert pg.inner_text("#theme-toggle") == "Theme: light"
            assert pg.evaluate("localStorage.getItem('ttywall-theme')") == "light"
            assert rgb(bg(pg)) == (255, 255, 255)
            pg.click("#theme-toggle")
            assert pg.inner_text("#theme-toggle") == "Theme: dark"
            assert pg.evaluate("document.documentElement.dataset.theme") == "dark"
            assert rgb(bg(pg)) == (13, 17, 23)
            assert pg.evaluate("localStorage.getItem('ttywall-theme')") == "dark"
            # remembered across pages and reloads, and set before the first paint (the script runs in <head>)
            pg.goto(base + "problems")
            assert rgb(bg(pg)) == (13, 17, 23)
            assert pg.evaluate("document.documentElement.dataset.theme") == "dark"
            shot(pg, f"theme-dark-{size['width']}")
            open_account(pg, size)
            pg.click("#theme-toggle")
            assert pg.inner_text("#theme-toggle") == "Theme: auto"
            assert pg.evaluate("localStorage.getItem('ttywall-theme')") is None
            assert rgb(bg(pg)) == (255, 255, 255)  # back to following the (light) system
            # the system changes while on auto: the page follows
            pg.emulate_media(color_scheme="dark")
            assert rgb(bg(pg)) == (13, 17, 23)
            pg.emulate_media(color_scheme="light")
            assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            assert not pg.errors, pg.errors
            ctx.close()
            # a dark system, nothing chosen: dark; the login page has the toggle too
            ctx = br.new_context(viewport=size, color_scheme="dark")
            pg = ctx.new_page()
            pg.goto(base + "login")
            assert rgb(bg(pg)) == (13, 17, 23)
            assert pg.is_visible("#theme-toggle")
            ctx.close()
        finally:
            br.close()


def test_light_palette_contrast(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, SIZES[0], "light")
            pg.goto(base + "displays#dashboards")
            vals = pg.evaluate("""() => { const s = getComputedStyle(document.documentElement), o = {};
              for (const k of ['bg','panel','fg','dim','green','red','amber','cyan','on-accent','warn-bg']) o[k] = s.getPropertyValue('--' + k).trim();
              return o; }""")
            def col(h):
                h = h.lstrip("#")
                return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
            c = {k: col(v) for k, v in vals.items()}
            for fg in ("fg", "dim", "green", "red", "amber", "cyan"):
                for back in ("bg", "panel"):
                    assert ratio(c[fg], c[back]) >= 4.5, (fg, back, ratio(c[fg], c[back]))
            assert ratio(c["amber"], c["warn-bg"]) >= 4.5
            assert ratio(c["on-accent"], c["green"]) >= 4.5
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_terminal_mirror_stays_dark_in_light_mode(base, size):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size, "light")
            pg.goto(base + "view?dashboard=wall")
            pg.wait_for_selector("#view-screen span")
            assert rgb(bg(pg, "#view-screen")) != (255, 255, 255)
            assert sum(rgb(bg(pg, "#view-screen"))) < 200
            assert rgb(bg(pg)) == (255, 255, 255)
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_open_dashboard_in_new_tab(base, size):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = login(br, base, size)
            pg.goto(base + "displays#dashboards")
            link = pg.locator("#dashboards a.button", has_text="Open").first
            assert link.get_attribute("target") == "_blank"
            assert pg.locator("#pages a.button", has_text="Open").count() == 2  # hidden in the other tab, still there
            with ctx.expect_page() as newp:
                link.click()
            v = newp.value
            v.errors = []
            v.on("pageerror", lambda e: v.errors.append(str(e)))
            v.wait_for_selector("#view-screen span")
            assert "page first (1/2)" in v.inner_text("#view-info")
            # sized to the window: no scrolling, the text fills the width
            fits = v.evaluate("""() => { const f = document.querySelector('#view-screen').getBoundingClientRect();
              return {w: f.width, h: f.height, iw: innerWidth, ih: innerHeight, sw: document.documentElement.scrollWidth,
                      sh: document.documentElement.scrollHeight}; }""")
            assert fits["sw"] <= fits["iw"] + 1 and fits["sh"] <= fits["ih"] + 1, fits
            assert fits["w"] <= fits["iw"] and fits["w"] > fits["iw"] * 0.7, fits
            shot(v, f"view-{size['width']}")
            # rotates by itself (every 2 s)
            v.wait_for_function("() => document.querySelector('#view-info').textContent.includes('page second (2/2)')", timeout=10000)
            # the page lines refresh: the header clock text exists
            assert v.inner_text("#view-screen").strip()
            # the header names the page, not the editor's PREVIEW
            assert "PREVIEW" not in v.inner_text("#view-screen")
            # a bigger text size gives fewer cells when fitting the window, still without scrolling
            cols = int(v.inner_text("#view-info").split("x")[0])
            v.select_option("#view-zoom", "1.5")
            v.wait_for_function(f"() => parseInt(document.querySelector('#view-info').textContent) < {cols}")
            assert v.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            # a chosen size scales to fit
            v.select_option("#view-size", "80x24")
            v.wait_for_function("() => document.querySelector('#view-info').textContent.startsWith('80x24')")
            assert v.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert v.is_disabled("#view-zoom")
            # a size in the address (Displays > Open) is picked
            v.goto(base + "view?dashboard=wall&size=100x30")
            v.wait_for_function("() => document.querySelector('#view-info').textContent.startsWith('100x30')")
            assert v.input_value("#view-size") == "100x30"
            # a single page opens too, and the rotate box is off the table for one page
            v.goto(base + "view?page=first")
            v.wait_for_selector("#view-screen span")
            assert "(1/1)" in v.inner_text("#view-info")
            assert not v.errors, v.errors
            ctx.close()
        finally:
            br.close()


def test_view_unknown_and_signed_out(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx = br.new_context()
            pg = ctx.new_page()
            r = pg.goto(base + "view?dashboard=wall")
            assert pg.url.endswith("/login") or r.status in (401, 403) or "login" in pg.url
            assert pg.request.get(base + "api/v1/view?dashboard=wall").status == 401
            ctx.close()
            ctx, pg = login(br, base, SIZES[0])
            assert pg.goto(base + "view?dashboard=nope").status == 404
            ctx.close()
        finally:
            br.close()
