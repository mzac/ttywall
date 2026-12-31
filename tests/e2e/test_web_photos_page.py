"""The photo page (#905) in the page editor in a real browser: New photo page, the source with photos, the options, the
placeholder picture, saving and reopening. 1280x800 and 390x844. Synthetic data only.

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

PW = "e2e-photos-password-77"
PLUGIN = '''
from ttywall.plugin_api import Photo, Plugin, Snapshot


class Album(Plugin):
    api = 1
    name = "e2ephotos"
    page_scenes = ("photos",)

    async def poll(self, ctx):
        return Snapshot(items=(), facts={"photos": 2})

    def photos(self, ctx):
        return (Photo("a1"), Photo("a2"))

    async def picture(self, ctx, photo_id):
        raise OSError("no picture in this test")
'''


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2ephotos")
    port = free_port()
    (tmp / "plugins").mkdir()
    (tmp / "plugins" / "e2ephotos.py").write_text(PLUGIN)
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [{"id": "album", "type": "e2ephotos"}, {"id": "home", "type": "weather"}],
                                   "displays": {"wall": {}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", TTYWALL_PLUGIN_DIRS=str(tmp / "plugins"), PYTHONPATH=str(ROOT / "src"))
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


@pytest.mark.parametrize("size,name", [({"width": 1280, "height": 800}, "photos-wide"), ({"width": 390, "height": 844}, "photos-phone")])
def test_photo_page(base, size, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = br.new_context(viewport=size).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", PW)
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "pages")
            pg.click("#page-new")
            pg.click("#page-newphotos")
            source = "#pe-boardform [aria-label='page source']"
            pg.wait_for_function("s => document.querySelector(s) && document.querySelector(s).value === 'album'", arg=source)
            assert pg.input_value("#page-kind") == "photos" and pg.is_hidden("#pe-selgroup")
            pg.fill("#page-id", name)
            pg.wait_for_selector("#pe-boardform [aria-label='weather source'] option[value='home']", state="attached")
            assert pg.input_value("#pe-boardform [aria-label='Layout']") == "auto"
            pg.select_option("#pe-boardform [aria-label='Layout']", "frame")
            pg.select_option("#pe-boardform [aria-label='weather source']", "home")
            pg.select_option("#pe-boardform [aria-label='Clock (layout frame)']", "12h")
            pg.select_option("#pe-boardform [aria-label='Around a whole photo']", "mat-dark")
            pg.fill("#pe-boardform [aria-label='Dim the picture from (optional)']", "22:00")
            pg.fill("#pe-boardform [aria-label='until']", "07:00")
            pg.select_option("#pe-boardform [aria-label='Order']", "newest")
            pg.select_option("#pe-boardform [aria-label='Caption']", "date")
            pg.fill("#pe-boardform [aria-label='duration']", "45")
            pg.press("#pe-boardform [aria-label='duration']", "Tab")
            assert not pg.evaluate(UNLABELLED)
            # the text preview: the count of the source, one line
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('[photos] 2')")
            # the picture a graphics display shows: the placeholder, never a photo of the source
            pg.select_option("#prev-mode", "graphics")
            pg.wait_for_selector("#preview-img[src^='data:image/png']")
            pg.wait_for_timeout(1500)                                        # the debounced refresh
            pg.locator("#preview-img").scroll_into_view_if_needed()
            shot(pg, name)
            pg.locator("#pe-boardform").scroll_into_view_if_needed()
            shot(pg, name + "-form")
            for layout in ("collage", "polaroids", "filmstrip"):
                pg.select_option("#pe-boardform [aria-label='Layout']", layout)
                before = pg.get_attribute("#preview-img", "src")
                pg.wait_for_function("s => document.querySelector('#preview-img').getAttribute('src') !== s", arg=before)
                pg.locator("#preview-img").scroll_into_view_if_needed()
                shot(pg, f"{name}-{layout}")
            pg.select_option("#pe-boardform [aria-label='Layout']", "frame")
            pg.click("#page-form button[type=submit]")
            pg.wait_for_selector(".modal.modal-editor", state="hidden")
            doc = pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)
            assert doc["graphics"] == {"scene": "photos", "source": "album", "layout": "frame", "order": "newest",
                                       "caption": "date", "duration": 45, "weather": "home", "hour_format": "12h",
                                       "background": "mat-dark", "night_from": "22:00", "night_to": "07:00"}, doc
            pg.goto(base + f"pages?page={name}#pages")
            pg.wait_for_selector("#pe-boardform [aria-label='Layout']")
            assert pg.input_value("[aria-label='Order']") == "newest" and pg.input_value(source) == "album"
            pg.wait_for_function("() => document.querySelector(\"[aria-label='weather source']\").value === 'home'")
            assert pg.input_value("#pe-boardform [aria-label='until']") == "07:00"
            assert not errors, errors
        finally:
            br.close()
