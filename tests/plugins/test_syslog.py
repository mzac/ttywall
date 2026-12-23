"""Source ``syslog``: fake senders on loopback, ephemeral ports; synthetic lines only."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import socket
import threading
import time

import pytest

import ttywall.plugins._syslog as sl
from ttywall.core.scheduler import Scheduler
from ttywall.core.state import Item, Snapshot, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import Severity
from ttywall.plugins.base import load_registry, validate_options
from ttywall.plugins.syslog import (RateWidget, SendersWidget, SyslogPlugin, TailWidget, TopWidget, seconds)
from ttywall.plugins._common import ProblemsWidget
from ttywall.render.term import XTERM

from harness import T0, Harness, check_golden, render, view_of

MARKER = "zz-marker-4711"


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def config(**extra):
    return {"allow": ["127.0.0.1"], "udp_port": free_port(socket.SOCK_DGRAM), "tcp_port": free_port(), "updates": 5,
            **extra}


def parse(line: str | bytes, redact=None):
    data = line.encode() if isinstance(line, str) else line
    return sl.parse(data, "192.0.2.9", redact or sl.Redactor(()))


# ---- parser -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line,severity,facility,host,app,message", [
    ("<34>1 2026-01-02T03:04:05.003Z host1 su 123 ID47 - \ufeffsu root failed", 2, 4, "host1", "su", "su root failed"),
    ('<165>1 2026-01-02T03:04:05Z host1 evnt - ID47 [a@32473 iut="3" x="\\]"] an event', 5, 20, "host1", "evnt",
     'an event [a@32473 iut="3" x="\\]"]'),
    ("<13>1 - - - - - - hello", 5, 1, "192.0.2.9", "", "hello"),
    ("<34>Oct 11 22:14:15 host1 su[42]: 'su root' failed", 2, 4, "host1", "su", "'su root' failed"),
    ("<34>Oct  1 22:14:15 sshd: Failed password", 2, 4, "192.0.2.9", "sshd", "Failed password"),
    ("<30>2026-01-02T03:04:05+01:00 host2 dnsmasq[1]: query", 6, 3, "host2", "dnsmasq", "query"),
    ("<189>%LINK-3-UPDOWN: Interface down", 5, 23, "192.0.2.9", "", "%LINK-3-UPDOWN: Interface down"),
    ("<999>nonsense priority", 5, 1, "192.0.2.9", "", "<999>nonsense priority"),
    ("no priority at all", 5, 1, "192.0.2.9", "", "no priority at all"),
    ("<12>", None, None, None, None, None),
])
def test_parser(line, severity, facility, host, app, message):
    p = parse(line)
    if severity is None:
        assert p is None or p.message == ""
        return
    assert (p.severity, p.facility, p.host, p.app, p.message) == (severity, facility, host, app, message)


def test_control_characters_never_survive():
    p = parse("<13>a\x1b[31mred\x1b]0;title\x07 b\u202ec\u200bd\x00e\x9bf\r\ng")
    assert p.message.isprintable()
    assert "[31m" not in p.message and "title" not in p.message and "cd" in p.message


def test_fuzz_never_raises_and_stays_bounded():
    rng = random.Random(1)
    heads = [b"", b"<34>1 ", b"<34>Oct 11 22:14:15 ", b"<34>1 - h a p m [", b"<" + b"9" * 50, b"123 "]
    redact = sl.Redactor(sl.REDACTION_SETS)
    for _ in range(1500):
        data = rng.choice(heads) + bytes(rng.getrandbits(8) for _ in range(rng.randrange(200)))
        p = sl.parse(data, "192.0.2.9", redact)
        if p is not None:
            assert len(p.message) <= sl.MAX_LINE and len(p.host) <= sl.MAX_HOST
            assert (p.message + p.host + p.app).isprintable()
    assert len(parse(b"<1>" + b"x" * 20000).message) == sl.MAX_LINE


@pytest.mark.parametrize("data", [b"a" * 8192, b"a@" * 4096, b"password=" * 900, b":" * 8000, b"Bearer " * 1100,
                                  b"://a:" * 1600, b"1.1." * 2000, b"token" + b" " * 8000, b"eyJ" + b"a" * 8000])
def test_built_in_redaction_is_quick_on_adversarial_lines(data):
    redact = sl.Redactor(sl.REDACTION_SETS)
    t0 = time.perf_counter()
    sl.parse(data, "192.0.2.9", redact)
    assert time.perf_counter() - t0 < 0.25


# ---- redaction ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("sets,line,gone", [
    (sl.DEFAULT_REDACT, "<13>app: password=hunter2x next", "hunter2x"),
    (sl.DEFAULT_REDACT, '<13>app: client_secret: "s3cr3t value"', "s3cr3t value"),
    (sl.DEFAULT_REDACT, "<13>app: Authorization: Bearer abcdefgh12345678", "abcdefgh12345678"),
    (sl.DEFAULT_REDACT, "<13>GET /x?token=abc123def&y=1", "abc123def"),
    (sl.DEFAULT_REDACT, "<34>Oct 11 22:14:15 host1 token: abc123def", "abc123def"),
    (sl.DEFAULT_REDACT, "<13>git https://bob:pa55word@git.example.com/x", "pa55word"),
    (sl.DEFAULT_REDACT, "<13>pass\u200bword=hunter2x", "hunter2x"),
    (sl.DEFAULT_REDACT, "<13>app: Cookie: a=b; session=deadbeef", "deadbeef"),
    (sl.DEFAULT_REDACT, "<13>app: Authorization: Digest response=0a1b2c3d", "0a1b2c3d"),
    (sl.DEFAULT_REDACT, "<13>sudo: COMMAND=/usr/bin/tool --password hunter2x --verbose", "hunter2x"),
    (("email",), "<13>mail from someone@example.com ok", "someone@example.com"),
    (("ip",), "<13>drop 198.51.100.7 to 2001:db8::1 done", "198.51.100.7"),
    (("ip",), "<13>drop 198.51.100.7 to 2001:db8::1 done", "2001:db8::1"),
    (("mac",), "<13>dhcp 00:00:5e:00:53:af lease", "00:00:5e:00:53:af"),
])
def test_redaction(sets, line, gone):
    p = parse(line, sl.Redactor(sets))
    assert gone not in f"{p.host} {p.app} {p.message}" and "[redacted]" in p.message


def test_redaction_leaves_ordinary_lines():
    redact = sl.Redactor(sl.DEFAULT_REDACT + ("ip",))
    p = parse("<38>Oct 11 22:14:15 host1 sshd[1]: Failed password for root at 22:14:15", redact)
    assert p.message == "Failed password for root at 22:14:15"


def test_a_slow_redaction_pattern_fails_closed():
    slow = sl.Pattern(r"(a|a|aa)+$", "redact pattern 1")
    redact = sl.Redactor((), [slow])
    for _ in range(sl.STRIKES + 1):
        assert redact("a" * 60 + "!") == sl.REDACTED
    assert slow.disabled and redact("harmless") == sl.REDACTED


def test_a_catastrophic_pattern_is_switched_off_within_its_budget():
    p = sl.Pattern(r"(a|a|aa)+$", "include 1")
    t0 = time.perf_counter()
    for _ in range(200):
        assert not p.search("a" * 60 + "!")
    assert p.disabled and time.perf_counter() - t0 < 1.0


# ---- options ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad,path", [
    ({"listen": "syslog.example.com"}, "listen"), ({"allow": ["nonsense"]}, "allow"),
    ({"include": ["("]}, "include"), ({"exclude": ["x" * 300]}, "exclude"),
    ({"include": ["(?:(?:x{500}){500}){500}"]}, "include"),
    ({"highlights": ["pink x"]}, "highlights"), ({"highlights": ["red ("]}, "highlights"),
    ({"udp": False, "tcp": False}, "udp"), ({"expect_every": "often"}, "expect_every"),
    ({"redact": ["everything"]}, "redact"),
])
def test_bad_options_are_refused_at_save_time(bad, path):
    import jsonschema

    with pytest.raises(jsonschema.ValidationError) as e:
        validate_options(SyslogPlugin, {"id": "s", "type": "syslog", **bad})
    assert e.value.absolute_path[0] == path if e.value.absolute_path else list(e.value.path)[0] == path


def test_defaults_are_private():
    validate_options(SyslogPlugin, {"id": "s", "type": "syslog"})
    p = SyslogPlugin()
    assert p._ports({}) == ("127.0.0.1", 5514, 5514, None)
    receiver = p.setup({})
    receiver.receive(b"<13>x", "127.0.0.1", "udp")   # an empty sender list accepts nothing
    assert not p.buffer.lines and receiver.dropped["not_allowed"] == 1
    assert "syslog" in load_registry().origins
    assert seconds("10m") == 600 and seconds("") == 0


# ---- limits and buffer --------------------------------------------------------------------------------------------


def receiver(clock=None, **kw):
    clock = clock or Clock()
    buf = sl.Buffer(kw.pop("lines", 100), kw.pop("max_bytes", 10**6), kw.pop("max_age", 0), clock=clock)
    kw.setdefault("allow", sl.parse_networks(["192.0.2.0/24"]))
    kw.setdefault("redactor", sl.Redactor(()))
    kw.setdefault("keep", sl.Filter())
    return sl.Receiver(buf, monotonic=clock, **kw)


def test_allow_list_rate_limits_and_size():
    clock = Clock()
    r = receiver(clock, rate=10, burst=5, max_rate=8)
    r.receive(b"<13>x", "198.51.100.1", "udp")
    assert r.dropped["not_allowed"] == 1 and "198.51.100.1" in r.rejected and not r.buffer.lines
    for _ in range(20):
        r.receive(b"<13>x", "192.0.2.1", "udp")
    assert r.accepted["udp"] == 5 and r.dropped["rate_sender"] == 15
    for _ in range(5):
        r.receive(b"<13>x", "192.0.2.2", "udp")
    assert r.accepted["udp"] == 8 and r.dropped["rate_total"] == 2
    clock.t += 1
    r.receive(b"x" * (sl.MAX_MESSAGE + 1), "192.0.2.1", "udp")
    assert r.dropped["too_big"] == 1
    for i in range(1000):
        r.sender(f"192.0.2.{i % 250}")
        r.refuse(f"2001:db8::{i:x}")
    assert len(r.senders) <= sl.SENDERS_MAX and len(r.rejected) == sl.REJECTED_MAX


def test_instance_filters():
    r = receiver(keep=sl.Filter("warning", ["auth"], ["sw-*"], ["sshd"], [sl.Pattern("fail", "i")],
                                [sl.Pattern("ignore", "e")]))
    for line in (b"<34>Oct 11 22:14:15 sw-1 sshd: fail", b"<34>Oct 11 22:14:15 sw-1 sshd: ignore fail",
                 b"<38>Oct 11 22:14:15 sw-1 sshd: fail", b"<34>Oct 11 22:14:15 db1 sshd: fail",
                 b"<34>Oct 11 22:14:15 sw-1 cron: fail", b"<26>Oct 11 22:14:15 sw-1 sshd: fail"):
        r.receive(line, "192.0.2.1", "tcp")
    assert r.accepted["tcp"] == 1 and r.dropped["filtered"] == 5


def test_buffer_is_bounded_by_lines_bytes_and_age():
    clock = Clock()
    r = receiver(clock, lines=10, rate=10**6, burst=10**6, max_rate=10**6)
    for i in range(50):
        r.receive(f"<13>n{i}".encode(), "192.0.2.1", "udp")
    assert [x.message for x in r.buffer.lines][0] == "n40" and len(r.buffer.lines) == 10
    r = receiver(clock, max_bytes=3000)
    for i in range(50):
        r.receive(b"<13>" + b"y" * 500, "192.0.2.1", "udp")
    assert r.buffer.bytes <= 3000 and len(r.buffer.lines) == 4
    r = receiver(clock, max_age=60)
    r.receive(b"<13>old", "192.0.2.1", "udp")
    clock.t += 61
    assert r.buffer.expire() and not r.buffer.lines and r.buffer.bytes == 0


def test_a_line_that_left_the_buffer_is_forgotten_by_widgets_nobody_draws():
    clock = Clock()
    r = receiver(clock, max_age=60)
    r.receive(b"<13>old", "192.0.2.1", "udp")
    r.buffer.commit()
    assert len(r.buffer.view("a", sl.Filter)[0]) == 1
    clock.t += 61
    r.buffer.expire()
    assert not any(v.lines for v in r.buffer._views.values())


def test_views_match_each_line_once_and_count_the_batch():
    r = receiver(lines=1000, rate=10**6, burst=10**6, max_rate=10**6)
    seen: list[str] = []

    class Spy(sl.Filter):
        def __call__(self, *a):
            seen.append(a[-1])
            return a[-1].startswith("k")

    for i in range(20):
        r.receive(f"<13>{'k' if i % 2 else 'o'}{i}".encode(), "192.0.2.1", "udp")
    assert r.buffer.view("a", Spy) == ([], 0)          # nothing is shown before the commit
    r.buffer.commit()
    lines, new = r.buffer.view("a", Spy)
    assert len(lines) == 10 and new == 10 and len(seen) == 20
    assert r.buffer.view("a", Spy)[1] == 10 and len(seen) == 20
    r.receive(b"<13>k-last", "192.0.2.1", "udp")
    r.buffer.commit()
    lines, new = r.buffer.view("a", Spy)
    assert new == 1 and lines[-1].message == "k-last" and len(seen) == 21


def test_framing():
    f = sl.Framer()
    out = []
    stream = b"<13>a\n<13>b\r\n\n<13>c"
    for i in range(0, len(stream), 3):
        out += f.feed(stream[i:i + 3])
    assert out == [b"<13>a", b"<13>b"] and f.rest() == b"<13>c"
    f = sl.Framer()
    stream = b"5 <13>a5 <13>b"
    assert [x for i in range(len(stream)) for x in f.feed(stream[i:i + 1])] == [b"<13>a", b"<13>b"]
    for bad in (b"12x <13>a", b"99999 x", b"1234567"):
        with pytest.raises(sl.FrameError):
            list(sl.Framer().feed(bad))
    with pytest.raises(sl.FrameError):
        list(sl.Framer().feed(b"<" * (sl.MAX_MESSAGE + 2)))


def test_local_subnets(tmp_path):
    (tmp_path / "route").write_text("Iface Destination Gateway Flags RefCnt Use Metric Mask\n"
                                    "eth0 00000000 010200C0 0003 0 0 0 00000000 0 0 0\n"
                                    "eth0 000200C0 00000000 0001 0 0 0 00FFFFFF 0 0 0\n")
    (tmp_path / "if_inet6").write_text("20010db8000000000000000000000005 02 40 00 80 eth0\n"
                                       "fe800000000000000000000000000001 02 40 20 80 eth0\n")
    assert [n for n, _ in sl.local_subnets(str(tmp_path))] == ["127.0.0.0/8", "192.0.2.0/24", "2001:db8::/64"]


# ---- over the network (loopback, ephemeral ports) -----------------------------------------------------------------


def send_udp(port: int, *messages: bytes) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for m in messages:
            s.sendto(m, ("127.0.0.1", port))


async def send_tcp(port: int, *chunks: bytes) -> None:
    _, w = await asyncio.open_connection("127.0.0.1", port)
    for c in chunks:
        w.write(c)
        await w.drain()
        await asyncio.sleep(0.01)
    w.close()


async def test_udp_and_tcp_in_memory_only_and_nothing_leaks(tmp_path, caplog, monkeypatch):
    """The marker reaches the buffer (redacted secrets do not) and no snapshot, status or log record; nothing is
    written to disk. The fake senders also check that nothing comes back (read-only: violations == [])."""
    monkeypatch.chdir(tmp_path)
    caplog.set_level(logging.DEBUG)
    cfg = config(expect_every="1h")
    plugin = SyslogPlugin()
    h = Harness(plugin, cfg)
    h.start()
    await h.until(lambda: h.snaps)
    violations = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(0.2)
        s.sendto(f"<13>Oct 11 22:14:15 host1 app: {MARKER} udp password=hunter2x".encode(), ("127.0.0.1", cfg["udp_port"]))
        try:
            violations.append(await asyncio.to_thread(s.recv, 100))
        except OSError:
            pass
    one = f"<13>{MARKER} counted".encode()
    await send_tcp(cfg["tcp_port"], str(len(one)).encode() + b" " + one[:5], one[5:])
    await send_tcp(cfg["tcp_port"], f"<13>{MARKER} line one\n<13>{MARKER} no newline".encode())
    await send_tcp(cfg["tcp_port"], b"999999 junk")
    await h.until(lambda: h.last.facts.get("buffered") == 4 and h.last.facts.get("dropped_invalid") == 1)
    assert violations == []
    text = [x.message for x in plugin.buffer.lines]
    assert f"{MARKER} udp password=[redacted]" in text and f"{MARKER} no newline" in text
    public = repr(h.snaps) + repr(h.statuses) + caplog.text + json.dumps(dict(h.last.facts))
    assert MARKER not in public and "hunter2x" not in public and "host1" not in public
    assert all(isinstance(v, (int, float)) for v in h.last.facts.values())
    assert list(tmp_path.iterdir()) == []
    out = render(plugin.widgets["tail"]({}), view_of(h.last), 80, 6, XTERM)
    assert MARKER in out and "hunter2x" not in out
    # a port in use: the second instance fails instead of sharing it; a restart starts empty
    with pytest.raises(OSError):
        await Harness(SyslogPlugin(), cfg).start()
    await h.stop()
    again = SyslogPlugin()
    h2 = Harness(again, cfg)
    h2.start()
    await h2.until(lambda: h2.snaps)
    assert not again.buffer.lines and h2.last.facts["accepted_udp"] == 0
    await h2.stop()


async def test_stop_closes_open_connections_and_connection_cap():
    cfg = config()
    plugin = SyslogPlugin()
    h = Harness(plugin, cfg)
    h.start()
    await h.until(lambda: h.snaps)
    conns = [await asyncio.open_connection("127.0.0.1", cfg["tcp_port"]) for _ in range(sl.MAX_PER_SENDER + 1)]
    await h.until(lambda: h.last.facts["dropped_connections"] == 1)
    await asyncio.wait_for(h.stop(), 5)
    for reader, writer in conns:
        try:
            assert await asyncio.wait_for(reader.read(), 5) == b""
        except ConnectionError:
            pass
        writer.close()


async def test_refused_tcp_sender():
    cfg = config(allow=["192.0.2.0/24"])
    plugin = SyslogPlugin()
    h = Harness(plugin, cfg)
    h.start()
    await h.until(lambda: h.snaps)
    reader, writer = await asyncio.open_connection("127.0.0.1", cfg["tcp_port"])
    assert await asyncio.wait_for(reader.read(), 5) == b""
    writer.close()
    send_udp(cfg["udp_port"], b"<13>x")
    await h.until(lambda: h.last.facts["dropped_not_allowed"] == 2)
    assert not plugin.buffer.lines
    await h.stop()


async def test_quiet_and_no_sender_items_and_unreachable():
    clock = Clock()
    plugin = SyslogPlugin(clock=clock)
    h = Harness(plugin, config(expect_every="10m", allow=[]))
    h.start()
    await h.until(lambda: h.snaps)
    assert h.item("senders").severity is Severity.INFO and h.item("quiet") is None
    clock.t += 601
    await h.until(lambda: h.item("quiet") is not None)       # the problem appears
    plugin.receiver.allow = sl.parse_networks(["127.0.0.1"])
    plugin.receiver._allowed.clear()
    plugin.receiver.receive(b"<13>x", "127.0.0.1", "udp")
    await h.until(lambda: h.item("quiet") is None)           # and clears
    clock.t += 601
    await h.until(lambda: h.item("quiet") is not None)
    plugin.receiver.keep = sl.Filter("err")
    plugin.receiver.receive(b"<15>filtered out", "127.0.0.1", "udp")
    await h.until(lambda: h.item("quiet") is None)           # a message the filters drop is no silence either
    await h.stop()
    # an address that is not this host's: FAILED through the scheduler, not a crash
    with pytest.raises(OSError, match="cannot listen"):
        await Harness(SyslogPlugin(), config(listen="203.0.113.1")).start()
    # there are no credentials, so AuthError cannot happen; malformed input is dropped above


async def test_test_button():
    plugin = SyslogPlugin()
    cfg = config()
    h = Harness(plugin, cfg)
    assert "logger" in await plugin.test(h.ctx)
    running = Harness(SyslogPlugin(), cfg)
    running.start()
    await running.until(lambda: running.snaps)
    with pytest.raises(ValueError, match="already running"):
        await plugin.test(h.ctx)
    assert any(c["value"] == "127.0.0.0/8" for c in await plugin.choices(h.ctx, "subnets"))
    await running.stop()


def flood(port: int, stop: threading.Event, sent: list[int]) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        msg = b"<34>Oct 11 22:14:15 host1 app[1]: token=abcdef " + b"flood " * 20
        while not stop.is_set():
            for _ in range(100):
                s.sendto(msg, ("127.0.0.1", port))
                sent[0] += 1
            time.sleep(0.005)


async def test_flood_keeps_the_event_loop_responsive():
    cfg = config(rate=1000, include=["flood"], highlights=["red token"], lines=500, buffer_kib=256)
    plugin = SyslogPlugin()
    h = Harness(plugin, cfg)
    h.start()
    await h.until(lambda: h.snaps)
    stop, sent = threading.Event(), [0]
    senders = threading.Thread(target=flood, args=(cfg["udp_port"], stop, sent))
    tcp_reader, tcp = await asyncio.open_connection("127.0.0.1", cfg["tcp_port"])
    senders.start()
    loop = asyncio.get_running_loop()
    lags = []
    tail = plugin.widgets["tail"]({"include": ["flood"]})
    try:
        end = loop.time() + 3.0
        while loop.time() < end:
            tcp.write(b"<13>tcp flood\n" * 2000)
            await tcp.drain()
            t0 = loop.time()
            await asyncio.sleep(0.02)
            lags.append(loop.time() - t0 - 0.02)
            render(tail, view_of(h.last), 80, 20, XTERM)
    finally:
        stop.set()
        senders.join()
        tcp.close()
    lags.sort()
    facts = h.last.facts
    assert sent[0] > 10_000 and lags[len(lags) // 2] < 0.1 and lags[len(lags) * 95 // 100] < 0.25
    assert facts["dropped_rate_sender"] > 0 and facts["buffered"] <= 500 and plugin.buffer.bytes <= 256 * 1024
    await h.stop()


# ---- with the scheduler and the store ------------------------------------------------------------------------------


async def test_through_scheduler_and_store(tmp_path):
    from ttywall.config import PluginConfig
    from ttywall.core.rules import RuleSet
    from ttywall.core.state import Store

    cfg = config()
    store = Store()
    sched = Scheduler(store, load_registry(), RuleSet([]))
    sched.start([PluginConfig("log1", "syslog", {"id": "log1", "type": "syslog", **cfg})])
    try:
        for _ in range(200):
            if store.view("log1").status.state is SourceState.FRESH:
                break
            await asyncio.sleep(0.02)
        send_udp(cfg["udp_port"], f"<13>{MARKER}".encode())
        for _ in range(200):
            if store.view("log1").facts.get("buffered"):
                break
            await asyncio.sleep(0.02)
        view = store.view("log1")
        assert MARKER not in repr((view.items, dict(view.facts), store.problems()))
        tail = store.widget_factories("log1")["tail"]({})
        assert MARKER in render(tail, view, 80, 6, XTERM)     # the factory is bound to the instance's buffer
    finally:
        await sched.stop()


# ---- golden frames -------------------------------------------------------------------------------------------------


def filled() -> tuple[SyslogPlugin, SourceView]:
    clock = Clock(T0 - 120)
    plugin = SyslogPlugin(clock=clock)
    r = plugin.setup({"allow": ["192.0.2.0/24"], "highlights": ["magenta link (up|down)"]})
    lines = [(1, "<86>Oct 11 22:14:15 host1 sshd[311]: Accepted publickey for deploy"),
             (1, "<84>Oct 11 22:14:15 host1 sshd[312]: Failed password for invalid user admin from 198.51.100.7"),
             (2, "<30>1 2026-01-02T03:04:05Z sw-rack dhcpd 7 - - DHCPACK on 192.0.2.40"),
             (2, "<13>Oct 11 22:14:15 sw-rack link: port 12 link down"),
             (3, "<11>1 2026-01-02T03:04:05Z node1 backup - - - upload failed: connection reset by peer after "
                 "a very long transfer that wraps over more than one row of a small box"),
             (1, "<15>Oct 11 22:14:15 node1 app: cache warm token=abcdef0123"),
             (1, "<2>Oct 11 22:14:15 node1 kernel: Out of memory: killed process 4242")]
    for i, (who, line) in enumerate(lines):
        clock.t = T0 - 100 + i * 10
        r.receive(line.encode(), f"192.0.2.{who}", "udp")
    r.receive(b"<13>x", "203.0.113.5", "udp")
    plugin.buffer.commit()
    clock.t = T0
    return plugin, view_of(Snapshot(items=(Item("quiet", "syslog", Severity.WARN, "no message from any sender",
                                                since=T0 - 60),)))


@pytest.mark.parametrize("name", ["tail", "rate", "top", "senders", "problems"])
def test_golden(name):
    plugin, view = filled()
    check_golden(f"syslog_{name}", plugin.widgets[name]({}), view)


def test_widgets_without_data_and_tail_options():
    plugin, view = filled()
    for cls in (TailWidget, RateWidget, TopWidget, SendersWidget):
        assert render(cls({}), view, 40, 8, XTERM)          # no instance: a notice, never a crash
    only = render(plugin.widgets["tail"]({"severity": "err", "hosts": ["node*"], "wrap": True}), view, 60, 10, XTERM)
    assert "Out of memory" in only and "DHCPACK" not in only and "abcdef0123" not in only
    assert "bad filter" in render(plugin.widgets["tail"]({"include": ["("]}), view, 60, 4, XTERM)
    assert "no log lines" in render(plugin.widgets["tail"]({"apps": ["nothing"]}), view, 60, 4, XTERM)
    assert "+4 more" in render(plugin.widgets["tail"]({}), view, 60, 3, XTERM)
    empty = SyslogPlugin()
    empty.setup({})
    assert "no senders allowed" in render(empty.widgets["tail"]({}), view, 60, 4, XTERM)
    assert ProblemsWidget is plugin.widgets["problems"]
