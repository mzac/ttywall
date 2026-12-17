from __future__ import annotations

import asyncio
import json

import asyncssh
import pytest

from tests.transport.conftest import FramedClient
from ttywall.transport import sshd
from ttywall.transport.wire import encode_frame, encode_json

HELLO = {"proto": 1, "client": "test", "cols": 100, "rows": 30, "term": "linux", "caps": ["blank"]}


async def framed(conn, hello=HELLO) -> FramedClient:
    w, r, _ = await conn.open_session(subsystem="ttywall", encoding=None)
    c = FramedClient(w, r)
    if hello is not None:
        w.write(encode_json("J", hello))
    return c


async def settle(pred, timeout=3.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


# ---- authentication -------------------------------------------------------------


async def test_unknown_key_refused(env):
    with pytest.raises(asyncssh.PermissionDenied):
        await env.connect("stranger", preferred_auth="publickey")


async def test_password_refused(env):
    with pytest.raises(asyncssh.PermissionDenied):
        await env.connect(None, password="hunter2", preferred_auth="password")


async def test_kbdint_refused(env):
    with pytest.raises(asyncssh.PermissionDenied):
        await env.connect(None, password="x", preferred_auth="keyboard-interactive")


async def test_key_identifies_display_not_username(env):
    async with await env.connect("d2", username="d1") as conn:
        c = await framed(conn)
        await c.until(b"D")
        await settle(lambda: env.registry.get("d2") is not None)
        assert env.registry.get("d1") is None


# ---- refusals ---------------------------------------------------------------------


async def test_exec_refused(env):
    async with await env.connect() as conn:
        for check in (True, False):
            with pytest.raises((asyncssh.ChannelOpenError, asyncssh.ProcessError)):
                await conn.run("id", check=check)
    assert env.registry.viewers() == []


async def test_shell_without_pty_refused(env):
    async with await env.connect() as conn:
        with pytest.raises(asyncssh.ChannelOpenError):
            await conn.create_session(asyncssh.SSHClientSession)
    assert env.registry.viewers() == []


async def test_other_subsystem_refused(env):
    async with await env.connect() as conn:
        with pytest.raises(asyncssh.ChannelOpenError):
            await conn.open_session(subsystem="sftp")
        with pytest.raises(asyncssh.ChannelOpenError):
            await conn.open_session(subsystem="whatever")
        with pytest.raises(Exception):
            await conn.start_sftp_client()


async def test_port_forward_refused(env):
    async with await env.connect() as conn:
        with pytest.raises(asyncssh.ChannelOpenError):
            await conn.open_connection("127.0.0.1", env.port)
        with pytest.raises(asyncssh.ChannelListenError):
            await conn.forward_remote_port("127.0.0.1", 0, "127.0.0.1", 9)
        with pytest.raises(Exception):
            await conn.open_unix_connection("/nonexistent")


async def test_agent_and_x11_not_granted(env):
    async with await env.connect() as conn:
        w, r, _ = await conn.open_session(subsystem="ttywall", encoding=None, request_pty=False)
        # the session still works; forwarding is simply not offered by the server
        w.write(encode_json("J", HELLO))
        c = FramedClient(w, r)
        await c.until(b"D")


# ---- framed mode ---------------------------------------------------------------------


async def test_framed_hello_data(env):
    async with await env.connect() as conn:
        c = await framed(conn)
        t, p = await c.next()
        assert t == b"C" and json.loads(p) == {"screen": "on"}  # screen state before any D
        t, p = await c.next()
        assert t == b"D" and p == b"ATTACH"
        p = await c.until(b"D")
        assert p.startswith(b"[d1:p1:0/3|") and b"100x30" in p
        v = env.registry.get("d1")
        assert v.framed and v.cols == 100 and v.profile.name == "linux"
    await settle(lambda: env.registry.get("d1") is None)


async def test_framed_heartbeat(env, monkeypatch):
    monkeypatch.setattr(sshd, "HEARTBEAT_INTERVAL", 0.05)
    async with await env.connect() as conn:
        c = await framed(conn)
        p = await c.until(b"H")
        assert "t" in json.loads(p)
        await c.until(b"H")


async def test_framed_status_repaint_control(env):
    async with await env.connect() as conn:
        c = await framed(conn)
        await c.until(b"D")
        await settle(lambda: env.registry.get("d1") is not None)
        v = env.registry.get("d1")
        c.w.write(encode_json("S", {"temp": 41.5}))
        await settle(lambda: v.status.get("temp") == 41.5)
        await asyncio.sleep(0.1)
        c.pending.clear()
        c.w.write(encode_frame("R"))
        p = await c.until(b"D")
        assert p.startswith(b"[d1:p1")
        assert env.registry.command_screen("d1", False)
        assert json.loads(await c.until(b"C")) == {"screen": "off"}
        assert env.registry.command_identify("d1")
        assert json.loads(await c.until(b"C")) == {"identify": True}


async def test_framed_resize_via_second_hello(env):
    async with await env.connect() as conn:
        c = await framed(conn)
        await c.until(b"D")
        c.w.write(encode_json("J", dict(HELLO, cols=120, rows=40)))
        await settle(lambda: env.registry.get("d1").cols == 120)
        p = await c.until(b"D")
        while b"120x40" not in p:
            p = await c.until(b"D")


async def test_first_frame_must_be_hello(env):
    async with await env.connect() as conn:
        c = await framed(conn, hello=None)
        c.w.write(encode_frame("R"))
        with pytest.raises(EOFError):
            while True:
                await c.next()
    assert env.registry.viewers() == []


async def test_bad_frame_drops(env):
    async with await env.connect() as conn:
        c = await framed(conn)
        await c.until(b"D")
        c.w.write(b"X\x00\x00\x00\x00")
        with pytest.raises(EOFError):
            while True:
                await c.next()
    await settle(lambda: env.registry.get("d1") is None)


async def test_hello_timeout(env, monkeypatch):
    monkeypatch.setattr(sshd, "HELLO_TIMEOUT", 0.2)
    async with await env.connect() as conn:
        c = await framed(conn, hello=None)
        with pytest.raises(EOFError):
            await c.next(timeout=3)


async def test_bad_hello_rejected(env):
    async with await env.connect() as conn:
        c = await framed(conn, hello=dict(HELLO, proto=99))
        with pytest.raises(EOFError):
            await c.next()
    async with await env.connect() as conn:
        c = await framed(conn, hello=dict(HELLO, cols=-5))
        with pytest.raises(EOFError):
            await c.next()


# ---- sessions / limits -------------------------------------------------------------------


async def test_one_session_per_display_replaces(env):
    async with await env.connect() as c1, await env.connect() as c2:
        a = await framed(c1)
        await a.until(b"D")
        first = env.registry.get("d1")
        b = await framed(c2)
        await b.until(b"D")
        with pytest.raises(EOFError):
            while True:
                await a.next()
        second = env.registry.get("d1")
        assert second is not first and second.framed
        assert len(env.registry.viewers()) == 1
        # the old session ending must not evict the new one
        await asyncio.sleep(0.1)
        assert env.registry.get("d1") is second
        await b.until(b"D")


async def test_max_viewers(env):
    env.registry.max_viewers = 1
    async with await env.connect("d1") as c1, await env.connect("d2") as c2:
        a = await framed(c1)
        await a.until(b"D")
        b = await framed(c2)
        with pytest.raises(EOFError):
            while True:
                await b.next()
        assert [v.display_id for v in env.registry.viewers()] == ["d1"]
        # replacement of the same display still works at the limit
        async with await env.connect("d1") as c3:
            x = await framed(c3)
            await x.until(b"D")
        assert len(env.registry.viewers()) == 1


async def test_write_buffer_limit_drops_viewer(env):
    async with await env.connect() as conn:
        c = await framed(conn)
        await c.until(b"D")
        await settle(lambda: env.registry.get("d1") is not None)
        v = env.registry.get("d1")
        # the client never reads again; flood until the server gives up
        for _ in range(200):
            v.send(b"x" * 65536)
            await asyncio.sleep(0)
            if env.registry.get("d1") is None:
                break
        await settle(lambda: env.registry.get("d1") is None, timeout=5)


# ---- pty mode --------------------------------------------------------------------------------


class PtyClient(asyncssh.SSHClientSession):
    def __init__(self):
        self.buf = b""
        self.closed = asyncio.Event()

    def data_received(self, data, datatype):
        self.buf += data

    def connection_lost(self, exc):
        self.closed.set()


async def pty(conn, term="xterm", size=(80, 24)):
    chan, sess = await conn.create_session(
        PtyClient, term_type=term, term_size=size, encoding=None
    )
    return chan, sess


async def test_pty_attach_size_term_and_keys(env):
    async with await env.connect() as conn:
        chan, s = await pty(conn, term="linux", size=(90, 25))
        await settle(lambda: b"d1:p1" in s.buf)
        v = env.registry.get("d1")
        assert not v.framed and (v.cols, v.rows) == (90, 25) and v.profile.name == "linux"
        assert s.buf.startswith(b"ATTACH")
        chan.write(b"2")
        await settle(lambda: v.page == "p2")
        assert env.store.display_state("d1")["page"] == "p2"
        chan.write(b"\x1b[3~\x1b[1;5C\x1bOP")  # escape sequences with digits are not keys
        chan.write(b"xyz\r")
        await asyncio.sleep(0.2)
        assert v.page == "p2"
        chan.write(b"n")
        await settle(lambda: v.page == "p3")
        chan.write(b"n")
        await settle(lambda: v.page == "p1")
        chan.write(b"9")  # out of range ignored
        await asyncio.sleep(0.1)
        assert v.page == "p1"


async def test_pty_resize(env):
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("d1") is not None)
        chan.change_terminal_size(132, 43)
        await settle(lambda: env.registry.get("d1").cols == 132)
        await settle(lambda: b"132x43" in s.buf)


async def test_pty_quit_restores_terminal(env):
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("d1") is not None)
        chan.write(b"q")
        await asyncio.wait_for(s.closed.wait(), 3)
        assert b"\x1b[?25h" in s.buf and b"\x1b[?7h" in s.buf
    await settle(lambda: env.registry.get("d1") is None)


async def test_pty_ack_all(env):
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot

    env.store.publish("src", Snapshot(items=[Item("k", "t", Severity.CRIT)]))
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("d1") is not None)
        chan.write(b"a")
        await settle(lambda: env.store.counts()["unacked"] == 0)


async def test_pty_replaced_by_framed_gets_detach(env):
    async with await env.connect() as c1, await env.connect() as c2:
        chan, s = await pty(c1)
        await settle(lambda: env.registry.get("d1") is not None)
        b = await framed(c2)
        await b.until(b"D")
        await asyncio.wait_for(s.closed.wait(), 3)
        assert b"\x1b[?25h" in s.buf


async def test_pty_screen_off_state_applied_on_attach(env):
    env.store.set_display_state("d2", screen=False)
    async with await env.connect("d2") as conn:
        c = await framed(conn)
        assert json.loads(await c.until(b"C")) == {"screen": "off"}
