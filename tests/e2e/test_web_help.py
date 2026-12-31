"""Bundled documentation /help and the first-run checklist (#560) in a real browser at desktop and phone width. Skipped without chromium."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

CHROMIUM = "/usr/bin/chromium"
pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-admin-password-42"
ROOT = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_help_and_checklist(tmp_path):
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               PYTHONPATH=str(ROOT / "src"))
    log = open(tmp_path / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--data-dir", str(tmp_path / "data")], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}/"
    shots = os.environ.get("TTYWALL_E2E_SCREENS")
    try:
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "livez", timeout=1).read()
                break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("server did not start")
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
            try:
                for name, size in (("desktop", {"width": 1280, "height": 800}), ("phone", {"width": 390, "height": 844})):
                    page = br.new_context(viewport=size).new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(base + "login")
                    page.fill("input[name=username], #username", "admin")
                    page.fill("input[type=password]", PW)
                    page.keyboard.press("Enter")
                    page.wait_for_url(lambda u: not u.endswith("/login"))
                    page.goto(base)
                    page.wait_for_selector("#checklist:not([hidden])")
                    assert "Add a source" in page.inner_text("#checklist")
                    if shots:
                        os.makedirs(shots, exist_ok=True)
                        page.screenshot(path=f"{shots}/help-status-{name}.png", full_page=True)
                    page.click("#checklist-dismiss")
                    page.reload()
                    assert page.is_hidden("#checklist")
                    page.goto(base + "help?q=snapshot")
                    assert "result" in page.inner_text("main")
                    if shots:
                        page.screenshot(path=f"{shots}/help-search-{name}.png", full_page=True)
                    page.goto(base + "help?doc=plugins/camera")
                    assert page.locator("article h2").count() > 0
                    assert page.evaluate("document.documentElement.scrollWidth") <= size["width"] + 1
                    if shots:
                        page.screenshot(path=f"{shots}/help-doc-{name}.png", full_page=True)
                    assert not errors
            finally:
                br.close()
    finally:
        proc.terminate()
        proc.wait(10)


def test_widget_help_and_form_tips(tmp_path):
    """Widget help panel in the page editor, and the info tips of the hand-written forms (#560)."""
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               PYTHONPATH=str(ROOT / "src"))
    log = open(tmp_path / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--data-dir", str(tmp_path / "data")], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}/"
    shots = os.environ.get("TTYWALL_E2E_SCREENS")
    try:
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "livez", timeout=1).read()
                break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("server did not start")
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
            try:
                for name, size in (("desktop", {"width": 1280, "height": 800}), ("phone", {"width": 390, "height": 844})):
                    page = br.new_context(viewport=size).new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(base + "login")
                    page.fill("input[name=username], #username", "admin")
                    page.fill("input[type=password]", PW)
                    page.keyboard.press("Enter")
                    page.wait_for_url(lambda u: not u.endswith("/login"))
                    page.goto(base + "settings")
                    page.wait_for_selector("label .info-wrap")
                    assert page.locator("label[data-tip]").count() == 0  # all turned into tips
                    # the (i) button inside a label must not take the label from the control (a button is labelable)
                    assert page.evaluate("document.getElementById('g-instance').labels.length") == 1
                    assert page.evaluate("[].every.call(document.querySelectorAll('label .info-wrap'), function (w) {"
                                         " var l = w.closest('label'); return l.control && l.control.tagName !== 'BUTTON'; })")
                    if shots:
                        os.makedirs(shots, exist_ok=True)
                        page.screenshot(path=f"{shots}/tips-settings-{name}.png", full_page=True)
                    page.goto(base + "alerts")
                    page.wait_for_selector("label .info-wrap")
                    page.goto(base + "pages")
                    page.click("#page-new")
                    page.click("#page-newboxes")
                    page.wait_for_selector("#box-add")
                    page.click("#box-add")
                    page.wait_for_selector("#pe-pick option[value='0']", state="attached")
                    page.select_option("#pe-pick", "0")
                    page.wait_for_selector("#pe-whelp:not([hidden])")
                    page.click("#pe-whelp summary")
                    about = page.inner_text("#pe-whelp-about").strip()
                    assert about
                    page.select_option("#pe-widget", "qr")  # another widget: the panel follows it
                    page.wait_for_function("document.getElementById('pe-whelp-about').textContent.indexOf('QR') >= 0")
                    assert page.inner_text("#pe-whelp-about").strip() != about
                    page.click("#pe-whelp-prev")
                    page.wait_for_selector("#pe-whelp-pre span")
                    assert page.evaluate("document.documentElement.scrollWidth") <= size["width"] + 1
                    if shots:
                        page.screenshot(path=f"{shots}/widget-help-{name}.png", full_page=True)
                    assert not errors, errors
            finally:
                br.close()
    finally:
        proc.terminate()
        proc.wait(10)
