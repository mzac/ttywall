"""#279: the root helper (under ``--root``, with a fake GitHub) and the whole way from the button to the helper."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.client.harness import close_pty, pty_pair, start_server, stop_server, until

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "client" / "ttywall-update"


def _load_helper():
    loader = importlib.machinery.SourceFileLoader("ttywall_update", str(HELPER))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("ttywall_update", loader))
    loader.exec_module(mod)
    return mod


up = _load_helper()


def client_bytes(version: str = "1.2.0", extra: str = "") -> bytes:
    return f'#!/usr/bin/env python3\nVERSION = "{version}"\n{extra}print(VERSION)\n'.encode()


OLD = client_bytes("1.1.0")
NEW = client_bytes("1.2.0")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class GitHub:
    """``<base>/v<version>/SHA256SUMS``."""

    def __init__(self) -> None:
        self.releases: dict[str, bytes] = {}
        releases = self.releases

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                parts = self.path.strip("/").split("/")
                body = releases.get(parts[0]) if parts[1:] == ["SHA256SUMS"] else None
                if body is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def release(self, version: str, data: bytes) -> None:
        self.releases[f"v{version}"] = (f"{'0' * 64}  ttywall-client-install.sh\n{sha(data)}  ttywall-tty\n").encode()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def github():
    g = GitHub()
    yield g
    g.close()


class Device:
    def __init__(self, root: Path, conf: str = "update = yes\n") -> None:
        self.root = root
        self.state = root / "var/lib/ttywall"
        self.upd = self.state / "update"
        self.own = root / "var/lib/ttywall-update"
        self.target = root / "usr/local/bin/ttywall-tty"
        self.conf = root / "etc/ttywall/client.conf"
        for d in (self.upd, self.own, self.target.parent, self.conf.parent):
            d.mkdir(parents=True, exist_ok=True)
        os.chmod(self.own, 0o755)
        self.target.write_bytes(OLD)
        self.set_conf(conf)

    def set_conf(self, text: str, mode: int = 0o644) -> None:
        self.conf.write_text("server = https://192.0.2.10:8443\n" + text)
        os.chmod(self.conf, mode)

    def ask(self, data: bytes = NEW, version: str = "1.2.0", digest: str | None = None) -> None:
        (self.upd / "client.new").write_bytes(data)
        (self.upd / "request").write_text(json.dumps({"id": "ab12", "version": version, "sha256": digest or sha(data)}))

    def status(self) -> dict:
        return json.loads((self.own / "status.json").read_text())

    def restarts(self) -> int:
        p = self.root / "restarts.log"
        return len(p.read_text().splitlines()) if p.exists() else 0

    def helper(self, github_url: str, *, connects: bool | str = True, seconds: float = 3.0):
        """A helper whose restart is followed (``connects``) by the new client reaching the server."""
        dev = self

        class H(up.Helper):
            def restart(self):
                super().restart()
                if connects:
                    value = sha(dev.target.read_bytes()) if connects is True else connects
                    (dev.upd / "connected").write_text(value + "\n")

        return H(str(self.root), github_url, seconds)


@pytest.fixture
def dev(tmp_path):
    return Device(tmp_path / "root")


def test_release_file_is_installed(dev, github):
    github.release("1.2.0", NEW)
    dev.ask()
    assert dev.helper(github.url).run() == 0
    assert dev.target.read_bytes() == NEW and oct(dev.target.stat().st_mode & 0o777) == "0o755"
    s = dev.status()
    assert (s["state"], s["method"], s["id"], s["version"]) == ("updated", "release", "ab12", "1.2.0")
    assert dev.restarts() == 1 and (dev.own / "previous").read_bytes() == OLD
    assert not (dev.own / "pending.json").exists() and not (dev.upd / "request").exists()
    assert not (dev.upd / "client.new").exists()


@pytest.mark.parametrize("released, reason", [(NEW + b"#\n", "hash_mismatch"), (None, "no_release")])
def test_unverified_file_is_refused(dev, github, released, reason):
    if released:
        github.release("1.2.0", released)
    dev.ask()
    dev.helper(github.url).run()
    assert (dev.status()["state"], dev.status()["reason"]) == ("refused", reason)
    assert dev.target.read_bytes() == OLD and dev.restarts() == 0


def test_github_unreachable_and_trust_server(dev, github):
    dev.ask()
    dev.helper("http://127.0.0.1:1").run()
    assert dev.status()["reason"] == "github_unreachable" and dev.target.read_bytes() == OLD
    dev.set_conf("update = yes\nupdate_trust_server = yes\n")
    dev.ask()
    dev.helper("http://127.0.0.1:1").run()
    assert (dev.status()["state"], dev.status()["method"]) == ("updated", "server") and dev.target.read_bytes() == NEW


def test_trust_server_alone_allows_nothing(dev, github):
    github.release("1.2.0", NEW)
    for conf, mode in (("update = no\nupdate_trust_server = yes\n", 0o644), ("", 0o644), ("update = yes\n", 0o666)):
        dev.set_conf(conf, mode)  # the last one: a client.conf others can write counts for nothing
        dev.ask()
        dev.helper(github.url).run()
        assert dev.status()["reason"] == "not_allowed" and dev.target.read_bytes() == OLD
        assert not (dev.upd / "request").exists()


@pytest.mark.parametrize("data, version, reason", [
    (client_bytes("1.0.0"), "1.0.0", "downgrade"),
    (client_bytes("1.0.0"), "1.2.0", "bad_file"),
    (b'#!/bin/sh\nVERSION = "1.2.0"\n', "1.2.0", "bad_file"),
    (b'#!/usr/bin/env python3\nVERSION = "1.2.0"\ndef (:\n', "1.2.0", "bad_file"),
])
def test_wrong_files_are_refused_even_when_released_and_trusted(dev, github, data, version, reason):
    dev.set_conf("update = yes\nupdate_trust_server = yes\n")
    github.release(version, data)
    dev.ask(data, version)
    dev.helper(github.url).run()
    assert dev.status()["reason"] == reason and dev.target.read_bytes() == OLD


@pytest.mark.parametrize("request_text", ["", "[]", "{", '{"id": "ab", "version": "1.2.0/../../x", "sha256": "' + "a" * 64 + '"}',
                                          '{"id": "ab", "version": 1, "sha256": "x"}', "[" * 3000, "x" * 100000])
def test_bad_requests(dev, github, request_text):
    (dev.upd / "request").write_text(request_text)
    dev.helper(github.url).run()
    assert dev.status()["state"] == "failed" and not (dev.upd / "request").exists() and dev.target.read_bytes() == OLD


@pytest.mark.parametrize("new_client", ["symlink", "hardlink", "fifo", "directory", "huge", "partial"])
def test_hostile_client_new(dev, github, tmp_path, new_client):
    dev.set_conf("update = yes\nupdate_trust_server = yes\n")
    secret = tmp_path / "secret"
    secret.write_bytes(NEW)
    dev.ask()
    f = dev.upd / "client.new"
    f.unlink()
    if new_client == "symlink":
        f.symlink_to(secret)
    elif new_client == "hardlink":
        os.link(secret, f)
    elif new_client == "fifo":
        os.mkfifo(f)
    elif new_client == "directory":
        f.mkdir()
    elif new_client == "huge":
        f.write_bytes(NEW + b"#" * up.MAX_CLIENT)
    else:
        f.write_bytes(NEW[:20])
    dev.helper(github.url).run()
    assert dev.status()["reason"] == "download_failed" and dev.target.read_bytes() == OLD
    assert secret.read_bytes() == NEW and not (dev.upd / "request").exists()


@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo"])
def test_hostile_request_is_taken_away(dev, github, tmp_path, kind):
    other = tmp_path / "other"
    other.write_text("keep")
    r = dev.upd / "request"
    if kind == "symlink":
        r.symlink_to(other)
    elif kind == "directory":
        (r / "sub").mkdir(parents=True)  # not empty: cannot be removed, only moved away
    else:
        os.mkfifo(r)
    dev.helper(github.url).run()
    assert not os.path.lexists(r) and other.read_text() == "keep" and dev.target.read_bytes() == OLD


def test_update_directory_as_a_link_is_removed_not_followed(dev, github, tmp_path):
    away = tmp_path / "away"
    away.mkdir()
    (away / "request").write_text("{}")
    dev.upd.rmdir()
    dev.upd.symlink_to(away)
    dev.helper(github.url).run()
    assert not os.path.lexists(dev.upd) and (away / "request").exists() and dev.target.read_bytes() == OLD


def test_swapping_the_file_after_the_check_changes_nothing(dev, github):
    github.release("1.2.0", NEW)
    dev.ask()
    evil = client_bytes("1.2.0", "import os\n")
    h = dev.helper(github.url)
    real = h.release_hash

    def swap_then_answer(version):
        (dev.upd / "client.new").write_bytes(evil)
        (dev.upd / "request").write_text("{}")
        return real(version)

    h.release_hash = swap_then_answer
    h.handle_request()
    assert dev.target.read_bytes() == NEW


def test_status_never_follows_a_link_of_the_user(dev, github, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    (dev.upd / "status.json").symlink_to(victim)
    (dev.state / "status.json").symlink_to(victim)
    dev.ask()
    dev.helper(github.url).run()
    assert victim.read_text() == "keep"


@pytest.mark.parametrize("connects", [False, "0" * 64])
def test_rollback_when_the_new_client_does_not_connect(dev, github, connects):
    github.release("1.2.0", NEW)
    dev.ask()
    (dev.upd / "connected").write_text(sha(NEW) + "\n")  # planted before: removed before the swap
    dev.helper(github.url, connects=connects, seconds=0.3).run()
    assert dev.target.read_bytes() == OLD and dev.restarts() == 2
    assert (dev.status()["state"], dev.status()["reason"]) == ("rolled_back", "no_connection")
    assert not (dev.own / "pending.json").exists()


def test_watch_resumes_after_a_reboot(dev, github):
    dev.target.write_bytes(NEW)
    (dev.own / "previous").write_bytes(OLD)
    (dev.own / "pending.json").write_text(json.dumps(
        {"id": "ab", "version": "1.2.0", "sha256": sha(NEW), "old_sha256": sha(OLD), "method": "release"}))
    dev.helper(github.url, seconds=0.2).run()
    assert dev.target.read_bytes() == OLD and dev.status()["state"] == "rolled_back"


def test_read_only_root_is_refused(dev, github):
    (dev.root / "proc").mkdir()
    (dev.root / "proc/mounts").write_text("overlayroot / overlay rw 0 0\n")
    github.release("1.2.0", NEW)
    dev.ask()
    dev.helper(github.url).run()
    assert dev.status()["reason"] == "read_only_root"


def test_test_hooks_need_root_option():
    for args in (["--release-base", "http://192.0.2.1"], ["--rollback-seconds", "1"], ["--root", "/", "--release-base", "x"]):
        with pytest.raises(SystemExit):
            up.main(args)


# -- the whole way: button, hint, download over the pinned connection, helper

@pytest.fixture
async def srv(tmp_path, monkeypatch):
    client = tmp_path / "served"
    shutil.copytree(REPO / "client", client)
    with open(client / "ttywall-tty", "a", encoding="utf-8") as fh:
        fh.write("# a newer build\n")
    monkeypatch.setenv("TTYWALL_CLIENT_DIR", str(client))
    from ttywall.web import clientpack

    monkeypatch.setattr(clientpack, "_default", None)
    s = await start_server(tmp_path, monkeypatch)
    s.served = (client / "ttywall-tty").read_bytes()
    yield s
    await stop_server(s)


@pytest.fixture
def term(tmp_path):
    master, slave, path = pty_pair()
    yield path
    close_pty(master, slave)


async def row(srv) -> dict:
    _, doc = await srv.api("GET", "displays")
    return doc["displays"][0]


async def stop(client, task):
    await client.shutdown()
    await asyncio.wait_for(task, 5)


async def test_a_device_without_the_opt_in_answers_not_allowed(srv, term, tt, tmp_path):
    client, task = await srv.pair("desk-1", term, tt, str(tmp_path / "state"), pin=await srv.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        code, doc = await srv.api("POST", "displays/desk-1/client-update", {})
        assert (code, doc["result"]) == (200, "not_allowed"), doc
        r = await row(srv)
        assert r["client_update"]["text"] == "refused: updates not allowed on this device" and not r["update_allowed"]
        assert not (tmp_path / "state" / "update").exists()
    finally:
        await stop(client, task)


async def test_button_to_installed_client(srv, term, tt, tmp_path, github, monkeypatch):
    monkeypatch.setattr(tt, "_IDENT", None)
    dev = Device(tmp_path / "root")
    dev.target.write_bytes((REPO / "client" / "ttywall-tty").read_bytes())
    github.release(tt.VERSION, srv.served)
    await srv.api("POST", "pairing/window", {"open": True})
    s = tt.Settings(server=srv.url, pin=await srv.pin(), tty=term, blank_method="black", state_dir=str(dev.state),
                    update=True, update_dir=str(dev.own))
    client = tt.Client(s, tt.Tty(term, "black"), probes=False, backoff=lambda n: 0.3)
    task = asyncio.ensure_future(client.run())
    try:
        for _ in range(100):
            _, doc = await srv.api("GET", "pairing/requests")
            if doc["requests"]:
                await srv.api("POST", f"pairing/requests/{doc['requests'][0]['id']}/approve", {"name": "desk-1"})
                break
            await asyncio.sleep(0.1)
        await until(lambda: client.connected, 15, "connected")
        code, doc = await srv.api("POST", "displays/desk-1/client-update", {})
        assert (code, doc["result"]) == (200, "requested"), doc
        await until(lambda: (dev.upd / "request").exists(), 15, "the request")
        assert (dev.upd / "client.new").read_bytes() == srv.served
        run = asyncio.get_running_loop().run_in_executor(None, dev.helper(github.url, seconds=20).run)
        await asyncio.wait_for(run, 30)
        assert dev.target.read_bytes() == srv.served
        for _ in range(100):
            u = (await row(srv))["client_update"]
            if u["state"] == "updated":
                break
            await asyncio.sleep(0.1)
        assert u["text"] == f"updated to {tt.VERSION}", u
        _, audit = await srv.api("GET", "audit")
        assert "client_update" in json.dumps(audit)
    finally:
        await stop(client, task)


async def test_only_an_administrator(srv):
    async with srv.http.post(srv.base + "/api/v1/tokens", json={"name": "c", "scope": "control"},
                             headers={"X-CSRF-Token": srv.csrf}) as r:
        token = (await r.json()).get("token")
    assert token
    import aiohttp

    async with aiohttp.ClientSession() as http:
        async with http.post(srv.base + "/api/v1/displays/desk-1/client-update", json={},
                             headers={"Authorization": f"Bearer {token}"}) as r:
            assert r.status == 403
