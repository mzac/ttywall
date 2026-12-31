"""About: stage, discard and activate the next display TLS certificate with the buttons (#251), at desktop and phone width."""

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


def test_tls_change_buttons(tmp_path):
    port, tport = free_port(), free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN=f"127.0.0.1:{tport}",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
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
                    page.goto(base + "settings#display-connection")
                    panel = page.locator("#tls-panel")
                    panel.get_by_text("In use:").wait_for()
                    assert "days" in panel.inner_text()
                    panel.get_by_role("button", name="Stage a new self-signed certificate").click()
                    panel.get_by_text("Staged next certificate").wait_for()
                    if shots:
                        os.makedirs(shots, exist_ok=True)
                        page.screenshot(path=f"{shots}/tls-staged-{name}.png", full_page=True)
                    panel.get_by_role("button", name="Discard").click()
                    page.locator(".modal-actions").get_by_role("button", name="Discard").click()
                    panel.get_by_role("button", name="Stage my own certificate...").wait_for()
                    panel.get_by_role("button", name="Stage my own certificate...").click()
                    page.get_by_label("certificate PEM").fill("nope")
                    page.get_by_label("private key PEM").fill("nope")
                    page.locator(".modal-actions").get_by_role("button", name="Stage", exact=True).click()
                    page.locator(".modal [role=alert]").filter(has_text="certificate").wait_for()  # the error shows in the dialog
                    if shots:
                        page.screenshot(path=f"{shots}/tls-own-error-{name}.png", full_page=True)
                    page.locator(".modal-actions").get_by_role("button", name="Cancel").click()
                    page.get_by_role("button", name="Discard changes").click()   # typed text: Cancel asks first
                    assert "Staged next certificate" not in panel.inner_text()
                    panel.get_by_role("button", name="Stage a new self-signed certificate").click()
                    panel.get_by_role("button", name="Activate").click()
                    page.locator(".modal-actions").get_by_role("button", name="Activate").click()
                    panel.get_by_text("Switched.").wait_for()
                    panel.get_by_role("button", name="Stage a new self-signed certificate").wait_for()
                    if shots:
                        page.screenshot(path=f"{shots}/tls-done-{name}.png", full_page=True)
                    assert not errors
            finally:
                br.close()
    finally:
        proc.terminate()
        proc.wait(10)
