"""The weather page form in the page editor (#587), in a real browser: New weather page, the source with fallbacks and a
forecast source, cards no chosen source can feed greyed out with the reason, saving; a page written by hand keeps every
option. 1280x800 and 390x844. Synthetic data only.

Skipped when /usr/bin/chromium or Playwright is missing."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, UNLABELLED, free_port, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-weather-password-77"
SIZES = [{"width": 1280, "height": 800}, {"width": 390, "height": 844}]


def free_udp() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2eweather")
    port = free_port()
    cfg = tmp / "cfg.yaml"
    cfg.write_text(yaml.safe_dump({"plugins": [
        {"id": "clk", "type": "clock"},
        {"id": "roof", "type": "weatherflow", "port": free_udp()},   # a station on UDP: no forecast
        {"id": "online", "type": "weather"},                           # no place given: it declares, but fetches nothing
    ], "displays": {"wall": {}}}))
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


HAND = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "online.current", "at": [0, 0, 12, 6]}],
        "graphics": {"scene": "weather", "source": "roof", "fallback": "online", "tz": "Europe/Berlin",
                     "title": "Home", "alerts": True, "hours": 24, "latitude": 10.5, "longitude": 20}}

API = """([method, path, body]) => fetch('api/v1/' + path, {method, credentials: 'same-origin', body: JSON.stringify(body),
    headers: {Accept: 'application/json', 'Content-Type': 'application/json',
      'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}}).then(r => r.json())"""


def login(br, base, size):
    ctx = br.new_context(viewport=size)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and pg.errors.append(m.text))
    pg.goto(base + "login")
    pg.fill("#username", "admin"); pg.fill("#password", PW)
    pg.keyboard.press("Enter")
    pg.wait_for_url(lambda u: not u.endswith("/login"))
    return pg


def panel(pg, key):
    li = pg.locator(f"#pe-wxform .wx-panels li[data-panel='{key}']")
    return li.get_attribute("aria-disabled") == "true", li.inner_text()


def stored(pg, name):
    return pg.evaluate("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
        .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page)""", name)


@pytest.mark.parametrize("size", SIZES, ids=["1280", "390"])
def test_new_weather_page(base, size):
    name = f"sky-{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = login(br, base, size)
            pg.goto(base + "pages")
            pg.click("#page-new")
            pg.click("#page-newweather")
            pg.wait_for_selector(".modal.modal-editor #pe-wxform [aria-label='weather source']")
            pg.fill("#page-id", name)
            assert pg.input_value("#page-kind") == "weather"
            # only weather sources are offered
            offered = pg.eval_on_selector_all("[aria-label='weather source'] option", "l => l.map(e => e.value)")
            assert offered == ["online", "roof"]
            pg.select_option("[aria-label='weather source']", "roof")
            off, text = panel(pg, "forecast")
            assert off and "no chosen source has a forecast" in text
            assert pg.is_disabled("[aria-label='forecast note']")
            assert panel(pg, "lightning") == (False, "Lightning: filled by roof")
            # the station has no forecast to give
            assert pg.eval_on_selector("[aria-label='forecast source'] option[value=roof]", "e => e.disabled")
            pg.select_option("[aria-label='forecast source']", "online")
            assert panel(pg, "forecast") == (False, "Next 5 days: filled by online")
            # the other way round: the service has no lightning, the fallback station fills it
            pg.select_option("[aria-label='weather source']", "online")
            off, text = panel(pg, "lightning")
            assert off and "no chosen source provides lightning count" in text
            pg.select_option("[aria-label='fallback source 1']", "roof")
            assert panel(pg, "lightning") == (False, "Lightning: filled by roof")
            # wind limits belong to the pro style; its observation table is never taken from a fallback
            assert pg.is_disabled("[aria-label='wind warning km/h']")
            pg.select_option("[aria-label='weather style']", "pro")
            assert not pg.is_disabled("[aria-label='wind warning km/h']")
            off, text = panel(pg, "obs")
            assert off and "never taken from a fallback" in text
            pg.fill("[aria-label='wind warning km/h']", "40")
            pg.select_option("[aria-label='hour format']", "12h")
            pg.fill("[aria-label='place name']", "Home")
            pg.wait_for_function("() => document.querySelector('#preview').textContent.includes('Home')")  # the text version
            # display units: a preset and single quantities of their own
            pg.select_option("[aria-label='units']", "imperial")
            pg.select_option("[aria-label='wind unit']", "kn")
            pg.wait_for_timeout(600)
            assert pg.evaluate(UNLABELLED) == []
            assert pg.evaluate("(() => { const b = document.querySelector('.modal-editor .modal-body'); return b.scrollWidth <= b.clientWidth + 1; })()")
            shot(pg, f"weather-page-editor-{size['width']}")
            pg.locator("#pe-wxform .wx-panels").scroll_into_view_if_needed()
            if os.environ.get("TTYWALL_E2E_SCREENS"):
                pg.screenshot(path=os.path.join(os.environ["TTYWALL_E2E_SCREENS"], f"weather-page-cards-{size['width']}.png"))
            pg.select_option("#prev-mode", "graphics")
            pg.wait_for_selector("#preview-img")
            pg.locator("#preview-img").scroll_into_view_if_needed()
            if os.environ.get("TTYWALL_E2E_SCREENS"):
                pg.screenshot(path=os.path.join(os.environ["TTYWALL_E2E_SCREENS"], f"weather-page-picture-{size['width']}.png"))
            pg.click("#page-apply")
            pg.wait_for_selector("#page-id:disabled")
            doc = stored(pg, name)
            assert doc["graphics"] == {"scene": "weather", "style": "pro", "source": "online", "fallback": ["roof"],
                                       "forecast": "online", "title": "Home", "hour_format": "12h", "wind_warn": 40, "units": "imperial",
                                       "wind_unit": "kn"}, doc
            assert doc["boxes"] == []
            assert pg.errors == [], pg.errors
        finally:
            br.close()


@pytest.mark.parametrize("size", SIZES, ids=["1280", "390"])
def test_hand_made_page_keeps_its_options(base, size):
    name = f"hand-{size['width']}"
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            pg = login(br, base, size)
            pg.goto(base + "pages")
            made = pg.evaluate(API, ["PUT", "pages/" + name, HAND])
            assert "error" not in made, made
            before = stored(pg, name)
            pg.reload()
            pg.click(f"#pages tr[data-id='{name}'] button:has-text('Edit')")
            pg.wait_for_selector("#pe-wxform [aria-label='weather source']")
            assert pg.input_value("#page-kind") == "weather"
            assert pg.input_value("[aria-label='fallback source 1']") == "online"
            assert pg.input_value("[aria-label='latitude']") == "10.5"
            assert pg.locator("#pe-selgroup").is_visible()           # the boxes stay editable: the text version
            pg.click("#page-apply")
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.startsWith('saved')")
            assert stored(pg, name) == before
            pg.fill("[aria-label='place name']", "Garden")
            pg.select_option("[aria-label='graph span']", "48")
            pg.click("#page-apply")
            pg.wait_for_function("""n => fetch('api/v1/pages', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
                .then(r => r.json()).then(d => d.pages.filter(p => p.id === n)[0].page.graphics.title === 'Garden')""", arg=name)
            assert stored(pg, name)["graphics"] == {**before["graphics"], "title": "Garden", "hours": 48}
            assert stored(pg, name)["boxes"] == before["boxes"]
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.startsWith('saved')")
            pg.fill("[aria-label='place name']", "Not saved")          # closing asks before it drops the change
            pg.click("#page-cancel")
            pg.wait_for_selector(".modal[role=alertdialog]")
            assert pg.errors == [], pg.errors
        finally:
            br.close()
