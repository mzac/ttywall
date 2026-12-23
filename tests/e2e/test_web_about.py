"""About (origins, data usage, redacted log) in a real browser at desktop and phone width. Skipped without chromium."""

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


def test_about_page(tmp_path):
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
                    page.goto(base + "about")
                    text = page.inner_text("body")
                    assert "Data directory" in text and "loaded" in page.inner_text("details.fold > summary")
                    assert not page.is_visible("details.fold table")
                    page.click("details.fold > summary")
                    text = page.inner_text("details.fold")
                    assert "Origin" in text and "built-in" in text
                    assert "INFO" in page.inner_text("#log-tail")
                    if shots:
                        os.makedirs(shots, exist_ok=True)
                        page.screenshot(path=f"{shots}/about-{name}.png", full_page=True)
                    assert not errors
            finally:
                br.close()
    finally:
        proc.terminate()
        proc.wait(10)
