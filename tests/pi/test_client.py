"""Client behaviour against a fake `ssh` (a python script) and a pty standing in for tty1."""
import asyncio
import fcntl
import json
import os
import struct
import sys
import termios

import pytest

FAKE = r'''#!{py}
import json, os, struct, sys, time
mode = os.environ["FAKE_MODE"]
log = os.environ.get("FAKE_LOG")
def frame(t, p=b""): return t + struct.pack(">I", len(p)) + p
out = sys.stdout.buffer
if mode == "die":
    sys.stderr.write("ssh: connect to host example.com port 2222: No route to host\n"); sys.exit(255)
if mode == "hang":
    out.write(frame(b"H", b"{{}}")); out.flush(); time.sleep(60); sys.exit(0)
if mode == "serve":
    if os.environ.get("FAKE_CTRL_FIRST"):
        out.write(frame(b"C", os.environ["FAKE_CTRL_FIRST"].encode())); out.flush()
    out.write(frame(b"H", b"{{}}") + frame(b"D", b"PAYLOAD-ONE")); out.flush()
    if os.environ.get("FAKE_CTRL"):
        out.write(frame(b"C", os.environ["FAKE_CTRL"].encode())); out.flush()
    fd = sys.stdin.buffer
    while True:
        hdr = fd.read(5)
        if len(hdr) < 5: break
        n = struct.unpack(">I", hdr[1:])[0]
        body = fd.read(n)
        if log:
            open(log, "a").write(json.dumps([hdr[:1].decode(), body.decode()]) + "\n")
'''


@pytest.fixture
def pty_tty():
    master, slave = os.openpty()
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    os.set_blocking(master, False)
    yield master, os.ttyname(slave)
    os.close(master)
    os.close(slave)


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    p = tmp_path / "fakessh"
    p.write_text(FAKE.format(py=sys.executable))
    p.chmod(0o755)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    return p, tmp_path / "log"


def drain(master) -> bytes:
    out = b""
    while True:
        try:
            chunk = os.read(master, 65536)
        except (BlockingIOError, OSError):
            return out
        if not chunk:
            return out
        out += chunk


async def until(pred, timeout=8.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


def make(tt, fake, ttyname, **kw):
    s = tt.Settings(host="example.com", user="desk-1", display_id="desk-1", tty=ttyname, ssh=str(fake),
                    blank_method="black", term="linux")
    tty = tt.Tty(ttyname, "black")
    return tt.Client(s, tty, probes=False, **kw), tty


def log_entries(path):
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


async def test_hello_data_and_status(tt, fake_ssh, pty_tty, monkeypatch):
    fake, log = fake_ssh
    master, name = pty_tty
    monkeypatch.setenv("FAKE_MODE", "serve")
    c, tty = make(tt, fake, name, status_interval=0.3)
    task = asyncio.create_task(c.run())
    seen = b""

    def got():
        nonlocal seen
        seen += drain(master)
        return b"PAYLOAD-ONE" in seen

    await until(got)
    await until(lambda: any(e[0] == "S" for e in log_entries(log)))
    await c.shutdown()
    await asyncio.wait_for(task, 10)
    tty.close()
    ents = log_entries(log)
    assert ents[0][0] == "J"
    hello = json.loads(ents[0][1])
    assert hello["proto"] == 1 and (hello["cols"], hello["rows"]) == (100, 30) and hello["term"] == "linux"
    assert "blank" in hello["caps"]
    st = json.loads(next(e for e in ents if e[0] == "S")[1])
    assert st["screen"] == "on" and st["cols"] == 100


async def test_control_screen_off_stops_data_and_reports(tt, fake_ssh, pty_tty, monkeypatch):
    fake, log = fake_ssh
    master, name = pty_tty
    monkeypatch.setenv("FAKE_MODE", "serve")
    monkeypatch.setenv("FAKE_CTRL", '{"screen":"off"}')
    c, tty = make(tt, fake, name, status_interval=30)
    task = asyncio.create_task(c.run())
    await until(lambda: not c.screen_on)
    await until(lambda: any(e[0] == "S" and json.loads(e[1])["screen"] == "off" for e in log_entries(log)))
    await c.shutdown()
    await asyncio.wait_for(task, 10)
    tty.close()


async def test_hung_server_triggers_disconnected_screen(tt, fake_ssh, pty_tty, monkeypatch):
    fake, _ = fake_ssh
    master, name = pty_tty
    monkeypatch.setenv("FAKE_MODE", "hang")
    c, tty = make(tt, fake, name, frame_timeout=1.0, backoff=lambda n: 0.5)
    task = asyncio.create_task(c.run())
    seen = b""

    def got():
        nonlocal seen
        seen += drain(master)
        return b"D I S C O N N E C T E D" in seen

    await until(got, 15)
    assert "no frame from server" in c.last_error
    await until(lambda: c.connections >= 2, 15)  # reconnects forever
    await c.shutdown()
    await asyncio.wait_for(task, 10)
    tty.close()


async def test_ssh_failure_shows_stderr_and_retries(tt, fake_ssh, pty_tty, monkeypatch):
    fake, _ = fake_ssh
    master, name = pty_tty
    monkeypatch.setenv("FAKE_MODE", "die")
    c, tty = make(tt, fake, name, backoff=lambda n: 0.3)
    task = asyncio.create_task(c.run())
    seen = b""

    def got():
        nonlocal seen
        seen += drain(master)
        return b"No route to host" in seen

    await until(got)
    await until(lambda: c.attempt >= 2)
    await c.shutdown()
    await asyncio.wait_for(task, 10)
    tty.close()


async def test_dark_screen_stays_dark_across_reconnect(tt, fake_ssh, pty_tty, monkeypatch):
    """Server sends C off before its first D: the panel never wakes up."""
    fake, log = fake_ssh
    master, name = pty_tty
    monkeypatch.setenv("FAKE_MODE", "serve")
    monkeypatch.setenv("FAKE_CTRL_FIRST", '{"screen":"off"}')
    c, tty = make(tt, fake, name)
    c.screen_on = False  # dark from a previous session
    calls = []
    real = tty.set_screen
    tty.set_screen = lambda on: (calls.append(on), real(on))[1]
    task = asyncio.create_task(c.run())
    await until(lambda: c.connected)
    await asyncio.sleep(0.3)
    seen = drain(master)
    await c.shutdown()
    await asyncio.wait_for(task, 10)
    tty.close()
    assert not c.screen_on and True not in calls
    assert b"PAYLOAD-ONE" not in seen


async def test_dark_screen_wakes_for_server_without_screen_control(tt, fake_ssh, pty_tty, monkeypatch):
    fake, log = fake_ssh
    master, name = pty_tty
    monkeypatch.setenv("FAKE_MODE", "serve")
    monkeypatch.delenv("FAKE_CTRL_FIRST", raising=False)
    c, tty = make(tt, fake, name)
    c.screen_on = False
    task = asyncio.create_task(c.run())
    seen = b""

    def got():
        nonlocal seen
        seen += drain(master)
        return b"PAYLOAD-ONE" in seen

    await until(got)
    assert c.screen_on
    await c.shutdown()
    await asyncio.wait_for(task, 10)
    tty.close()
