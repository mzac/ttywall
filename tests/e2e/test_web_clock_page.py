"""The studio clock form in the page editor (#164), in a real browser: New clock page, style and preset, a colour picker
per part, the picture of the clock, saving, reopening (the form shows what was saved), a page's zones and lamps kept.
1280x800 and 390x844. Synthetic data only.

Skipped when /usr/bin/chromium or Playwright is missing."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-clock-password-77"
DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2eclock")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "clk", "type": "clock"}], "displays": {"wall": {}}}))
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


def run(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx = br.new_context(viewport=size)
            pg = ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "pages")
            pg.click("#page-new")
            pg.click("#page-newclock")
            pg.wait_for_selector(".modal.modal-editor #pe-clockform [aria-label='clock style']")
            pg.fill("#page-id", name)
            assert pg.input_value("#page-kind") == "clock" and pg.is_hidden("#pe-selgroup")
            # the picture of the clock comes from the server
            pg.wait_for_function("() => (document.querySelector('#pe-clockform img.clk-pic').src || '').startsWith('data:image/png')")
            # preset blue: the pickers follow it; the seconds ring gets its own colour
            pg.select_option("[aria-label='colour preset']", "blue")
            assert pg.input_value("[aria-label='digits colour']") == "#3278ff"
            assert not pg.is_checked("[aria-label='own colour for seconds ring']")
            # a preset sets every part, even one whose picker was touched before
            pg.fill("[aria-label='digits colour']", "#123456")
            assert pg.is_checked("[aria-label='own colour for digits']")
            pg.select_option("[aria-label='colour preset']", "green")
            assert not pg.is_checked("[aria-label='own colour for digits']")
            assert pg.input_value("[aria-label='digits colour']") != "#123456"
            pg.select_option("[aria-label='colour preset']", "blue")
            assert pg.input_value("[aria-label='digits colour']") == "#3278ff"
            pg.fill("[aria-label='seconds ring colour']", "#ff2010")          # picking a colour ticks "own"
            assert pg.is_checked("[aria-label='own colour for seconds ring']")
            assert pg.input_value("[aria-label='unlit ticks colour']") == "#290503"   # the dim tick follows the ring
            pg.select_option("[aria-label='clock face']", "square")
            pg.check("[aria-label='ghost segments']")
            pg.uncheck("[aria-label='show the seconds digits']")
            assert pg.is_disabled("[aria-label='own colour for seconds digits']")
            old = pg.get_attribute("#pe-clockform img.clk-pic", "src")
            pg.wait_for_function("o => document.querySelector('#pe-clockform img.clk-pic').src !== o", arg=old)
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('█')")  # the text version
            pg.wait_for_timeout(600)
            assert pg.evaluate(UNLABELLED) == []
            shot(pg, f"clock-page-editor-{size['width']}")
            pg.locator("#pe-clockform img.clk-pic").scroll_into_view_if_needed()
            shot(pg, f"clock-page-picture-{size['width']}")
            pg.click("#page-apply")
            pg.wait_for_selector("#page-id:disabled")
            pg.click("#page-cancel")
            pg.reload()
            pg.goto(base + "pages")
            pg.click(f"#pages tr[data-id='{name}'] button:has-text('Edit')")
            pg.wait_for_selector("#pe-clockform [aria-label='clock style']")
            assert pg.input_value("[aria-label='colour preset']") == "blue" and pg.input_value("[aria-label='clock face']") == "square"
            assert pg.is_checked("[aria-label='own colour for seconds ring']") and pg.input_value("[aria-label='seconds ring colour']") == "#ff2010"
            assert not pg.is_checked("[aria-label='own colour for digits']") and pg.is_checked("[aria-label='ghost segments']")
            assert not pg.is_checked("[aria-label='show the seconds digits']")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "clock", "colour": "blue", "face": "square", "ghost": True, "seconds_ring": "#ff2010",
                                       "seconds_digits": "off"}, doc
            assert doc["boxes"] == []
            assert errors == [], errors
            ctx.close()
        finally:
            br.close()


def test_clock_page_desktop(base):
    run(base, DESKTOP, "clockdesk")


def test_clock_page_phone(base):
    run(base, PHONE, "clockphone")
