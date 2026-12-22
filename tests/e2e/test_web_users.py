"""Users page in a real browser: add, edit role, reset password, create a token (shown once) and revoke it,
add a viewer key, at desktop and phone width. Skipped without /usr/bin/chromium."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from tests.e2e.helpers import section

CHROMIUM = "/usr/bin/chromium"
pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

PW = "e2e-admin-password-42"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICOW2zMa0yadUop1p9Zo1KpG8KaQfBxTpk5eCy8pu7iC ops@example.com"
ROOT = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_users_page(tmp_path):
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               PYTHONPATH=str(ROOT / "src"))
    log = open(tmp_path / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main())",
                             "--data-dir", str(tmp_path / "data")], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}/"
    try:
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "livez", timeout=1).read()
                break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("server did not start")
        shots = os.environ.get("TTYWALL_E2E_SCREENS")
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
            try:
                for n, size in enumerate(({"width": 1280, "height": 900}, {"width": 390, "height": 844})):
                    page = br.new_context(viewport=size).new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(base + "login")
                    page.fill("#username", "admin")
                    page.fill("input[type=password]", PW)
                    page.keyboard.press("Enter")
                    page.wait_for_url(lambda u: not u.endswith("/login"))
                    page.goto(base + "users")
                    page.wait_for_selector("#users-table tbody tr td:has-text('admin (you)')")
                    name = f"ops{n}"
                    page.click("#user-add")
                    page.fill("#nu-name", name)
                    page.fill("#nu-password", "ops-long-password-1")
                    page.click("#user-form button[type=submit]")
                    row = f"#users-table tbody tr:has-text('{name}')"
                    page.wait_for_selector(row)
                    page.click(row + " button:has-text('Edit')")
                    page.select_option(".modal select", "admin")
                    page.click(".modal button:has-text('Save')")
                    page.wait_for_selector(row + " td:nth-child(2):has-text('admin')")
                    page.click(row + " button:has-text('Reset password')")
                    page.fill(".modal input[type=password]", "another-long-password-2")
                    page.click(".modal button:has-text('Reset')")
                    page.wait_for_selector(row + " td:has-text('must change password')")
                    # no Delete button for yourself
                    assert page.locator("#users-table tbody tr:has-text('(you)') button:has-text('Delete')").count() == 0
                    # token: shown once, listed without the secret, revoked
                    section(page, "tokens")
                    page.click("#token-add")
                    page.fill(".modal input[type=text]", f"job{n}")
                    page.select_option(".modal select", "control")
                    page.click(".modal button:has-text('Create')")
                    page.wait_for_selector("#token-value")
                    tok = page.inner_text("#token-value")
                    assert tok.startswith("ttwa_")
                    page.click(".modal button:has-text('Done')")
                    trow = f"#tokens-table tbody tr:has-text('job{n}')"
                    page.wait_for_selector(trow)
                    assert tok not in page.inner_text("#tokens-table")
                    if shots:
                        Path(shots).mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=f"{shots}/users-{size['width']}.png", full_page=True)
                    page.click(trow + " button:has-text('Revoke')")
                    page.click(".modal button:has-text('Revoke')")
                    page.wait_for_selector(trow, state="detached")
                    # viewer key
                    section(page, "viewer-keys")
                    page.click("#vk-add")
                    page.fill(".modal input[type=text]", f"laptop{n}")
                    page.fill(".modal textarea", KEY)
                    page.select_option(".modal select", "navigate")
                    page.click(".modal button:has-text('Add')")
                    page.wait_for_selector(f"#vk-table tbody tr:has-text('laptop{n}') td:has-text('SHA256:')")
                    vsel = f"#vk-table tbody tr:has-text('laptop{n}') select"
                    assert page.input_value(vsel) == "navigate"
                    # the keyboard mode (#192) changes in place and stays after a reload
                    page.select_option(vsel, "operate")
                    page.wait_for_function(
                        "() => fetch('/api/v1/viewer-keys').then(r => r.json())"
                        ".then(j => j.viewer_keys.some(k => k.keyboard === 'operate'))")
                    page.reload()
                    section(page, "viewer-keys")
                    page.wait_for_selector(vsel)
                    assert page.input_value(vsel) == "operate"
                    if shots:
                        page.screenshot(path=f"{shots}/viewer-keys-{size['width']}.png", full_page=True)
                    page.click(f"#vk-table tbody tr:has-text('laptop{n}') button:has-text('Remove')")
                    page.wait_for_selector(f"#vk-table tbody tr:has-text('laptop{n}')", state="detached")
                    section(page, "users")
                    # delete the new user
                    page.click(row + " button:has-text('Delete')")
                    page.click(".modal button:has-text('Delete')")
                    page.wait_for_selector(row, state="detached")
                    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
                    assert not errors, errors
            finally:
                br.close()
    finally:
        proc.terminate()
        proc.wait(10)
        log.close()
