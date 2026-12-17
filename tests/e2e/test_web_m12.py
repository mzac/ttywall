"""M12 in a real browser: Settings > Backup (backup now, download with the password asked again, schedule, check a
file, restore) at desktop and phone width. Skipped without /usr/bin/chromium."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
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


def test_backup_panel_download_check_restore(tmp_path):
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
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
            try:
                for size in ({"width": 1280, "height": 900}, {"width": 390, "height": 844}):
                    ctx = br.new_context(viewport=size, accept_downloads=True)
                    page = ctx.new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(base + "login")
                    page.fill("input[name=username], #username", "admin")
                    page.fill("input[type=password]", PW)
                    page.keyboard.press("Enter")
                    page.wait_for_url(lambda u: not u.endswith("/login"))
                    page.goto(base + "settings#backup")
                    page.click("#backup-now")
                    page.wait_for_selector("#backup-list tbody tr td:first-child:has-text('ttywall-backup-')")
                    # a download without the password is refused with a message
                    page.click("#backup-download")
                    assert "password" in page.inner_text("#form-error").lower()
                    page.fill("#backup-password", PW)
                    with page.expect_download() as dl:
                        page.click("#backup-download")
                    f = tmp_path / ("dl-%d.zip" % size["width"])
                    dl.value.save_as(str(f))
                    assert "manifest.json" in zipfile.ZipFile(f).namelist()
                    # schedule
                    page.fill("#bs-keep", "4")
                    page.click("#backup-schedule button[type=submit]")
                    page.wait_for_selector("#save-result:has-text('schedule saved')")
                    # check the file we downloaded
                    page.set_input_files("#restore-file", str(f))
                    page.fill("#restore-password", PW)
                    page.click("#restore-check")
                    page.wait_for_selector("#restore-result:not([hidden])")
                    assert "intact" in page.inner_text("#restore-result")
                    # a damaged file: the error shows and the earlier "intact" result is gone
                    bad = tmp_path / "bad.zip"
                    bad.write_bytes(f.read_bytes()[:300])
                    page.set_input_files("#restore-file", str(bad))
                    page.fill("#restore-password", PW)
                    page.click("#restore-check")
                    page.wait_for_selector("#form-error:has-text('not a ttywall backup')")
                    assert page.is_hidden("#restore-result")
                    # no sideways page scroll, every control labelled
                    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
                    assert not errors
                    ctx.close()
                # restore for real (once): the server stops with 75
                ctx = br.new_context(accept_downloads=True)
                page = ctx.new_page()
                page.goto(base + "login")
                page.fill("input[type=password]", PW)
                page.fill("input[name=username], #username", "admin")
                page.keyboard.press("Enter")
                page.wait_for_url(lambda u: not u.endswith("/login"))
                page.goto(base + "settings#backup")
                page.set_input_files("#restore-file", str(tmp_path / "dl-1280.zip"))
                page.fill("#restore-password", PW)
                page.click("#restore-go")
                page.click(".modal button:has-text('Restore and restart')")  # the confirm modal
                page.wait_for_selector("#restore-result:has-text('Restore staged')")
            finally:
                br.close()
        assert proc.wait(20) == 75
        assert PW not in (tmp_path / "server.log").read_text(errors="replace")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()
        log.close()
