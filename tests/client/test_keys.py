"""Keyboard on the display (M14, docs/wire.md section 4): the client side. Parser, rate, wire behaviour, VT lock,
and the real server end to end over a pty."""

from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
import sys
import termios
import time

import pytest

from tests.client.harness import close_pty, drain, pty_pair, start_server, stop_server, until
from tests.client.test_e2e import Screen, stop

# every escape sequence a console or terminal emulator might produce for keys we do not name, and some we do
SEQS = [b"\x1b[A", b"\x1b[B", b"\x1b[C", b"\x1b[D", b"\x1bOA", b"\x1b[H", b"\x1b[F", b"\x1b[1~", b"\x1b[2~", b"\x1b[3~",
        b"\x1b[4~", b"\x1b[5~", b"\x1b[6~", b"\x1b[Z", b"\x1b[[A", b"\x1b[[B", b"\x1b[[E", b"\x1bOP", b"\x1bOQ",
        b"\x1b[11~", b"\x1b[15~", b"\x1b[17~", b"\x1b[24~", b"\x1b[1;2A", b"\x1b[1;5C", b"\x1b[200~", b"\x1b[201~",
        b"\x1b[<0;10;10M", b"\x1b[M !!", b"\x1b]0;title\x07", b"\x1bP1$r\x1b\\", b"\x1b[?1;2c", b"\x1b[0n",
        b"\x1b\x1b", b"\x1bx", b"\x1bA", b"\x1b[", b"\x1b[[", b"\x1bO", b"\x03", b"\x04", b"\x1a", b"\x1c", b"\x7f",
        b"\x08", b"\x00", b"\xc3\xa9", b"\xff\xfe", "\u2603".encode(), b"!@#$%^&*()", b"\x1b[200;300;400H"]


def test_parser_table(tt):
    p = tt.KeyParser()
    assert p.feed(b"\x1b[A\x1b[B\x1b[C\x1b[D") == ["up", "down", "right", "left"]
    assert p.feed(b"\x1bOA\x1bOD") == ["up", "left"]
    assert p.feed(b"\x1b[H\x1b[F\x1b[1~\x1b[4~\x1b[5~\x1b[6~") == ["home", "end", "home", "end", "pgup", "pgdn"]
    assert p.feed(b"\x1b[Z") == ["btab"]
    assert p.feed(b"\x1b[1;2A\x1b[1;2B\x1b[1;2C\x1b[1;2D") == ["sup", "sdown", "sright", "sleft"]  # xterm
    assert p.feed(b"\x1b[a\x1b[b\x1b[c\x1b[d") == ["sup", "sdown", "sright", "sleft"]  # rxvt
    assert p.feed(b"\x1b[1;5A\x1b[1;3C") == []  # Ctrl / Alt arrows: not in the set
    assert p.feed(b"\x1b[[A\x1bOP\x1b[11~") == ["f1", "f1", "f1"]
    assert p.feed(b"\x1b[[E\x1b[15~") == ["f5", "f5"]
    # F2-F4, F6-F12 (custom keys, #155): Linux console and xterm
    assert p.feed(b"\x1b[[B\x1bOQ\x1b[12~\x1b[[C\x1bOR\x1b[13~\x1b[[D\x1bOS\x1b[14~") == ["f2"] * 3 + ["f3"] * 3 + ["f4"] * 3
    assert p.feed(b"\x1b[17~\x1b[18~\x1b[19~\x1b[20~\x1b[21~\x1b[23~\x1b[24~") == [f"f{n}" for n in (6, 7, 8, 9, 10, 11, 12)]
    assert p.feed(b"\r\n\t ") == ["enter", "enter", "tab", "space"]
    assert p.feed(b"aZ09?") == ["a", "Z", "0", "9", "?"]
    assert p.feed(b"!\x00\x7f\xff~") == []  # not in the table


def test_radar_keys_are_names(tt):
    """Zoom and page keys of a graphics radar page reach the server as themselves (docs/wire.md 4.2)."""
    p = tt.KeyParser()
    assert p.feed(b"+-=<>0s") == ["+", "-", "=", "<", ">", "0", "s"]
    assert {"+", "-", "=", "<", ">"} <= tt.KEY_NAMES


def test_lone_esc_resolves_after_the_wait_and_a_sequence_does_not(tt):
    p = tt.KeyParser()
    assert p.feed(b"\x1b") == [] and p.pending
    assert p.timeout() == ["esc"] and not p.pending
    assert p.feed(b"\x1b[") == [] and p.pending
    assert p.timeout() == []  # an unfinished sequence is dropped, not an Esc
    assert p.feed(b"\x1b[A") == ["up"]
    assert tt.ESC_WAIT == 0.05


def test_split_reads_give_the_same_keys(tt):
    data = b"\x1b[A\x1b[[Ax\x1b[1;5Cq\x1b[Zr"
    whole = tt.KeyParser().feed(data)
    p = tt.KeyParser()
    parts = []
    for b in data:
        parts += p.feed(bytes([b]))
    assert parts == whole == ["up", "f1", "x", "q", "btab", "r"]


def test_unknown_sequences_are_swallowed_to_their_final_byte(tt):
    p = tt.KeyParser()
    assert p.feed(b"\x1b[1;5Ca\x1b[200~b\x1bOZc\x1bx d") == ["a", "b", "c", "space", "d"]  # Alt-x is dropped whole


def test_an_esc_inside_an_unfinished_sequence_starts_a_new_one(tt):
    """The tail of a broken sequence is never read as printable keys: "ESC [ 1 ESC [ A" is one Up, not "A"."""
    known = {b"\x1b[A": "up", b"\x1b[6~": "pgdn", b"\x1bOP": "f1", b"\x1b[Z": "btab", b"\x1b[[E": "f5"}
    for broken in (b"\x1b[", b"\x1b[1", b"\x1b[1;", b"\x1bO", b"\x1b[[", b"\x1b[?25"):
        for seq, name in known.items():
            p = tt.KeyParser()
            assert p.feed(broken + seq) == [name], (broken, seq)
            p = tt.KeyParser()  # the same, split across reads
            assert p.feed(broken) + p.feed(seq[:1]) + p.feed(seq[1:]) == [name], (broken, seq)


def test_every_sequence_in_the_list_yields_at_most_its_own_name(tt):
    for s in SEQS:
        if not s.startswith(b"\x1b") or s in (b"\x1b]0;title\x07", b"\x1bP1$r\x1b\\", b"\x1b[M !!"):
            continue  # terminal answers (OSC, DCS, X10 mouse) are not keyboard input
        p = tt.KeyParser()
        got = p.feed(s) + p.timeout()
        assert len(got) <= 1 or got == ["esc", "esc"], (s, got)


def test_ctrl_c_is_a_key_only_in_a_window(tt):
    assert tt.KeyParser().feed(b"\x03") == []
    assert tt.KeyParser(ctrl_c=True).feed(b"a\x03") == ["a", "\x03"]


@pytest.mark.parametrize("seed", range(8))
def test_fuzz_random_bytes_and_sequences_only_yield_table_names(tt, seed):
    rnd = random.Random(seed)
    p = tt.KeyParser()
    names = set()
    for _ in range(3000):
        r = rnd.random()
        if r < 0.4:
            chunk = rnd.choice(SEQS)
        elif r < 0.5:
            chunk = b"".join(rnd.choice(SEQS) for _ in range(rnd.randint(2, 5)))
        else:
            chunk = bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 40)))
        if rnd.random() < 0.3 and len(chunk) > 1:  # split anywhere: the reads of a real tty
            cut = rnd.randrange(1, len(chunk))
            names.update(p.feed(chunk[:cut]))
            names.update(p.feed(chunk[cut:]))
        else:
            names.update(p.feed(chunk))
        if rnd.random() < 0.2:
            names.update(p.timeout())
    assert names <= tt.KEY_NAMES
    assert not p.pending or p.timeout() in ([], ["esc"])


def test_fuzz_all_two_and_three_byte_inputs(tt):
    p = tt.KeyParser()
    for a in range(256):
        for b in range(0, 256, 3):
            for n in p.feed(bytes([a, b])) + p.timeout():
                assert n in tt.KEY_NAMES


def test_bucket_allows_20_a_second(tt):
    t = [0.0]
    b = tt.KeyBucket(20.0, lambda: t[0])
    assert sum(b.take() for _ in range(100)) == 20
    t[0] += 1.0
    assert sum(b.take() for _ in range(100)) == 20
    t[0] += 0.05
    assert b.take() and not b.take()


# ---- the client on the wire --------------------------------------------------------------------------------------


class FakeTty:
    owned = True
    path = "/dev/tty1"
    in_fd = 99
    fd = 7

    def __init__(self):
        self.out = b""
        self.screens = []
        self.flows = 0

    def size(self):
        return 100, 30

    async def write(self, data):
        self.out += data

    def read_input(self):
        return b""

    def drain_input(self):
        pass

    def set_screen(self, on):
        self.screens.append(on)
        return "black"

    def flow_on(self):
        self.flows += 1

    def close(self):
        pass


def mk_client(tt, tmp_path, tty=None, clock=None, **settings):
    s = tt.Settings(server="https://127.0.0.1:1", state_dir=str(tmp_path), **settings)
    c = tt.Client(s, tty or FakeTty(), probes=False, clock=clock or time.monotonic, graphics=lambda: (None, ""))
    sent = []

    async def send(frame):
        sent.append(frame)

    c._send = send
    c._ws = object()
    c.connected = True
    return c, sent


def keys_on_wire(sent):
    return [json.loads(f[1:])["k"] for f in sent if f[:1] == b"K"]


async def settle():
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_hello_lists_keys_capability(tt, tmp_path):
    c, _ = mk_client(tt, tmp_path)
    h = json.loads(c.hello()[1:])
    assert "keys" in h["caps"]
    c2, _ = mk_client(tt, tmp_path, keys=False)
    assert "keys" not in json.loads(c2.hello()[1:])["caps"]
    c3, _ = mk_client(tt, tmp_path, tty=type("T", (FakeTty,), {"in_fd": None})())
    assert "keys" not in json.loads(c3.hello()[1:])["caps"]


async def test_a_client_that_was_not_asked_sends_nothing(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    c.on_input(b"abc\x1b[C \r")
    await settle()
    assert keys_on_wire(sent) == []  # an old server, or mode off: silence


async def test_only_requested_names_are_sent(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    await c.handle_control(json.dumps({"keys": {"send": ["right", "left", "1", "?", "bogus", 7, "a" * 99]}}).encode())
    assert c.keys_send == {"right", "left", "1", "?"}
    c.on_input(b"\x1b[C\x1b[D1?amz\x1b[A")  # a, m, z and up are not on the list: navigate does not carry a or m
    await settle()
    assert keys_on_wire(sent) == ["right", "left", "1", "?"]
    for f in sent:
        assert len(f) <= 1 + 64 and f[:1] == b"K"


async def test_any_key_is_sent_only_while_the_server_asked(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    await c.handle_control(json.dumps({"keys": {"send": ["right"]}}).encode())
    c.on_input(b"z")
    await settle()
    assert keys_on_wire(sent) == []  # no "any" asked: silence, as with an old server
    await c.handle_control(json.dumps({"keys": {"send": ["right"], "any": True}}).encode())
    c.on_input(b"z")  # not in the list, still a key
    c.on_input(b"\x1b[C")  # in the list: sent by name, not twice
    await settle()
    assert keys_on_wire(sent) == ["any", "right"]
    await c.handle_control(json.dumps({"keys": {"send": ["right"]}}).encode())  # a frame without "any" switches it off
    c.on_input(b"z")
    await settle()
    assert keys_on_wire(sent) == ["any", "right"]


async def test_any_key_waits_for_an_unfinished_sequence(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    await c.handle_control(json.dumps({"keys": {"send": ["right", "esc"], "any": True}}).encode())
    c.on_input(b"\x1b")  # the start of Right, split over two reads: no "any" yet
    c.on_input(b"[C")
    await settle()
    assert keys_on_wire(sent) == ["right"]  # reported once, by name
    c.on_input(b"\x1b")  # a lone Esc in the list: sent by name after the wait, no "any"
    c._esc_due()
    await settle()
    assert keys_on_wire(sent) == ["right", "esc"]
    await c.handle_control(json.dumps({"keys": {"send": ["right"], "any": True}}).encode())
    c.on_input(b"\x1b")  # a lone Esc not in the list: "any" after the wait
    c._esc_due()
    await settle()
    assert keys_on_wire(sent) == ["right", "esc", "any"]


async def test_empty_list_switches_keys_off_and_reconnect_starts_off(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    await c.handle_control(b'{"keys": {"send": ["right"]}}')
    await c.handle_control(b'{"keys": {"send": []}}')
    c.on_input(b"\x1b[C")
    await settle()
    assert keys_on_wire(sent) == []
    await c.handle_control(b'{"keys": {"send": ["right"]}}')
    assert c.keys_send
    c.keys_send = frozenset()  # what run_session does at the start and end of a stream
    c.on_input(b"\x1b[C")
    await settle()
    assert keys_on_wire(sent) == []


async def test_nothing_is_sent_while_no_stream(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    await c.handle_control(b'{"keys": {"send": ["right"]}}')
    c.connected = False  # pairing, DISCONNECTED
    c.on_input(b"\x1b[C")
    c._ws = None
    c.connected = True
    c.on_input(b"\x1b[C")
    await settle()
    assert keys_on_wire(sent) == []


async def test_held_key_is_limited_to_20_a_second_and_never_blocks(tt, tmp_path):
    t = [100.0]
    c, sent = mk_client(tt, tmp_path, clock=lambda: t[0])
    await c.handle_control(b'{"keys": {"send": ["down"]}}')
    for _ in range(30 * 100):  # 30 s of auto-repeat at 100 a second
        c.on_input(b"\x1b[B")
        t[0] += 0.01
        if _ % 100 == 0:
            await settle()
    await settle()
    n = len(keys_on_wire(sent))
    assert n <= 20 * 30 + 20 and n >= 20 * 30 - 25
    assert c.keys_dropped > 2000


async def test_lone_esc_is_sent_after_50_ms(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    await c.handle_control(b'{"keys": {"send": ["esc", "up"]}}')
    c.on_input(b"\x1b")
    await settle()
    assert keys_on_wire(sent) == []
    await asyncio.sleep(0.12)
    assert keys_on_wire(sent) == ["esc"]
    c.on_input(b"\x1b[A")
    await asyncio.sleep(0.12)
    assert keys_on_wire(sent) == ["esc", "up"]


async def test_input_while_the_screen_is_off_reapplies_the_blank(tt, tmp_path):
    tty = FakeTty()
    c, sent = mk_client(tt, tmp_path, tty=tty)
    await c.handle_control(b'{"keys": {"send": ["right"]}}')
    c.screen_on = False
    c.on_input(b"\x1b[C")
    await settle()
    assert tty.screens == [False]  # the console unblanked on the key: dark again at once
    assert keys_on_wire(sent) == ["right"]  # and the key still goes to the server (it wakes the screen)


async def test_heartbeat_restarts_console_output(tt, tmp_path):
    tty = FakeTty()
    c, _ = mk_client(tt, tmp_path, tty=tty)
    await c._on_frame(b"H", b"")
    await c._on_frame(b"H", b"")
    assert tty.flows == 2


def test_flow_on_calls_tcflow_on_the_owned_tty(tt, monkeypatch):
    calls = []
    monkeypatch.setattr(tt.termios, "tcflow", lambda fd, how: calls.append((fd, how)))
    master, slave, path = pty_pair()
    try:
        t = tt.Tty(path, "black")
        t.flow_on()
        assert calls == [(t.fd, tt.termios.TCOOFF), (t.fd, tt.termios.TCOON)]
        t.close()
    finally:
        close_pty(master, slave)


@pytest.mark.parametrize("how", ["tcooff", "key"])
async def test_a_write_to_stopped_output_restarts_it(tt, monkeypatch, how):
    """#748: a write that waits on stopped output holds up the session loop, so it restarts the output itself.
    A stop by a key (Ctrl-S here, Scroll Lock on a console) is not undone by TCOON alone."""
    monkeypatch.setattr(tt, "FLOW_RETRY", 0.05)
    master, slave, path = pty_pair()
    try:
        t = tt.Tty(path, "black")
        if how == "tcooff":
            termios.tcflow(t.fd, termios.TCOOFF)
        else:
            attr = termios.tcgetattr(t.fd)
            attr[0] |= termios.IXON
            termios.tcsetattr(t.fd, termios.TCSANOW, attr)
            os.write(master, b"\x13")
            await asyncio.sleep(0.1)
        with pytest.raises(BlockingIOError):
            os.write(t.fd, b"x")  # really stopped
        await asyncio.wait_for(t.write(b"x" * 100_000), 10)  # more than the pty takes while stopped
        t.close()
    finally:
        close_pty(master, slave)


async def test_terminal_window_q_and_ctrl_c_quit_and_are_never_sent(tt, tmp_path):
    tty = FakeTty()
    tty.owned = False
    c, sent = mk_client(tt, tmp_path, tty=tty)
    await c.handle_control(b'{"keys": {"send": ["q", "right"]}}')
    c.on_input(b"\x1b[C")
    await settle()
    assert keys_on_wire(sent) == ["right"]
    c.on_input(b"q")
    await settle()
    assert c.stop.is_set() and keys_on_wire(sent) == ["right"]
    c2, sent2 = mk_client(tt, tmp_path, tty=tty)
    c2.on_input(b"\x03")
    await settle()
    assert c2.stop.is_set()


async def test_on_a_console_q_is_just_a_key(tt, tmp_path):
    c, sent = mk_client(tt, tmp_path)
    await c.handle_control(b'{"keys": {"send": ["q"]}}')
    c.on_input(b"q\x03")
    await settle()
    assert keys_on_wire(sent) == ["q"] and not c.stop.is_set()


# ---- VT lock ---------------------------------------------------------------------------------------------------


class FakeVtIoctl:
    def __init__(self):
        self.calls = []

    def __call__(self, fd, req, arg=0):
        self.calls.append((req, arg))
        return 0


async def test_vt_lock_process_mode_and_refusal(tt, tmp_path):
    io = FakeVtIoctl()
    vt = tt.Vt(5, "tty1", ioctl=io)
    released = []
    vt.watch(asyncio.get_running_loop(), lambda: released.append(1), lambda: None)
    try:
        assert io.calls[0][0] == tt.VT_SETMODE
        mode = tt.VT_MODE.unpack(io.calls[0][1])
        assert mode[0] == tt.VT_PROCESS
        vt.refuse = True
        import signal

        os.kill(os.getpid(), signal.SIGUSR1)
        await asyncio.sleep(0.05)
        assert (tt.VT_RELDISP, 0) in io.calls and (tt.VT_RELDISP, 1) not in io.calls
        assert released == []  # a refused switch leaves graphics alone
        vt.refuse = False  # lock_vt = no: the old behaviour (allow, after going back to text)
        os.kill(os.getpid(), signal.SIGUSR1)
        await asyncio.sleep(0.05)
        assert (tt.VT_RELDISP, 1) in io.calls and released == [1]
    finally:
        vt.unwatch()


async def test_client_vt_lock_uses_the_graphics_vt_when_there_is_one(tt, tmp_path):
    c, _ = mk_client(tt, tmp_path)

    class G:
        class vt:
            watching = True
            refuse = False

    c.gfx = G()
    c.s.lock_vt = True
    c.setup_vt_lock()
    assert G.vt.refuse is True and c.vt_lock is G.vt
    c.vt_lock = None
    c2, _ = mk_client(tt, tmp_path, lock_vt=False)
    c2.gfx = G()
    G.vt.refuse = False
    c2.setup_vt_lock()
    assert G.vt.refuse is False and c2.vt_lock is None


async def test_client_takes_its_own_vt_in_process_mode(tt, tmp_path, monkeypatch):
    io = FakeVtIoctl()
    real = tt.Vt
    monkeypatch.setattr(tt, "Vt", lambda fd, name: real(fd, name, ioctl=io))
    c, _ = mk_client(tt, tmp_path, lock_vt=True)
    c.setup_vt_lock()
    try:
        assert c.vt_lock is not None and c.vt_lock.refuse
        assert any(req == tt.VT_SETMODE and tt.VT_MODE.unpack(arg)[0] == tt.VT_PROCESS for req, arg in io.calls)
    finally:
        c.close_vt_lock()
    assert tt.VT_MODE.unpack(io.calls[-1][1])[0] == tt.VT_AUTO  # given back on exit


async def test_the_lock_survives_graphics_closing_mid_run(tt, tmp_path, monkeypatch):
    """The lock lived in the picture's VT_PROCESS mode; when graphics closes (framebuffer error) the client takes
    the VT again on its own, so switching stays refused."""
    io = FakeVtIoctl()
    real = tt.Vt
    monkeypatch.setattr(tt, "Vt", lambda fd, name: real(fd, name, ioctl=io))
    c, _ = mk_client(tt, tmp_path, lock_vt=True)
    shared = real(c.tty.fd, "tty1", ioctl=FakeVtIoctl())
    closed = []

    class G:
        vt = shared

        def close(self):
            closed.append(1)
            shared.unwatch()

    shared.watch(asyncio.get_running_loop(), lambda: None, lambda: None)
    c.gfx = G()
    c.setup_vt_lock()
    assert c.vt_lock is shared and shared.refuse
    c.close_graphics()
    try:
        assert closed == [1] and c.gfx is None
        assert c.vt_lock is not None and c.vt_lock is not shared and c.vt_lock.refuse and c.vt_lock.watching
    finally:
        c.close_vt_lock()
    assert not shared.watching


def test_settings_keys_and_lock_vt(tt, tmp_path):
    conf = tmp_path / "c.conf"
    conf.write_text("server = https://192.0.2.10:8443\nkeys = no\nlock_vt = no\n")
    s, a = tt.load_settings(["--config", str(conf)])
    assert s.keys is False and s.lock_vt is False
    s, a = tt.load_settings(["--config", str(tmp_path / "none"), "--server", "https://192.0.2.10:8443", "--no-keys"])
    assert s.keys is False and s.lock_vt is None  # not set: the server decides (#272)
    s, a = tt.load_settings(["--config", str(tmp_path / "none"), "--server", "https://192.0.2.10:8443"])
    assert s.keys is True


# ---- a real server, a real pty ------------------------------------------------------------------------------------

CONFIG = {
    "plugins": [{"id": "clock", "type": "clock"}],
    "pages": {"one": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
              "two": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "clock.clock", "at": [0, 0, 12, 12]}]}},
    "dashboards": {"main": {"pages": ["one", "two"], "every": 0}},
    "displays": {"desk-1": {"dashboard": "main"}, "desk-2": {"dashboard": "main", "keyboard": {"mode": "off"}},
                 "desk-3": {"dashboard": "main", "keyboard": {"mode": "operate"}}},
}


@pytest.fixture
async def srv(tmp_path, monkeypatch):
    s = await start_server(tmp_path, monkeypatch, CONFIG)
    yield s
    await stop_server(s)


@pytest.fixture
async def term(tmp_path):
    master, slave, path = pty_pair(40, 120)
    yield Screen(master), master, path, str(tmp_path / "state")
    close_pty(master, slave)


def record_k(client):
    wire = []
    orig = client._send

    async def spy(frame):
        if frame[:1] == b"K":
            wire.append(json.loads(frame[1:])["k"])
        await orig(frame)

    client._send = spy
    return wire


async def test_navigate_over_the_real_wire(srv, term, tt):
    screen, master, tty, state = term
    client, task = await srv.pair("desk-1", tty, tt, state, pin=await srv.pin())
    wire = record_k(client)
    client.start_keys()
    watcher = asyncio.ensure_future(watch_page(srv))
    try:
        await until(lambda: client.connected and client.keys_send, 15, "keys asked for")
        assert "a" not in client.keys_send and "m" not in client.keys_send and "right" in client.keys_send
        os.write(master, b"\x1b[C")
        t0 = time.monotonic()
        await until(lambda: srv_page(srv) == "two", 5, "page two")
        assert time.monotonic() - t0 < 0.5
        os.write(master, b"am\x1b[D")  # a and m are not sent: the client never lets them leave
        await until(lambda: srv_page(srv) == "one", 5, "page one")
        assert wire == ["right", "left"]
        code, doc = await srv.api("GET", "displays")
        row = next(d for d in doc["displays"] if d["id"] == "desk-1")
        assert row["keyboard"]["capable"] is True and row["keyboard"]["last_key"]
    finally:
        watcher.cancel()
        client.stop_keys()
        await stop(client, task)


_PAGE = {}


def srv_page(srv, did="desk-1"):
    """The page the server shows this display, as the web interface's text mirror reports it (sync poll)."""
    return _PAGE.get(did)


async def watch_page(srv, did="desk-1"):
    while True:
        _, doc = await srv.api("GET", f"displays/{did}/screen")
        if isinstance(doc, dict):
            _PAGE[did] = doc.get("page")
        await asyncio.sleep(0.05)


async def test_operate_acknowledges_with_the_audit_actor(srv, term, tt):
    screen, master, tty, state = term
    client, task = await srv.pair("desk-3", tty, tt, state, pin=await srv.pin())
    wire = record_k(client)
    client.start_keys()
    try:
        await until(lambda: client.connected and "a" in client.keys_send, 15, "operate list")
        assert {"a", "A", "m", "b"} <= client.keys_send
        os.write(master, b"m")
        await until(lambda: wire == ["m"], 5, "m sent")
        code, doc = await srv.api("GET", "audit")
        assert any(e["actor"] == "display desk-3 keyboard" and e["action"] == "mute" for e in doc["audit"])
    finally:
        client.stop_keys()
        await stop(client, task)


async def test_mode_off_means_no_k_frame_leaves_the_client(srv, term, tt):
    screen, master, tty, state = term
    client, task = await srv.pair("desk-2", tty, tt, state, pin=await srv.pin())
    wire = record_k(client)
    client.start_keys()
    try:
        await until(lambda: client.connected, 15, "connected")
        await asyncio.sleep(1.0)
        assert client.keys_send == frozenset()
        os.write(master, b"\x1b[C1?aqr \r\x1b[B")
        await asyncio.sleep(0.8)
        assert wire == []
    finally:
        client.stop_keys()
        await stop(client, task)


async def test_mode_change_applies_to_the_live_session(srv, term, tt):
    screen, master, tty, state = term
    client, task = await srv.pair("wall-x", tty, tt, state, pin=await srv.pin())
    client.start_keys()
    try:
        await until(lambda: client.connected and client.keys_send, 15, "keys")
        assert "a" not in client.keys_send
        st, _ = await srv.api("PUT", "displays/wall-x/assignment", {"keyboard": {"mode": "operate"}})
        assert st == 200
        await until(lambda: "a" in client.keys_send, 8, "operate list at once")
        st, _ = await srv.api("PUT", "displays/wall-x/assignment", {"keyboard": {"mode": "off"}})
        await until(lambda: not client.keys_send, 8, "off")
    finally:
        client.stop_keys()
        await stop(client, task)


async def test_garbage_k_frame_closes_with_4400_but_unrequested_keys_do_not(srv, term, tt):
    screen, master, tty, state = term
    client, task = await srv.pair("desk-1", tty, tt, state, pin=await srv.pin())
    try:
        await until(lambda: client.connected and client.keys_send, 15, "keys")
        await client._send(tt.encode_json("K", {"k": "z"}))  # well formed, not asked for: ignored
        await asyncio.sleep(0.5)
        assert client.connected
        n = client.connections
        await client._send(tt.encode_frame("K", b"not json"))
        await until(lambda: client.connections > n or not client.connected, 5, "closed by the server")
        assert "4400" in client.last_error or client.connections > n
    finally:
        await stop(client, task)


async def test_view_keys_work_q_quits_and_the_terminal_is_restored(srv, tmp_path, tt):
    """``ttywall-tty --view`` in a real pty: keys reach the server, q ends it, echo and line mode are back."""
    st, doc = await srv.api("POST", "displays", {"name": "view-1"})
    assert st == 201, doc
    key, pin = doc["api_key"], await srv.pin()
    state = str(tmp_path / "vstate")
    client = tt.__file__
    r = subprocess.run([sys.executable, client, "--store-key", "-", "--state-dir", state, "--pin", pin],
                       input=key.encode(), capture_output=True, timeout=20)
    assert r.returncode == 0, r.stderr
    import termios

    master, slave, path = pty_pair(30, 100)
    before = termios.tcgetattr(slave)
    assert before[3] & termios.ECHO and before[3] & termios.ICANON
    proc = subprocess.Popen([sys.executable, client, "--view", "--server", srv.url, "--pin", pin, "--state-dir", state],
                            stdin=slave, stdout=slave, stderr=subprocess.PIPE)
    watcher = asyncio.ensure_future(watch_page(srv, "view-1"))
    try:
        await until(lambda: _PAGE.get("view-1") == "one" and not termios.tcgetattr(slave)[3] & termios.ICANON, 20,
                    "view connected, terminal in key mode")
        during = termios.tcgetattr(slave)
        assert not during[3] & termios.ECHO and during[3] & termios.ISIG  # no echo, Ctrl-C still works
        await asyncio.sleep(0.5)  # the server has asked for keys by now
        os.write(master, b"\x1b[C")
        await until(lambda: _PAGE.get("view-1") == "two", 8, "right arrow changed the page")
        os.write(master, b"q")
        await asyncio.get_running_loop().run_in_executor(None, lambda: proc.wait(10))
        assert proc.returncode == 0
        assert termios.tcgetattr(slave) == before  # the terminal is as it was
    finally:
        watcher.cancel()
        if proc.poll() is None:
            proc.kill()
        proc.stderr.close()
        close_pty(master, slave)


async def test_view_ctrl_c_also_restores_the_terminal_and_no_keys_is_passive(srv, tmp_path, tt):
    st, doc = await srv.api("POST", "displays", {"name": "view-2"})
    key, pin = doc["api_key"], await srv.pin()
    state = str(tmp_path / "vstate2")
    client = tt.__file__
    subprocess.run([sys.executable, client, "--store-key", "-", "--state-dir", state, "--pin", pin], input=key.encode(),
                   capture_output=True, timeout=20, check=True)
    import termios

    for flags, quits_on_q in (([], True), (["--no-keys"], False)):
        master, slave, path = pty_pair(30, 100)
        before = termios.tcgetattr(slave)
        proc = subprocess.Popen([sys.executable, client, "--view", "--server", srv.url, "--pin", pin,
                                 "--state-dir", state, *flags], stdin=slave, stdout=slave, stderr=subprocess.DEVNULL,
                                 preexec_fn=lambda: (os.setsid(), __import__("fcntl").ioctl(0, termios.TIOCSCTTY, 0)))
        try:
            await asyncio.sleep(2.0)
            if quits_on_q:
                assert not termios.tcgetattr(slave)[3] & termios.ECHO
                os.write(master, b"\x03")
            else:
                assert termios.tcgetattr(slave) == before  # passive: the terminal is not touched
                os.write(master, b"q")
                await asyncio.sleep(0.5)
                assert proc.poll() is None  # q does nothing without keys
                os.write(master, b"\x03")  # the terminal's own SIGINT
            await asyncio.get_running_loop().run_in_executor(None, lambda: proc.wait(10))
            assert termios.tcgetattr(slave) == before
        finally:
            if proc.poll() is None:
                proc.kill()
            close_pty(master, slave)


async def test_old_client_without_the_keys_capability_is_never_asked(srv, term, tt):
    """A client built before M14 lists no ``keys`` cap (here: keys switched off in the client): the server of M14 sends
    no ``C {"keys"}`` to it, the display works as before and the Displays page says it cannot send keys."""
    screen, master, tty, state = term
    await srv.api("POST", "pairing/window", {"open": True})
    s = tt.Settings(server=srv.url, pin=await srv.pin(), tty=tty, blank_method="black", state_dir=state, term="linux",
                    keys=False)
    client = tt.Client(s, tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3)
    seen = []
    orig = client.handle_control

    async def spy(payload):
        seen.append(json.loads(payload))
        await orig(payload)

    client.handle_control = spy
    task = asyncio.ensure_future(client.run())
    try:
        for _ in range(100):
            _, doc = await srv.api("GET", "pairing/requests")
            if doc["requests"]:
                await srv.api("POST", f"pairing/requests/{doc['requests'][0]['id']}/approve", {"name": "desk-1"})
                break
            await asyncio.sleep(0.1)
        await until(lambda: client.connected, 15, "connected")
        await asyncio.sleep(1.0)
        assert seen and not any("keys" in m for m in seen)
        _, doc = await srv.api("GET", "displays")
        row = next(d for d in doc["displays"] if d["id"] == "desk-1")
        assert row["keyboard"]["capable"] is False and row["keyboard"]["client_known"] is True
    finally:
        await stop(client, task)


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
async def test_view_terminal_is_restored_on_a_signal(srv, tmp_path, tt, sig):
    """Every way out puts the terminal back: SIGTERM (systemd, kill) and SIGHUP (the window closed) included."""
    import signal
    import termios

    st, doc = await srv.api("POST", "displays", {"name": f"view-{sig.lower()}"})
    key, pin = doc["api_key"], await srv.pin()
    state = str(tmp_path / "vsig")
    client = tt.__file__
    subprocess.run([sys.executable, client, "--store-key", "-", "--state-dir", state, "--pin", pin], input=key.encode(),
                   capture_output=True, timeout=20, check=True)
    master, slave, path = pty_pair(30, 100)
    before = termios.tcgetattr(slave)
    proc = subprocess.Popen([sys.executable, client, "--view", "--server", srv.url, "--pin", pin, "--state-dir", state],
                            stdin=slave, stdout=slave, stderr=subprocess.DEVNULL)
    try:
        await until(lambda: not termios.tcgetattr(slave)[3] & termios.ECHO, 20, "terminal in key mode")
        await asyncio.sleep(0.5)
        proc.send_signal(getattr(signal, sig))
        await asyncio.get_running_loop().run_in_executor(None, lambda: proc.wait(10))
        assert termios.tcgetattr(slave) == before
    finally:
        if proc.poll() is None:
            proc.kill()
        close_pty(master, slave)


async def test_server_vt_lock_applies_live_and_conf_wins(tt, tmp_path, monkeypatch):
    """#272: C {"vt_lock"} takes and gives back the VT live; lock_vt in client.conf wins; old clients ignore it."""
    io = FakeVtIoctl()
    real = tt.Vt
    monkeypatch.setattr(tt, "Vt", lambda fd, name: real(fd, name, ioctl=io))
    c, _ = mk_client(tt, tmp_path)
    assert "vtlock" in json.loads(c.hello()[1:])["caps"]
    c.setup_vt_lock()
    assert c.vt_lock is None  # default: switching allowed
    await c.handle_control(b'{"vt_lock": true}')
    try:
        assert c.vt_lock is not None and c.vt_lock.refuse and c.status()["vt_lock"] is True
        await c.handle_control(b'{"vt_lock": false}')
        assert c.vt_lock is None and tt.VT_MODE.unpack(io.calls[-1][1])[0] == tt.VT_AUTO
        assert c.status()["vt_lock"] is False and "vt_lock_local" not in c.status()
    finally:
        c.close_vt_lock()
    c2, _ = mk_client(tt, tmp_path, lock_vt=False)
    await c2.handle_control(b'{"vt_lock": true}')
    assert c2.vt_lock is None and c2.status()["vt_lock_local"] is True
    await c.handle_control(b'{"vt_lock": "yes"}')  # junk is ignored
    assert c.vt_lock is None or c.close_vt_lock() is None


async def test_unlocking_keeps_the_graphics_vt_process_mode(tt, tmp_path):
    c, _ = mk_client(tt, tmp_path)

    class G:
        class vt:
            watching = True
            refuse = False

        def close(self):
            pass

    c.gfx = G()
    await c.handle_control(b'{"vt_lock": true}')
    assert G.vt.refuse is True and c.vt_lock is G.vt
    await c.handle_control(b'{"vt_lock": false}')
    assert G.vt.refuse is False and c.vt_lock is None and G.vt.watching is True


async def test_status_reports_network_checks_when_probes_are_on(tt, tmp_path, monkeypatch):
    """#310: S carries net {clock, gateway, dns, link} from a thread, refreshed rarely; None checks are left out."""
    monkeypatch.setattr(tt, "net_checks", lambda host: {"clock": True, "gateway": None, "dns": False})
    monkeypatch.setattr(tt, "link_state", lambda *a: "eth0 up, ethernet 1000 Mb/s")
    # not the machine's own: a real chronyd may run where the tests do (#543)
    monkeypatch.setattr(tt, "time_service", lambda: {"source": "chrony", "synced_ago": 8, "offset_ms": -0.4})
    c, _ = mk_client(tt, tmp_path)
    c._probes = True
    assert "net" not in c.status()  # first call starts the check
    await c._net_report_fut
    assert c.status()["net"] == {"clock": True, "dns": False, "link": "eth0 up, ethernet 1000 Mb/s",
                                 "clock_source": "chrony", "clock_synced_ago": 8, "clock_offset_ms": -0.4}
    assert c._net_report_fut is None  # the next check waits NET_REPORT_EVERY
