"""#274: switch the MCP endpoint on in Settings, read its address on About, and /mcp answers (desktop and phone)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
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


def status(base: str) -> int:
    try:
        req = urllib.request.Request(base + "mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        return urllib.request.urlopen(req, timeout=2).status
    except urllib.error.HTTPError as e:
        return e.code


def test_enable_mcp(tmp_path):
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
                    page.goto(base + "settings#general")
                    box = page.locator("#g-mcp")
                    box.wait_for()
                    if name == "desktop":
                        assert status(base) == 404 and not box.is_checked()
                        box.check()
                        page.click("#general-form button[type=submit]")
                        end = time.monotonic() + 8
                        while status(base) == 404 and time.monotonic() < end:
                            time.sleep(0.2)
                    assert status(base) == 401  # on, and asks for a token
                    page.reload()
                    assert page.locator("#g-mcp").is_checked()
                    page.locator("#g-mcp").scroll_into_view_if_needed()
                    if shots:
                        page.screenshot(path=f"{shots}/mcp-settings-{name}.png")
                    page.goto(base + "about")
                    cell = page.get_by_text(f"{base}mcp")
                    cell.wait_for()
                    cell.scroll_into_view_if_needed()
                    if shots:
                        page.screenshot(path=f"{shots}/mcp-about-{name}.png")
                    assert not errors, errors
            finally:
                br.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
