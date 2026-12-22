"""M8 acceptance: the real server and the real client over TLS (pairing, revoke, rotate, pin, watchdog)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import ssl

import pytest

from tests.client.harness import close_pty, drain, pty_pair, start_server, stop_server, until



class Screen:
    def __init__(self, master):
        self.master = master
        self.buf = b""

    def pump(self) -> bytes:
        self.buf += drain(self.master)
        return self.buf

    def has(self, text: str) -> bool:
        raw = self.pump().decode("utf-8", "replace")
        plain = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", raw)
        return text in plain or text in re.sub(r"\s+", "", plain) or text.replace(" ", "") in plain.replace(" ", "")

    async def wait(self, text: str, timeout: float = 10.0):
        await until(lambda: self.has(text), timeout, f"{text!r} on the screen")

    def mark(self):
        self.pump()
        self.buf = b""


@pytest.fixture
async def srv(tmp_path, monkeypatch):
    s = await start_server(tmp_path, monkeypatch)
    yield s
    await stop_server(s)


@pytest.fixture
def term(tmp_path):
    master, slave, path = pty_pair()
    yield Screen(master), path, str(tmp_path / "state")
    close_pty(master, slave)


async def stop(client, task):
    await client.shutdown()
    await asyncio.wait_for(task, 5)


async def test_pairing_then_frames_then_key_stored_hashed(srv, term, tt):
    screen, tty, state = term
    pin = await srv.pin()
    client, task = await srv.pair("desk-1", tty, tt, state, pin=pin)
    try:
        await until(lambda: client.connected, 15, "connected")
        code, doc = await srv.api("GET", "displays")
        row = doc["displays"][0]
        assert row["name"] == "desk-1" and row["connected"] is True
        creds = json.loads(open(os.path.join(state, "credentials.json")).read())
        key = creds["api_key"]
        assert key.startswith("ttw_") and oct(os.stat(os.path.join(state, "credentials.json")).st_mode & 0o777) == "0o600"
        # the server stores only the hash, and no API answer carries the key
        files = [f for f in srv.data.rglob("*") if f.is_file()]
        assert any(f.name == "ttywall.db" for f in files)
        assert all(key.encode() not in f.read_bytes() for f in files)
        assert key not in json.dumps(doc)
        await screen.wait("TTYWALL", 15)
    finally:
        await stop(client, task)


async def test_pairing_code_on_console_and_deny(srv, term, tt):
    screen, tty, state = term
    pin = await srv.pin()
    await srv.api("POST", "pairing/window", {"open": True})
    s = tt.Settings(server=srv.url, pin=pin, tty=tty, blank_method="black", state_dir=state, term="linux")
    client = tt.Client(s, tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3)
    task = asyncio.ensure_future(client.run())
    try:
        for _ in range(100):
            _, doc = await srv.api("GET", "pairing/requests")
            if doc["requests"]:
                break
            await asyncio.sleep(0.1)
        req = doc["requests"][0]
        assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", req["code"])
        await screen.wait("PAIRING")  # the pairing screen is on the console (the code itself is in large letters)
        assert (await srv.pin()).split(":")[1][:16] in screen.buf.decode("utf-8", "replace")
        st, _ = await srv.api("POST", f"pairing/requests/{req['id']}/deny")
        assert st == 200
        await screen.wait("PAIRINGDENIED", 10)
        assert not os.path.exists(os.path.join(state, "credentials.json"))
    finally:
        await stop(client, task)


async def test_pairing_survives_failed_handshakes_without_anyone_looking_at_the_console(srv, term, tt, monkeypatch):
    """#748: the first TLS handshakes fail, the client draws DISCONNECTED for each and nothing here reads the
    screen. The fifteen screens are more than a pty holds, so this hangs unless the harness reads it all the time."""
    screen, tty, state = term
    real, calls = tt.open_conn, []

    async def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) <= 15:
            raise ssl.SSLError("RECORD_LAYER_FAILURE")
        return await real(*args, **kwargs)

    monkeypatch.setattr(tt, "open_conn", flaky)
    client, task = await srv.pair("desk-1", tty, tt, state, pin=await srv.pin(), retry=0.05)
    try:
        await until(lambda: client.connected, 15, "connected")
        assert len(calls) > 15
        assert len(screen.pump()) > 20000
    finally:
        await stop(client, task)


async def test_revoke_shows_key_revoked_within_2s_and_returns_to_pairing(srv, term, tt):
    screen, tty, state = term
    client, task = await srv.pair("desk-1", tty, tt, state, pin=await srv.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        screen.mark()
        t0 = asyncio.get_running_loop().time()
        st, _ = await srv.api("DELETE", "displays/desk-1/key")
        assert st == 200
        await screen.wait("KEYREVOKED", 2.0)
        assert asyncio.get_running_loop().time() - t0 < 2.5
        # back to pairing: a new request appears, the old key is gone
        await srv.api("POST", "pairing/window", {"open": True})
        for _ in range(100):
            _, doc = await srv.api("GET", "pairing/requests")
            if doc["requests"]:
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("client did not return to pairing")
        assert not os.path.exists(os.path.join(state, "credentials.json")) or "ttw_" not in open(os.path.join(state, "credentials.json")).read()
    finally:
        await stop(client, task)


async def test_cli_revoke_also_ends_the_stream(srv, term, tt):
    screen, tty, state = term
    client, task = await srv.pair("desk-1", tty, tt, state, pin=await srv.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        from ttywall.settings import cli as c

        import io

        assert c.main(["--data-dir", str(srv.data), "display", "revoke", "desk-1"], io.StringIO()) == 0
        await until(lambda: not client.connected, 6, "disconnected after a CLI revoke")
    finally:
        await stop(client, task)


async def test_rotate_in_band_old_key_refused_after_confirmation(srv, term, tt):
    screen, tty, state = term
    client, task = await srv.pair("desk-1", tty, tt, state, pin=await srv.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        old = json.loads(open(os.path.join(state, "credentials.json")).read())["api_key"]
        st, doc = await srv.api("POST", "displays/desk-1/key")
        assert st == 200, doc
        assert old not in json.dumps(doc)
        for _ in range(100):
            new = json.loads(open(os.path.join(state, "credentials.json")).read())["api_key"]
            if new != old:
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("key not rotated")
        # after the client confirmed (S frame with key_id) the old key no longer works ...
        await until(lambda: srv_auth(srv, old) is None, 10, "old key retired after confirmation")
        assert srv_auth(srv, new) is not None
        # ... and the live session goes on with the new key: no "key revoked", no reconnect, key kept
        conns = client.connections
        screen.mark()
        await asyncio.sleep(5.0)
        assert client.connected and client.connections == conns, client.last_error
        assert not screen.has("KEYREVOKED")
        assert json.loads(open(os.path.join(state, "credentials.json")).read())["api_key"] == new
    finally:
        await stop(client, task)


def srv_auth(srv, key):
    import sqlite3
    from ttywall.transport.pairing import hash_key

    db = sqlite3.connect(srv.data / "ttywall.db")
    try:
        row = db.execute("select id from displays where key_hash=? or prev_key_hash=?", (hash_key(key),) * 2).fetchone()
    finally:
        db.close()
    return row


async def test_pin_mismatch_refuses_and_sends_no_key(srv, term, tt):
    screen, tty, state = term
    client, task = await srv.pair("desk-1", tty, tt, state, pin=await srv.pin())
    await until(lambda: client.connected, 15, "connected")
    await stop(client, task)
    key = json.loads(open(os.path.join(state, "credentials.json")).read())["api_key"]

    # a server that is not ours: a TLS listener with another certificate that records what it receives
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    import datetime

    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "imposter")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1)).sign(k, hashes.SHA256()))
    crt, keyf = srv.data / "imp.crt", srv.data / "imp.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyf.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, keyf)
    got = bytearray()

    async def handle(r, w):
        try:
            got.extend(await asyncio.wait_for(r.read(65536), 2))
        except Exception:
            pass
        w.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    port = server.sockets[0].getsockname()[1]
    try:
        real_pin = await srv.pin()
        s = tt.Settings(server=f"https://127.0.0.1:{port}", pin=real_pin, tty=tty, blank_method="black", state_dir=state, term="linux")
        c2 = tt.Client(s, tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3)
        screen.mark()
        t2 = asyncio.ensure_future(c2.run())
        await screen.wait("IDENTITYCHANGED", 10)
        assert key.encode() not in bytes(got) and b"Authorization" not in bytes(got) and b"GET" not in bytes(got)
        assert not c2.connected
        await stop(c2, t2)
    finally:
        server.close()


async def test_plain_http_refused_by_server_and_client(srv, term, tt):
    screen, tty, state = term
    s = tt.Settings(server=srv.base, tty=tty, blank_method="black", state_dir=state, term="linux")
    c = tt.Client(s, tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3)
    task = asyncio.ensure_future(c.run())
    await asyncio.sleep(1.0)
    assert not c.connected
    await stop(c, task)
    # even when the client opts in, the server refuses a display over plain HTTP
    st, doc = await srv.api("GET", "pairing/requests")
    assert doc["requests"] == []
    import aiohttp
    async with aiohttp.ClientSession() as http:
        async with http.post(srv.base + "/api/v1/pair/start", json={"name": "x"}) as r:
            assert r.status == 403 and (await r.json())["error"]["code"] == "plaintext_refused"
        async with http.get(srv.base + "/api/v1/display/ws", headers={"Authorization": "Bearer ttw_x_y"}) as r:
            assert r.status == 403


async def test_watchdog_silent_server_draws_disconnected_and_recovers(srv, term, tt, monkeypatch):
    from ttywall.transport import displayws

    screen, tty, state = term

    async def silent(self):  # no heartbeats and no key checks
        await asyncio.sleep(3600)

    mute = {"on": True}
    real = displayws.DisplaySession._enqueue

    def enqueue(self, data):  # the connection stays open but nothing arrives any more (a hung server)
        if not mute["on"]:
            real(self, data)

    monkeypatch.setattr(displayws.DisplaySession, "_ticker", silent)
    monkeypatch.setattr(displayws.DisplaySession, "_enqueue", enqueue)
    s = tt.Settings(server=srv.url, pin=await srv.pin(), tty=tty, blank_method="black", state_dir=state, term="linux")
    await srv.api("POST", "pairing/window", {"open": True})
    client = tt.Client(s, tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3, frame_timeout=1.5)
    task = asyncio.ensure_future(client.run())
    try:
        for _ in range(100):
            _, doc = await srv.api("GET", "pairing/requests")
            if doc["requests"]:
                await srv.api("POST", f"pairing/requests/{doc['requests'][0]['id']}/approve", {"name": "desk-1"})
                break
            await asyncio.sleep(0.1)
        await screen.wait("DISCONNECTED", 12)
        assert "no frame" in client.last_error
        monkeypatch.undo()
        mute["on"] = False
        await until(lambda: client.connected, 15, "reconnected once the server speaks again")
    finally:
        await stop(client, task)


async def test_installer_pairs_through_the_real_server(srv, tmp_path):
    """sh install.sh --root R ...: pins the certificate, shows a code, waits for approval, stores the key."""
    from pathlib import Path

    from ttywall.web.clientpack import build_installer

    repo = Path(__file__).resolve().parents[2]
    script = repo / ".dev" / "tmp" / "install-e2e.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(build_installer(repo / "client"))
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc/os-release").write_text("ID=debian\n")
    pin = await srv.pin()
    await srv.api("POST", "pairing/window", {"open": True})
    proc = await asyncio.create_subprocess_exec(
        "sh", str(script), "--root", str(root), "--server", srv.url, "--pin", pin, "--name", "desk-9", "--no-packages",
        "--no-boot-config", "--yes", "--pair-timeout", "60",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=dict(os.environ, TMPDIR=str(repo / ".dev" / "tmp")))
    try:
        for _ in range(200):
            _, doc = await srv.api("GET", "pairing/requests")
            if doc["requests"]:
                st, _ = await srv.api("POST", f"pairing/requests/{doc['requests'][0]['id']}/approve", {"name": "desk-9"})
                assert st == 200
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("installer made no pairing request")
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    finally:
        if proc.returncode is None:
            proc.kill()
    assert proc.returncode == 0, out.decode()
    creds = json.loads((root / "var/lib/ttywall/credentials.json").read_text())
    assert creds["api_key"].startswith("ttw_") and creds["name"] == "desk-9"
    assert creds["api_key"] not in out.decode()

    # a wrong pin: exit 4 and nothing is sent to the "server" (it is ours, the check fails on the pin)
    root2 = tmp_path / "root2"
    (root2 / "etc").mkdir(parents=True)
    (root2 / "etc/os-release").write_text("ID=debian\n")
    bad = "sha256:" + "0" * 64
    p2 = await asyncio.create_subprocess_exec(
        "sh", str(script), "--root", str(root2), "--server", srv.url, "--pin", bad, "--no-packages", "--no-boot-config", "--yes",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=dict(os.environ, TMPDIR=str(repo / ".dev" / "tmp")))
    out2, _ = await asyncio.wait_for(p2.communicate(), 30)
    assert p2.returncode == 4, out2.decode()
    _, doc = await srv.api("GET", "pairing/requests")
    assert doc["requests"] == []


async def test_key_without_pin_pins_on_first_connection(srv, term, tt):
    """A key made in the web interface and stored without --pin: the first stream connection records the
    certificate (trust on first use) before the key is sent; it is never sent to another certificate later."""
    screen, tty, state = term
    st, doc = await srv.api("POST", "displays", {"name": "desk-2"})
    assert st == 201
    os.makedirs(state, exist_ok=True)
    tt.save_credentials(state, tt.Credentials(api_key=doc["api_key"], key_id=doc["api_key"].split("_")[1]))
    s = tt.Settings(server=srv.url, tty=tty, blank_method="black", state_dir=state, term="linux")
    client = tt.Client(s, tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3)
    task = asyncio.ensure_future(client.run())
    try:
        await until(lambda: client.connected, 15, "connected")
    finally:
        await stop(client, task)
    creds = json.loads(open(os.path.join(state, "credentials.json")).read())
    assert creds["trust"] == "pin" and creds["pin"] == await srv.pin()
    assert tt.Client(s, tt.Tty(tty, "black"), probes=False).trust().mode == "pin"


async def _raw_session(srv, key: str, frames: list[bytes], wait: float = 4.0) -> tuple[int, bytes]:
    """Open the stream by hand over TLS, send the given (already framed) bytes, return (status, what came back)."""
    import base64

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    r, w = await asyncio.open_connection("127.0.0.1", srv.https_port, ssl=ctx)
    k = base64.b64encode(os.urandom(16)).decode()
    w.write((f"GET /api/v1/display/ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {k}\r\nSec-WebSocket-Version: 13\r\nAuthorization: Bearer {key}\r\n\r\n").encode())
    head = await r.readuntil(b"\r\n\r\n")
    for f in frames:
        w.write(f)
    await w.drain()
    got = b""
    end = asyncio.get_running_loop().time() + wait
    try:
        while (left := end - asyncio.get_running_loop().time()) > 0:
            d = await asyncio.wait_for(r.read(65536), left)
            if not d:
                break
            got += d
    except (asyncio.TimeoutError, ConnectionError):
        pass
    w.transport.abort()
    return int(head.split(b" ")[1]), got


def _close_code(got: bytes) -> int | None:
    """The status code of the server's close frame (the last frame it sent), parsed frame by frame."""
    import struct

    i, code = 0, None
    while i + 2 <= len(got):
        op, ln = got[i] & 0x0F, got[i + 1] & 0x7F
        j = i + 2
        if ln == 126:
            ln, j = struct.unpack(">H", got[j:j + 2])[0], j + 2
        elif ln == 127:
            ln, j = struct.unpack(">Q", got[j:j + 8])[0], j + 8
        if op == 8 and ln >= 2:
            code = struct.unpack(">H", got[j:j + 2])[0]
        i = j + ln
    return code


async def test_server_frames_rfc6455_masking_fragments_size(srv, tt):
    """Unmasked client frames close with 1002 (RFC 6455 5.1); a fragmented hello is accepted; a message over
    1 MiB closes with 1009; a text message closes with 4400."""
    st, doc = await srv.api("POST", "displays", {"name": "raw-1"})
    key = doc["api_key"]
    hello = tt.encode_json("J", {"proto": 2, "cols": 80, "rows": 24, "term": "xterm", "caps": []})
    m = os.urandom(4)
    fr = lambda op, p, **kw: tt.ws_frame(op, p, mask=kw.get("mask", m), fin=kw.get("fin", True))  # noqa: E731

    st, got = await _raw_session(srv, key, [fr(2, hello)])
    assert st == 101 and len(got) > 200 and _close_code(got) is None  # control: the dashboard streams
    assert len(hello) < 126
    st, got = await _raw_session(srv, key, [bytes([0x82, len(hello)]) + hello])  # mask bit clear
    assert _close_code(got) == 1002 and len(got) < 200
    st, got = await _raw_session(srv, key, [fr(2, hello[:7], fin=False), fr(0, hello[7:])])
    assert len(got) > 200 and _close_code(got) is None
    st, got = await _raw_session(srv, key, [fr(2, hello), fr(2, b"S" + b"x" * (1 << 20) + b"xx")])
    assert _close_code(got) == 1009
    st, got = await _raw_session(srv, key, [fr(2, hello), fr(1, b"hello")])
    assert _close_code(got) == 4400


async def test_install_commands_use_the_address_the_browser_used(srv):
    """Over the TLS listener the Displays page shows the address it was opened with (a published port such as
    18443 -> 8443 is only known from it); over HTTP it guesses host + the TLS port."""
    _, doc = await srv.api("GET", "pairing/requests")
    assert doc["server"]["https_url"] == f"https://127.0.0.1:{srv.https_port}"
    async with srv.http.get(srv.url + "/api/v1/pairing/requests", ssl=False,
                            headers={"Host": "displays.example.com:18443"}) as r:
        assert r.status == 200
        assert (await r.json())["server"]["https_url"] == "https://displays.example.com:18443"


async def test_planned_certificate_change_is_announced_and_followed(srv, term, tt):
    """3.7: stage -> the connected display stores the extra pin; activate -> it reconnects to the new
    certificate (still paired) and the new pin replaces the old one."""
    screen, tty, state = term
    old = await srv.pin()
    client, task = await srv.pair("desk-1", tty, tt, state, pin=old)
    try:
        await until(lambda: client.connected, 15, "connected")
        st, doc = await srv.api("POST", "tls/next", {})
        assert st == 201 and doc["next"]["pin"] != old
        new = doc["next"]["pin"]
        await until(lambda: new in client.creds.extra_pins, 10, "extra pin stored")
        assert client.creds.pin == old
        st, doc = await srv.api("GET", "tls")
        assert doc["next"]["announced_to"] == ["desk-1"]
        async def confirmed():
            return (await srv.api("GET", "tls"))[1]["next"]["confirmed_by"] == ["desk-1"]
        for _ in range(100):  # #251: the client's next status frame lists the stored pin
            if await confirmed():
                break
            await asyncio.sleep(0.1)
        assert await confirmed()
        assert doc["current"]["expires_in_days"] > 3000
        st, doc = await srv.api("POST", "tls/activate")
        assert st == 200 and doc["current"]["pin"] == new and doc["next"] is None and doc["not_announced"] == []
        await srv.api("POST", "displays/desk-1/command", {"command": "reconnect"})
        await until(lambda: client.creds.pin == new, 15, "pin replaced")
        assert client.creds.extra_pins == []
        await until(lambda: client.connected, 15, "connected again")
    finally:
        await stop(client, task)


async def test_unstage_ends_the_announcement(srv):
    st, doc = await srv.api("POST", "tls/next", {})
    assert st == 201
    st, doc = await srv.api("DELETE", "tls/next")
    assert st == 200 and doc["next"] is None
    st, doc = await srv.api("POST", "tls/activate")
    assert st == 409
    st, doc = await srv.api("POST", "tls/next", {"cert": "x", "key": "y"})
    assert st == 400
