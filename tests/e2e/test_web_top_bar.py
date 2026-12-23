"""The top bar of issue #755 in a real browser at 1280x800 and 390x844: nine entries in two groups, the problem count,
the warning chip, the account menu, the phone menu, the viewer role, the forced password change, keyboard use, and that
every page is still reachable. ``TTYWALL_E2E_SCREENS=<dir>`` keeps screenshots. Skipped without chromium."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port
from tests.e2e.test_web_theme_view import IDS, SIZES, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-top-bar-password-31"
USE = ["Overview", "Problems", "Messages", "Timers"]
SETUP = ["Displays", "Pages", "Sources", "Alerts", "Settings"]


def start(tmp, password):
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "demo", "type": "selftest", "items": [
        {"key": "node1", "title": "node1", "severity": "crit"}, {"key": "node2", "title": "node2", "severity": "warn"}]}]}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="", TTYWALL_NO_DROP="1",
               PYTHONPATH=str(ROOT / "src"))
    if password:
        env["TTYWALL_ADMIN_PASSWORD"] = password
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--config", str(cfg), "--data-dir", str(tmp / "data")], cwd=ROOT, env=env,
                            stdout=open(tmp / "server.log", "wb"), stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(url + "livez", timeout=1).read()
            return proc, url, env
        except OSError:
            time.sleep(0.05)
    proc.kill()
    pytest.fail("server did not start")


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2etop")
    proc, url, env = start(tmp, PW)
    subprocess.run([sys.executable, "-m", "ttywall", "users", "add", "vera", "--data-dir", str(tmp / "data"),
                    "--role", "viewer", "--from-env", "VERA"], check=True, cwd=ROOT, env={**env, "VERA": PW},
                   capture_output=True)
    yield url
    proc.terminate()
    proc.wait(10)


def sign_in(br, url, size, user="admin", password=PW):
    ctx = br.new_context(viewport=size, color_scheme="dark")
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(url + "login")
    pg.fill("#username", user)
    pg.fill("#password", password)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    return ctx, pg


def fits(pg, size):
    assert pg.evaluate("document.documentElement.scrollWidth") <= size["width"] + 1, pg.url


def entries(pg):
    return [a.get_attribute("data-entry") for a in pg.locator("nav.mainnav a").all()]


def marked(pg):
    return pg.locator("nav.mainnav a[aria-current=page]").get_attribute("data-entry")


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_administrator(base, size):
    phone = size["width"] < 760
    tag = "phone" if phone else "desktop"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = sign_in(br, base, size)
            pg.wait_for_selector("nav.mainnav .navcount:not([hidden])", state="attached")
            assert entries(pg) == USE + SETUP and marked(pg) == "Overview" and pg.inner_text("h1").endswith("Overview")
            assert pg.locator("nav.mainnav .navcount .n").text_content() == "2"
            assert "crit" in pg.locator("nav.mainnav .navcount").get_attribute("class")
            assert pg.locator("header").bounding_box()["height"] < 60
            fits(pg, size)
            shot(pg, f"top-{tag}")
            if phone:
                assert not pg.is_visible("nav.mainnav") and pg.is_visible(".navprob")
                pg.click("#nav-toggle")
                assert pg.get_attribute("#nav-toggle", "aria-expanded") == "true"
                for sel in ("nav.mainnav", "#theme-toggle", "#logout", "#help-toggle"):
                    assert pg.is_visible(sel), sel
                fits(pg, size)
                shot(pg, f"top-menu-{tag}")
                pg.keyboard.press("Escape")
                assert not pg.is_visible("nav.mainnav") and pg.evaluate("document.activeElement.id") == "nav-toggle"
                # keyboard order: open, then the entries in the order they are shown
                pg.keyboard.press("Enter")
                pg.keyboard.press("Tab")
                assert pg.evaluate("document.activeElement.dataset.entry") == "Overview"
                pg.keyboard.press("Escape")
            else:
                assert not pg.is_visible("#nav-toggle") and not pg.is_visible(".navprob")
                assert not pg.is_visible("#logout")
                pg.focus("nav.mainnav a[data-entry=Settings]")
                for _ in range(3):   # warning chip if any, help, then the account menu
                    pg.keyboard.press("Tab")
                    if pg.evaluate("document.activeElement.tagName") == "SUMMARY":
                        break
                assert pg.evaluate("document.activeElement.tagName") == "SUMMARY"
                pg.keyboard.press("Enter")
                assert pg.is_visible("#logout") and pg.is_visible("a[href=password]")
                fits(pg, size)
                shot(pg, f"top-account-{tag}")
                pg.keyboard.press("Escape")
                assert not pg.is_visible("#logout") and pg.evaluate("document.activeElement.tagName") == "SUMMARY"
                pg.click("#usermenu > summary")
                pg.click("h1")
                assert not pg.is_visible("#logout")

            def follow(label):
                if phone:
                    pg.click("#nav-toggle")
                pg.click(f"nav.mainnav a[data-entry={label}]")

            # Pages and Displays are one page: the hash moves the mark, the heading and the side menu (#756)
            follow("Pages")
            pg.wait_for_url("**/displays#pages")
            assert marked(pg) == "Pages" and pg.is_visible("#tab-pages")
            assert menu(pg) == ["Pages", "Dashboards", "Themes"] and pg.inner_text("main > h1") == "Pages"
            follow("Displays")
            pg.wait_for_timeout(200)
            assert marked(pg) == "Displays"
            assert menu(pg) == ["Displays", "Add display", "Walls", "Schedules"]
            if phone:
                assert not pg.is_visible("nav.mainnav")   # a change of the hash only still closes the menu
            # what left the bar is in the side menu of the entry it belongs to
            for entry, label, url in (("Displays", "Walls", "walls"), ("Displays", "Schedules", "schedules"),
                                      ("Pages", "Themes", "themes"), ("Settings", "History", "history"),
                                      ("Settings", "About and log", "about")):
                follow(entry)
                if phone and entry == "Settings":   # more than four items: a select
                    pg.select_option("select.sidenav-select", url)
                else:
                    pg.locator("nav.sidemenu:visible a", has_text=label).click()
                pg.wait_for_url(base + url)
                assert marked(pg) == entry, url
                if phone and entry == "Settings":
                    assert pg.input_value("select.sidenav-select") == url
                else:
                    assert pg.locator("nav.sidemenu a[aria-current=page]").evaluate("e => e.firstChild.textContent.trim()") == label
                fits(pg, size)
            # documentation and change password, from the account menu; both have the page help
            for href in ("help", "password", "about"):
                pg.click("#nav-toggle" if phone else "#usermenu > summary")
                pg.click(f"#usermenu a[href={href}]")
                pg.wait_for_url(base + href)
                assert pg.locator("#help-toggle").count() == 1
            assert not pg.errors, pg.errors
            ctx.close()
        finally:
            br.close()


def menu(pg):
    """The labels of the side menu that is shown, without their counts."""
    return pg.evaluate("[...document.querySelectorAll('nav.sidemenu:not([hidden]) a')].map(a => a.firstChild.textContent.trim())")


@pytest.mark.parametrize("width", [761, 900, 1024])
def test_between_phone_and_desktop(base, width):
    size = {"width": width, "height": 800}
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = sign_in(br, base, size)
            fits(pg, size)
            pg.click("#usermenu > summary")
            fits(pg, size)
            shot(pg, f"top-{width}")
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_viewer_and_light_theme(base, size):
    phone = size["width"] < 760
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = sign_in(br, base, size, "vera")
            assert entries(pg) == USE
            assert pg.locator(".syswarn, .navsep, nav.sidemenu, .sidenav-select").count() == 0
            assert pg.locator("footer a").count() == 0
            pg.click("#nav-toggle" if phone else "#usermenu > summary")
            assert pg.locator("#usermenu a[href=about]").count() == 0 and pg.is_visible("#usermenu a[href=help]")
            pg.click("#theme-toggle")   # auto -> light
            assert pg.evaluate("document.documentElement.dataset.theme") == "light"
            assert pg.is_visible("#theme-toggle")
            fits(pg, size)
            shot(pg, f"top-viewer-light-{size['width']}")
            pg.click("#logout")
            pg.wait_for_url(base + "login")
            assert pg.is_visible("#theme-toggle")
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_forced_password_change_has_no_menu(tmp_path, size):
    phone = size["width"] < 760
    proc, url, _env = start(tmp_path, None)
    try:
        with sync_playwright() as p:
            br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
            try:
                ctx, pg = sign_in(br, url, size, "admin", "admin")
                pg.wait_for_url(url + "password")
                assert entries(pg) == [] and pg.locator("nav").count() == 0
                assert pg.locator(".navcount, .syswarn, #help-toggle, footer a").count() == 0
                pg.click("#nav-toggle" if phone else "#usermenu > summary")
                assert pg.is_visible("#logout") and pg.is_visible("#theme-toggle")
                assert pg.locator("#usermenu a").count() == 0
                fits(pg, size)
                shot(pg, f"top-must-change-{size['width']}")
                ctx.close()
            finally:
                br.close()
    finally:
        proc.terminate()
        proc.wait(10)
