"""Issue #138 in a real server and browser at 1280x800 and 390x844: the syslog live view and regex tester are for
administrators, never cached and audited without content; a marker line reaches no file, export, backup, metric, state
or log; a port used by another source is refused when saving."""

from __future__ import annotations

import io
import os
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

import pytest
import yaml

from tests.e2e.test_web_m10 import CHROMIUM, ROOT, free_port
from tests.e2e.test_web_theme_view import IDS, PW, SIZES, shot

pytestmark = pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

MARKER = "zz-marker-4711"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2esyslog")
    port, syslog_port = free_port(), free_port()
    data = tmp / "data"
    imp = tmp / "import.yaml"
    imp.write_text(yaml.safe_dump({
        "general": {"self_source": False},
        "plugins": [{"id": "logs", "type": "syslog", "allow": ["127.0.0.1"], "udp_port": syslog_port,
                     "tcp_port": syslog_port, "rules": [{"name": "boom", "pattern": "boom"}]}],
        "pages": {"home": {"title": "Home", "grid": {"cols": 12, "rows": 12},
                           "boxes": [{"widget": "logs.tail", "at": [0, 0, 12, 8]},
                                     {"widget": "problems", "at": [0, 8, 12, 4]}]}},
    }))
    cfg = tmp / "cfg.yaml"
    cfg.write_text("{}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_ADMIN_PASSWORD=PW, TTYWALL_HTTP_LISTEN=f"127.0.0.1:{port}", TTYWALL_HTTPS_LISTEN="",
               TTYWALL_NO_DROP="1", PYTHONPATH=str(ROOT / "src"))
    r = subprocess.run([sys.executable, "-m", "ttywall", "config", "--data-dir", str(data), "import", str(imp)],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "ttywall", "--config", str(cfg), "--data-dir", str(data)], cwd=ROOT,
                            env={**env, "TTYWALL_LOG_LEVEL": "DEBUG"}, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/"
    for _ in range(200):
        try:
            urllib.request.urlopen(url + "livez", timeout=1).read()
            break
        except OSError:
            time.sleep(0.05)
    else:
        proc.kill()
        pytest.fail("server did not start: " + (tmp / "server.log").read_text(errors="replace"))
    yield url, syslog_port, data, tmp / "server.log"
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


def send(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(f"<11>Oct 11 22:14:15 host1 app[1]: {MARKER} boom password=hunter2x".encode(), ("127.0.0.1", port))


def unpacked(data: bytes) -> bytes:
    """The bytes of an archive and of every member of it."""
    out = data
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            out += b"".join(z.read(n) for n in z.namelist())
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            out += b"".join(t.extractfile(m).read() for m in t.getmembers() if m.isfile())
    return out


@pytest.mark.parametrize("size", SIZES, ids=IDS)
def test_live_view_and_no_trace(server, size, request):
    url, syslog_port, data, server_log = server
    tag = request.node.callspec.id
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx = br.new_context(viewport=size)
            pg = ctx.new_page()
            errors: list[str] = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
            anonymous = ctx.request.get(url + "api/v1/syslog/logs/lines")
            assert anonymous.status == 401
            pg.goto(url + "login")
            pg.fill("#username", "admin")
            pg.fill("#password", PW)
            pg.click("button[type=submit]")
            pg.wait_for_url(url)
            pg.goto(url + "sources")
            send(syslog_port)
            pg.click("tr[data-id=logs] a.button")
            pg.wait_for_selector(f"#syslog-lines >> text={MARKER}")
            shown = pg.inner_text("#syslog-lines")
            assert "password=[redacted]" in shown and "hunter2x" not in shown
            assert "127.0.0.1" in pg.inner_text("#syslog-senders")
            pg.fill("#syslog-pattern", "boom")
            pg.click("#syslog-regex button")
            pg.wait_for_selector("#syslog-regex-lines:not([hidden])")
            assert "messages match" in pg.inner_text("#syslog-regex-result")
            pg.fill("#syslog-pattern", "(")
            pg.click("#syslog-regex button")
            pg.wait_for_selector("#syslog-regex-result >> text=pattern does not compile")
            assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
            shot(pg, f"syslog-log-{tag}")
            errors[:] = [e for e in errors if "422" not in e]      # the refused expression above
            assert errors == []

            got = ctx.request.get(url + "api/v1/syslog/logs/lines?after=1")
            assert got.ok and got.headers["cache-control"] == "no-store"
            assert ctx.request.get(url + "api/v1/syslog/nothing/lines").status == 404

            csrf = pg.get_attribute("meta[name=csrf-token]", "content")
            head = {"X-CSRF-Token": csrf}
            clash = ctx.request.post(url + "api/v1/plugins", headers=head, data={
                "id": "logs2", "type": "syslog", "config": {"udp_port": syslog_port, "tcp": False}})
            assert clash.status == 422 and "already used by the source 'logs'" in clash.json()["error"]["message"]
            off = ctx.request.post(url + "api/v1/plugins", headers=head, data={
                "id": f"off-{tag}", "type": "syslog", "enabled": False, "config": {"udp_port": syslog_port}})
            assert off.status == 201, off.text()
            assert ctx.request.patch(url + f"api/v1/plugins/off-{tag}", headers=head,
                                     data={"enabled": True}).status == 422
            assert ctx.request.delete(url + f"api/v1/plugins/off-{tag}", headers=head).ok

            # the source form: the rules as rows, TLS options
            pg.goto(url + "sources")
            pg.click("tr[data-id=logs] button[data-act=edit]")
            pg.wait_for_selector("#f-rules tr.row-entry")
            assert pg.locator("#f-tls").count() == 1
            pg.locator("#f-rules").scroll_into_view_if_needed()
            shot(pg, f"syslog-form-{tag}")

            for _ in range(50):     # the source publishes twice a second
                state = ctx.request.get(url + "api/v1/state").text()
                if "rule/boom/host1" in state:
                    break
                time.sleep(0.1)
            assert "rule/boom/host1" in state
            metrics = ctx.request.get(url + "metrics").text()
            assert 'ttywall_syslog_received_total{source="logs",transport="udp"}' in metrics
            assert "host1" not in metrics
            export = ctx.request.get(url + "api/v1/config/export").text()
            backup = ctx.request.post(url + "api/v1/system/backups/download", headers=head,
                                      data={"password": PW, "with_keys": False})
            assert backup.ok, backup.text()
            history = ctx.request.get(url + "history").text()
            assert "syslog_live_view" in history and "syslog_regex_test" in history
            public = [state.encode(), metrics.encode(), export.encode(), unpacked(backup.body()), history.encode()]
            public += [f.read_bytes() for f in data.rglob("*") if f.is_file()] + [server_log.read_bytes()]
            for blob in public:
                assert MARKER.encode() not in blob and b"hunter2x" not in blob

            viewer = "viewer-" + tag
            made = ctx.request.post(url + "api/v1/users", headers=head, data={
                "name": viewer, "password": "a viewer password 1234", "role": "viewer", "must_change": False,
                "confirm_password": PW})
            assert made.ok, made.text()
            other = br.new_context()
            assert other.request.post(url + "api/v1/auth/login",
                                      data={"username": viewer, "password": "a viewer password 1234"}).ok
            assert other.request.get(url + "api/v1/syslog/logs/lines").status == 403
        finally:
            br.close()
