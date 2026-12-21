from __future__ import annotations

import asyncio

import asyncssh
import pytest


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


async def test_key_identifies_viewer_not_username(env):
    async with await env.connect("d2", username="viewer:d1") as conn:
        await pty(conn)
        await settle(lambda: env.registry.get("viewer:d2") is not None)
        assert env.registry.get("viewer:d1") is None


async def test_no_keys_means_nobody_gets_in(env):
    """The viewer is off in effect until a viewer key is added."""
    env.ctx.keys = lambda: {}
    with pytest.raises(asyncssh.PermissionDenied):
        await env.connect("d1", preferred_auth="publickey")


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


async def test_every_subsystem_refused_including_the_old_framed_one(env):
    async with await env.connect() as conn:
        for name in ("ttywall", "sftp", "whatever"):
            with pytest.raises(asyncssh.ChannelOpenError):
                await conn.open_session(subsystem=name)
        with pytest.raises(Exception):
            await conn.start_sftp_client()
    assert env.registry.viewers() == []


async def test_port_forward_refused(env):
    async with await env.connect() as conn:
        with pytest.raises(asyncssh.ChannelOpenError):
            await conn.open_connection("127.0.0.1", env.port)
        with pytest.raises(asyncssh.ChannelListenError):
            await conn.forward_remote_port("127.0.0.1", 0, "127.0.0.1", 9)
        with pytest.raises(Exception):
            await conn.open_unix_connection("/nonexistent")


# ---- sessions / limits -------------------------------------------------------------------


async def test_one_session_per_viewer_replaces(env):
    async with await env.connect() as c1, await env.connect() as c2:
        _, s1 = await pty(c1)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        first = env.registry.get("viewer:d1")
        await pty(c2)
        await asyncio.wait_for(s1.closed.wait(), 3)
        assert b"\x1b[?25h" in s1.buf  # the replaced terminal is restored
        await settle(lambda: env.registry.get("viewer:d1") not in (None, first))
        second = env.registry.get("viewer:d1")
        assert len(env.registry.viewers()) == 1
        await asyncio.sleep(0.1)  # the old session ending must not evict the new one
        assert env.registry.get("viewer:d1") is second


async def test_max_viewers(env):
    env.registry.max_viewers = 1
    async with await env.connect("d1") as c1, await env.connect("d2") as c2:
        await pty(c1)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        _, s2 = await pty(c2)
        await asyncio.wait_for(s2.closed.wait(), 3)
        assert b"too many viewers" in s2.buf
        assert [v.display_id for v in env.registry.viewers()] == ["viewer:d1"]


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
        await settle(lambda: b"viewer:d1:p1" in s.buf)
        v = env.registry.get("viewer:d1")
        assert not v.framed and (v.cols, v.rows) == (90, 25) and v.profile.name == "linux"
        assert s.buf.startswith(b"ATTACH")
        chan.write(b"2")
        await settle(lambda: v.page == "p2")
        assert env.store.display_state("viewer:d1")["page"] == "p2"
        chan.write(b"\x1b[3~\x1b[1;5C\x1b[9;9Z")  # unknown sequences with digits are not keys
        chan.write(b"yz")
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
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        chan.change_terminal_size(132, 43)
        await settle(lambda: env.registry.get("viewer:d1").cols == 132)
        await settle(lambda: b"132x43" in s.buf)


async def test_pty_quit_restores_terminal(env):
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        chan.write(b"q")
        await asyncio.wait_for(s.closed.wait(), 3)
        assert b"\x1b[?25h" in s.buf and b"\x1b[?7h" in s.buf
    await settle(lambda: env.registry.get("viewer:d1") is None)


async def test_pty_ack_all(env):
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot

    env.store.publish("src", Snapshot(items=[Item("k", "t", Severity.CRIT)]))
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        chan.write(b"A")
        await settle(lambda: env.registry.get("viewer:d1").keys is not None and env.registry.get("viewer:d1").keys.overlay is not None)  # asks first, as on a display
        chan.write(b"\r")
        await settle(lambda: env.store.counts()["unacked"] == 0)





async def test_view_only_key_changes_nothing(env):
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot

    env.modes["d1"] = "off"
    env.store.publish("src", Snapshot(items=[Item("k", "t", Severity.CRIT)]))
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        page = v.page
        chan.write(b"2nAm")
        await asyncio.sleep(0.3)
        assert v.page == page and env.store.counts()["unacked"] == 1
        chan.write(b"q")  # quitting is not a key action
        await asyncio.wait_for(s.closed.wait(), 3)


async def test_navigate_key_changes_pages_but_cannot_ack(env):
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot

    env.modes["d1"] = "navigate"
    env.store.publish("src", Snapshot(items=[Item("k", "t", Severity.CRIT)]))
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        chan.write(b"2")
        await settle(lambda: v.page == "p2")
        chan.write(b"A")
        await asyncio.sleep(0.3)
        assert env.store.counts()["unacked"] == 1


async def test_mode_change_applies_to_open_session(env):
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot

    env.modes["d1"] = "off"
    env.store.publish("src", Snapshot(items=[Item("k", "t", Severity.CRIT)]))
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        chan.write(b"A")
        await asyncio.sleep(0.2)
        assert env.store.counts()["unacked"] == 1
        env.modes["d1"] = "operate"
        chan.write(b"A")
        await settle(lambda: env.registry.get("viewer:d1").keys is not None and env.registry.get("viewer:d1").keys.overlay is not None)  # asks first, as on a display
        chan.write(b"\r")
        await settle(lambda: env.store.counts()["unacked"] == 0)


def test_viewer_modes_from_db_default_view_only(tmp_path):
    import sqlite3
    from ttywall.settings.db import Database
    from ttywall.transport.sshd import viewer_modes

    path = str(tmp_path / "t.db")
    c = sqlite3.connect(path)
    c.executescript(
        "CREATE TABLE viewer_keys (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, "
        "public_key TEXT NOT NULL, created REAL NOT NULL);"
        "INSERT INTO viewer_keys (name, public_key, created) VALUES ('old', 'x', 0);"
        "PRAGMA user_version = 1;")
    c.commit()
    c.close()
    db = Database(path)  # migrates schema 1 -> 2: an existing key keeps working as view only
    assert viewer_modes(db) == {"old": "off"}
    db.execute("UPDATE viewer_keys SET keyboard='bogus'")
    assert viewer_modes(db) == {"old": "off"}


async def test_key_deleted_elsewhere_ends_the_attached_session(env):
    # the CLI deletes the row in another process: the server's watcher notices it and closes the pty session
    from ttywall.transport import sshd

    class Db:
        names = ["d1"]
        looks = 0

        def query(self, sql):
            Db.looks += 1
            return [{"name": n} for n in Db.names]

    assert sshd.close_removed_viewers(env.registry, Db()) == [] and Db.looks == 0  # no pty viewer: no database read
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        assert sshd.close_removed_viewers(env.registry, Db()) == []
        assert env.registry.get("viewer:d1") is not None
        Db.names = []
        assert sshd.close_removed_viewers(env.registry, Db()) == ["viewer:d1"]
        await settle(lambda: env.registry.get("viewer:d1") is None)
        await settle(lambda: chan.is_closing() or conn.is_closed(), 3.0)


# ---- the display key table and key session (#266) --------------------------------------------------------


async def test_previous_page_arrows_and_details(env):
    env.modes["d1"] = "navigate"
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        chan.write(b"n")
        await settle(lambda: v.page == "p2")
        chan.write(b"p")
        await settle(lambda: v.page == "p1")
        chan.write(b"\x1b[C")  # Right = next page, as on a display
        await settle(lambda: v.page == "p2")
        chan.write(b"\x1b[D")
        await settle(lambda: v.page == "p1")


async def test_help_overlay_opens_and_esc_closes_it(env):
    env.modes["d1"] = "navigate"
    async with await env.connect() as conn:
        chan, s = await pty(conn, size=(40, 8))
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        chan.write(b"?")
        await settle(lambda: v.keys is not None and v.keys.overlay is not None)
        await settle(lambda: v.last_grid is not None and (v.last_grid.cols, v.last_grid.rows) == (40, 8))
        await asyncio.sleep(0.3)
        text = "\n".join(v.last_grid.text_lines())
        assert "help" in text.lower() or "esc" in text.lower(), text  # the overlay is drawn on the 40x8 screen
        chan.write(b"n")  # an overlay takes the keys: the page does not change
        await asyncio.sleep(0.2)
        assert v.page == "p1"
        chan.write(b"\x1b")  # a lone ESC becomes Esc after a short wait
        await settle(lambda: v.keys.overlay is None)
        chan.write(b"q")
        await asyncio.wait_for(s.closed.wait(), 3)


async def test_mute_needs_operate(env):
    env.modes["d1"] = "navigate"
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        chan.write(b"m")
        await settle(lambda: v.keys is not None and v.keys.counts.get("ignored", 0) == 1)  # not in the navigate set
        env.modes["d1"] = "operate"
        chan.write(b"m")
        await settle(lambda: v.keys.cfg.mode == "operate" and v.keys.counts.get("accepted", 0) == 1)


async def test_off_has_no_key_session(env):
    env.modes["d1"] = "off"
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        assert env.registry.get("viewer:d1").keys is None
        chan.write(b"?n")
        await asyncio.sleep(0.2)
        assert env.registry.get("viewer:d1").keys is None


def test_key_parser_equals_client_table():
    import importlib.machinery
    import importlib.util
    from pathlib import Path

    from ttywall.core import keyboard

    path = Path(__file__).resolve().parents[2] / "client" / "ttywall-tty"
    loader = importlib.machinery.SourceFileLoader("ttywall_tty_client", str(path))
    spec = importlib.util.spec_from_loader("ttywall_tty_client", loader)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["ttywall_tty_client"] = mod
    loader.exec_module(mod)
    assert keyboard.KEY_SEQUENCES == mod.KEY_SEQUENCES
    data = b"a\x1b[A\x1b[1;2Cz\x1b[[E\x1bOP\x1b[3~ \t\r?\x1b[1\x1b[Z\x01\xc3"
    assert keyboard.KeyParser().feed(data) == mod.KeyParser().feed(data)
    import random
    rnd = random.Random(266)
    alphabet = b"\x1b[O~;0123456789ABCDHFPQRSZabcdEq \r\t\x7f\x01\xc3"
    for _ in range(300):  # random byte soups, fed in random chunks: the two parsers agree, timeouts included
        server, client = keyboard.KeyParser(), mod.KeyParser()
        blob = bytes(rnd.choice(alphabet) for _ in range(rnd.randint(1, 40)))
        i = 0
        while i < len(blob):
            n = rnd.randint(1, 6)
            assert server.feed(blob[i:i + n]) == client.feed(blob[i:i + n]), blob
            i += n
            if rnd.random() < 0.2:
                assert server.timeout() == client.timeout(), blob


# ---- custom, go-to and picture keys, Ctrl-C (#543, from #487) ---------------------------------------------


def _dashboard(env, **kw):
    from ttywall.core.dashboards import Dashboard
    from ttywall.core.keyboard import KeyBinding

    env.cfg.dashboards["dash"] = Dashboard("dash", ("p1", "p2", "p3"), keys={"x": KeyBinding("page", "p3")}, **kw)
    env.store.set_display_state("viewer:d1", dashboard="dash")


async def test_custom_key_of_the_dashboard_works_in_operate_and_not_in_view_only(env):
    _dashboard(env)
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        chan.write(b"x")
        await settle(lambda: v.page == "p3")
        env.modes["d1"] = "off"
        chan.write(b"1")
        await asyncio.sleep(0.2)
        chan.write(b"x")
        await asyncio.sleep(0.2)
        assert v.page == "p3"  # view only: neither a page key nor a custom key acts


async def test_goto_key_opens_the_list_and_a_digit_picks_a_page(env):
    _dashboard(env, goto_key="t")
    env.modes["d1"] = "navigate"
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        chan.write(b"t")  # the dashboard's own go-to key
        await settle(lambda: v.keys is not None and v.keys.overlay is not None)
        assert v.keys.overlay.kind == "goto"
        chan.write(b"2")
        await settle(lambda: v.page == "p2" and v.keys.overlay is None)
        chan.write(b"G")  # G always works
        await settle(lambda: v.keys.overlay is not None)


async def test_picture_keys_do_nothing_on_a_text_viewer(env):
    from ttywall.core import keyboard as K

    pic = [k for k in K.NAMES if K.resolve(k, K.PAGE, graphics=True) and not K.resolve(k, K.PAGE)
           and k not in ("q", "Q")]
    assert pic  # zoom, sweep and the like exist as picture keys
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        v = env.registry.get("viewer:d1")
        before = dict(env.store.display_state("viewer:d1"))
        for k in pic:
            chan.write(k.encode() if len(k) == 1 else b"")
        await asyncio.sleep(0.3)
        assert v.page == "p1" and v.keys.overlay is None and v.gfx_pump is None
        assert dict(env.store.display_state("viewer:d1")) == before


@pytest.mark.parametrize("mode", ["off", "navigate", "operate"])
async def test_ctrl_c_quits_in_every_mode(env, mode):
    env.modes["d1"] = mode
    async with await env.connect() as conn:
        chan, s = await pty(conn)
        await settle(lambda: env.registry.get("viewer:d1") is not None)
        chan.write(b"\x03")
        await asyncio.wait_for(s.closed.wait(), 3)
        await settle(lambda: env.registry.get("viewer:d1") is None)
