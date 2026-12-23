"""Source ``syslog``: problem rules, TLS with client certificates, scrolling back and the tester (loopback,
synthetic lines only)."""

from __future__ import annotations

import asyncio
import datetime
import logging
import os
import ssl

import jsonschema
import pytest

import ttywall.plugins._syslog as sl
import ttywall.plugins._syslog_rules as sr
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.syslog import SyslogPlugin, seconds
from ttywall.render.cells import BoxMark, Canvas, Grid
from ttywall.render.term import XTERM
from ttywall.web.tls import _create

from harness import T0, Harness, render, view_of
from test_syslog import MARKER, Clock, config, free_port, receiver

# ---- rules --------------------------------------------------------------------------------------------------------


def ruled(*entries, clock=None, **kw):
    clock = clock or Clock()
    rules = sr.Rules(sr.rules_of(list(entries), seconds), clock)
    r = receiver(clock, rules=rules, rate=10**6, burst=10**6, max_rate=10**6, redactor=sl.Redactor(), **kw)

    def say(text, host="host1", app="app", pri=13):
        r.receive(f"<{pri}>1 - {host} {app} - - - {text}".encode(), "192.0.2.1", "udp")

    return rules, say, clock


def test_match_raises_one_item_per_host_without_the_line_and_clears_after_quiet():
    rules, say, clock = ruled({"name": "oom", "severity": "crit", "pattern": "Out of memory", "app": "kern*",
                               "hold": "5m"})
    say(f"Out of memory {MARKER}", app="kernel")
    say(f"Out of memory {MARKER}", app="kernel")
    say("Out of memory", app="other")
    say("all fine", app="kernel")
    [item] = rules.items()
    assert (item.key, item.title, item.severity, item.detail) == (
        "rule/oom/host1", "host1 / oom", Severity.CRIT, "oom on host1")
    assert item.since == clock.t and MARKER not in repr(item)
    say("Out of memory", host="host2", app="kernel")
    assert len(rules.items()) == 2
    clock.t += 301
    assert rules.items() == [] and rules.active == 0


def test_count_over_a_window():
    rules, say, clock = ruled({"name": "errors", "level": "err", "count": 3, "window": "1m", "hold": "2m"})
    for _ in range(2):
        say("bad", pri=11)
    say("fine", pri=14)
    clock.t += 61
    say("bad", pri=11)
    say("bad", pri=11)
    assert rules.items() == []                    # never three within a minute
    say("bad", pri=11)
    assert [i.severity for i in rules.items()] == [Severity.WARN]
    clock.t += 100
    say("bad", pri=11)                            # one more is not "the condition": it does not hold the item
    clock.t += 21
    assert rules.items() == []


def test_group_value_stays_out_unless_the_line_is_included():
    entry = {"name": "flap", "pattern": r"port (?P<port>\S+) down", "group": "port"}
    rules, say, _ = ruled(entry)
    say(f"port {MARKER} down")
    say("port 7 down")
    say("port 7 down")
    assert [i.key for i in rules.items()] == ["rule/flap/host1/1", "rule/flap/host1/2"]
    assert MARKER not in repr(rules.items())
    rules, say, _ = ruled({**entry, "include_line": True})
    say("port ge/1 down password=hunter2x", host="a/b")
    [item] = rules.items()
    assert item.key == "rule/flap/a_b/ge_1" and "password=[redacted]" in item.detail and "hunter2x" not in repr(item)


def test_items_and_tracked_combinations_are_capped():
    rules, say, clock = ruled({"name": "any", "pattern": "x", "hold": "1m"})
    for i in range(sr.ITEMS_MAX + 50):
        say("x", host=f"h{i}")
    items = rules.items()
    assert len(items) == sr.ITEMS_MAX + 1 and items[-1].key == "rules"
    assert len(rules.states) <= sr.TRACKED_MAX
    clock.t += 61
    assert rules.items() == []
    rules, say, _ = ruled({"name": "rare", "pattern": "x", "count": 5})
    for i in range(sr.TRACKED_MAX + 200):
        say("x", host=f"h{i}")
    assert len(rules.states) == sr.TRACKED_MAX and rules.items() == []


def test_a_slow_rule_pattern_is_switched_off_and_reported():
    plugin = SyslogPlugin()
    r = plugin.setup({"allow": ["192.0.2.0/24"], "rules": [{"name": "slow", "pattern": "(a|a|aa)+$"}]})
    for _ in range(sl.STRIKES + 1):
        r.receive(b"<13>" + b"a" * 60 + b"!", "192.0.2.1", "udp")
    assert any(i.key == "pattern/rule slow" for i in plugin.snapshot(0, T0).items)


@pytest.mark.parametrize("entry", [
    {"name": "a/b", "pattern": "x"}, {"name": "", "pattern": "x"}, {"pattern": "x"}, {"name": "n"},
    {"name": "n", "pattern": "("}, {"name": "n", "pattern": "x", "group": "g"}, {"name": "n", "group": "g", "app": "a"},
    {"name": "n", "pattern": "x", "window": "soon"}, {"name": "n", "pattern": "x", "severity": "info"},
])
def test_bad_rules_are_refused_at_save_time(entry):
    with pytest.raises(jsonschema.ValidationError):
        validate_options(SyslogPlugin, {"id": "s", "type": "syslog", "rules": [entry]})


def test_rule_names_are_unique_and_tls_needs_its_own_port():
    for bad in ({"rules": [{"name": "n", "app": "a"}, {"name": "n", "app": "b"}]}, {"tls": True, "tls_port": 5514}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SyslogPlugin, {"id": "s", "type": "syslog", **bad})
    validate_options(SyslogPlugin, {"id": "s", "type": "syslog", "tls": True, "udp": False, "tcp": False,
                                    "rules": [{"name": "n", "count": 100}]})


async def test_rule_problem_appears_and_clears_and_is_gone_after_a_restart():
    clock = Clock()
    plugin = SyslogPlugin(clock=clock)
    cfg = config(rules=[{"name": "boom", "pattern": "boom", "hold": "1m"}])
    h = Harness(plugin, cfg)
    h.start()
    await h.until(lambda: h.snaps)
    plugin.receiver.receive(f"<13>boom {MARKER}".encode(), "127.0.0.1", "udp")
    await h.until(lambda: h.item("rule/boom/127.0.0.1") is not None)
    assert MARKER not in repr(h.snaps)
    clock.t += 61
    await h.until(lambda: h.item("rule/boom/127.0.0.1") is None)
    await h.stop()
    again = Harness(SyslogPlugin(), cfg)
    again.start()
    await again.until(lambda: again.snaps)
    assert again.last.items == ()
    await again.stop()


# ---- TLS ----------------------------------------------------------------------------------------------------------


def make_pki(tmp):
    """A CA with one client certificate, and a second CA nobody trusts; PEM texts."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    def pem_key(k):
        return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption()).decode()

    def cert(subject, key, issuer=None, issuer_key=None, ca=False):
        now = datetime.datetime.now(datetime.timezone.utc)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
        iname = issuer.subject if issuer else name
        b = (x509.CertificateBuilder().subject_name(name).issuer_name(iname).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
             .not_valid_after(now + datetime.timedelta(days=2))
             .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key((issuer_key or key).public_key()),
                            critical=False))
        if ca:
            b = b.add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        return b.sign(issuer_key or key, hashes.SHA256())

    out = {}
    for who in ("good", "other"):
        cakey, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
        ca = cert(f"{who} ca", cakey, ca=True)
        client = cert("host1.example.com", key, ca, cakey)
        out[f"{who}_ca"] = ca.public_bytes(serialization.Encoding.PEM).decode()
        (tmp / f"{who}.crt").write_bytes(client.public_bytes(serialization.Encoding.PEM))
        (tmp / f"{who}.key").write_text(pem_key(key))
    _create(tmp / "server.crt", tmp / "server.key")
    return out


def client_context(tmp, who=None):
    ctx = ssl.create_default_context(cafile=str(tmp / "server.crt"))
    if who:
        ctx.load_cert_chain(tmp / f"{who}.crt", tmp / f"{who}.key")
    return ctx


async def send_tls(port, tmp, line, who=None):
    """True when the server took the connection (TLS 1.3 reports a refused client certificate only on reading)."""
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client_context(tmp, who),
                                                       server_hostname="localhost")
        writer.write(f"{len(line)} {line}".encode())
        await writer.drain()
        try:
            await asyncio.wait_for(reader.read(1), 0.3)
        except asyncio.TimeoutError:
            pass
        writer.close()
        return True
    except (OSError, ssl.SSLError):
        return False


def tls_config(**extra):
    return config(tls=True, tls_port=free_port(), udp=False, tcp=False, **extra)


async def test_tls_with_the_servers_own_certificate(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    make_pki(tmp_path)
    cfg = tls_config()
    plugin = SyslogPlugin()
    plugin.server_tls = (str(tmp_path / "server.crt"), str(tmp_path / "server.key"))
    h = Harness(plugin, cfg)
    h.start()
    await h.until(lambda: h.snaps)
    before = set(os.listdir(tmp_path))
    await send_tls(cfg["tls_port"], tmp_path, f"<13>{MARKER} over tls password=hunter2x")
    await h.until(lambda: h.last.facts["accepted_tls"] == 1)
    assert plugin.buffer.lines[0].message == f"{MARKER} over tls password=[redacted]"
    # clear text on the TLS port is a failed handshake, never a line
    _, writer = await asyncio.open_connection("127.0.0.1", cfg["tls_port"])
    writer.write(f"<13>{MARKER} clear\n".encode())
    await h.until(lambda: h.last.facts["dropped_tls"] == 1)
    writer.close()
    assert len(plugin.buffer.lines) == 1 and set(os.listdir(tmp_path)) == before
    assert MARKER not in caplog.text + repr(h.snaps) + repr(h.statuses)
    await h.stop()


async def test_tls_client_certificates_with_entered_pem(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    pki = make_pki(tmp_path)
    cfg = tls_config(tls_client_auth=True)
    secrets = {"tls_cert": (tmp_path / "server.crt").read_text(), "tls_key": (tmp_path / "server.key").read_text(),
               "tls_client_ca": pki["good_ca"]}
    plugin = SyslogPlugin()
    h = Harness(plugin, cfg, secrets=secrets)
    h.start()
    await h.until(lambda: h.snaps)
    port = cfg["tls_port"]
    await send_tls(port, tmp_path, "<13>nobody")
    await send_tls(port, tmp_path, "<13>stranger", "other")
    await send_tls(port, tmp_path, "<13>member", "good")
    await h.until(lambda: h.last.facts["accepted_tls"] == 1 and h.last.facts["dropped_tls"] == 2)
    assert [x.message for x in plugin.buffer.lines] == ["member"]
    assert secrets["tls_key"].splitlines()[1] not in caplog.text + repr(h.snaps)
    # stopping closes a connection that never finished its handshake
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await h.until(lambda: plugin.receiver.connections == 1)
    await asyncio.wait_for(h.stop(), 5)
    try:
        assert await asyncio.wait_for(reader.read(), 5) == b""
    except ConnectionError:
        pass
    writer.close()


async def test_tls_sender_list_and_connection_cap_apply_before_the_handshake(tmp_path):
    make_pki(tmp_path)
    for allow, key in ((["192.0.2.0/24"], "dropped_not_allowed"), (["127.0.0.1"], "dropped_connections")):
        cfg = tls_config(allow=allow)
        plugin = SyslogPlugin()
        plugin.server_tls = (str(tmp_path / "server.crt"), str(tmp_path / "server.key"))
        h = Harness(plugin, cfg)
        h.start()
        await h.until(lambda: h.snaps)
        conns = [await asyncio.open_connection("127.0.0.1", cfg["tls_port"]) for _ in range(sl.MAX_PER_SENDER + 1)]
        await h.until(lambda: h.last.facts[key] >= 1)
        assert await asyncio.wait_for(conns[-1][0].read(), 5) == b""     # closed without a byte of TLS
        for _, writer in conns:
            writer.close()
        await h.stop()


@pytest.mark.parametrize("extra,secrets,message", [
    ({}, {}, "needs a certificate"),
    ({"tls_client_auth": True}, {}, "no CA"),
    ({}, {"tls_cert": "-----BEGIN CERTIFICATE-----"}, "both"),
    ({}, {"tls_cert": "-----BEGIN CERTIFICATE-----\nxx", "tls_key": "-----BEGIN PRIVATE KEY-----\nxx"}, "cannot be used"),
])
async def test_tls_that_cannot_work_fails_without_quoting_anything(extra, secrets, message):
    with pytest.raises(ValueError, match=message) as e:
        await Harness(SyslogPlugin(), tls_config(**extra), secrets=secrets).start()
    assert "xx" not in str(e.value)


def test_check_secret():
    SyslogPlugin.check_secret("tls_cert", "-----BEGIN CERTIFICATE-----", {})
    for name, text in (("tls_cert", "hello"), ("tls_key", "-----BEGIN ENCRYPTED PRIVATE KEY-----")):
        with pytest.raises(ValueError):
            SyslogPlugin.check_secret(name, text, {})


# ---- scrolling back and the tester --------------------------------------------------------------------------------


def numbered(n=40):
    r = receiver(lines=1000, rate=10**6, burst=10**6, max_rate=10**6)
    for i in range(1, n + 1):
        r.receive(f"<13>line {i:03d}".encode(), "192.0.2.1", "udp")
    r.buffer.commit()
    return r


def drawn(plugin, scroll=0, rows=10):
    grid = Grid(60, rows)
    mark = BoxMark(0, "log.tail", "LOG", "log", 0, 0, 60, rows)
    plugin.widgets["tail"]({"time": False, "host": False, "app": False}).render(
        view_of_empty(), Canvas(grid, 0, 0, 60, rows, XTERM.glyphs, mark, scroll), XTERM)
    return grid.text_lines(), mark.moves


def view_of_empty():
    from ttywall.core.state import Snapshot

    return view_of(Snapshot())


def test_scrolling_back_stands_still_while_lines_arrive():
    r = numbered()
    plugin = SyslogPlugin()
    plugin.buffer, plugin.receiver = r.buffer, r
    live, moves = drawn(plugin)
    assert live[-1].startswith("line 040") and "PAUSED" not in "".join(live)
    assert moves == {"up": 39, "pgup": 31, "home": 1}
    paused, moves = drawn(plugin, moves["pgup"])
    assert paused[-1].startswith("line 031") and "PAUSED +9" in paused[0]
    assert moves["up"] == 30 and moves["down"] == 32 and moves["end"] == 0 and moves["pgdn"] == 0
    for i in range(41, 46):
        r.receive(f"<13>line {i:03d}".encode(), "192.0.2.1", "udp")
    r.buffer.commit()
    again, _ = drawn(plugin, 31)
    assert again[1:] == paused[1:] and "PAUSED +14" in again[0]
    # Home: the oldest full screen, and nothing scrolls past it
    top, moves = drawn(plugin, 1)
    assert top[0].startswith("line 001") and top[-1].startswith("line 010")
    assert moves["up"] == 10 and moves["pgup"] == 10
    # Down from near the end goes back to the live tail
    assert drawn(plugin, 45)[1]["down"] == 0


def test_scrolling_uses_the_widgets_filter_and_matches_each_line_once():
    r = numbered()
    seen: list[str] = []

    class Spy(sl.Filter):
        def __call__(self, *a):
            seen.append(a[-1])
            return a[-1].endswith("0")

    shown, moves, newer = r.buffer.window("k", Spy, 30, 2)
    assert [x.message for x in shown] == ["line 020", "line 030"] and newer == 1 and moves["down"] == 0
    n = len(seen)
    r.buffer.window("k", Spy, 30, 2)
    assert len(seen) == n


def test_too_few_lines_do_not_scroll():
    r = numbered(3)
    plugin = SyslogPlugin()
    plugin.buffer, plugin.receiver = r.buffer, r
    assert drawn(plugin)[1] == {}


def test_try_pattern_and_recent_lines():
    r = numbered(300)
    plugin = SyslogPlugin()
    plugin.buffer, plugin.receiver = r.buffer, r
    out = plugin.try_pattern("0$")
    assert (out["checked"], out["matched"], out["too_slow"]) == (200, 20, False)
    assert len(out["lines"]) == 10 and out["lines"][-1]["message"] == "line 300"
    assert [x["seq"] for x in plugin.recent_lines(298)] == [299, 300]
    assert plugin.sender_rows()[0]["address"] == "192.0.2.1"


def test_paging_back_through_wrapped_lines_leaves_none_out():
    r = receiver(lines=1000, rate=10**6, burst=10**6, max_rate=10**6)
    for i in range(1, 61):
        r.receive(f"<13>line {i:03d} {'x' * (i % 7 * 40)}".encode(), "192.0.2.1", "udp")
    r.buffer.commit()
    plugin = SyslogPlugin()
    plugin.buffer, plugin.receiver = r.buffer, r

    def look(scroll):
        grid, mark = Grid(60, 11), BoxMark(0, "log.tail", "LOG", "log", 0, 0, 60, 11)
        plugin.widgets["tail"]({"wrap": True}).render(view_of_empty(), Canvas(grid, 0, 0, 60, 11, XTERM.glyphs, mark, scroll), XTERM)
        rows = grid.text_lines()
        return {int(row.split("line ")[1][:3]) for row in rows if "line " in row}, mark.moves

    for key, start in (("pgup", 0), ("pgdn", 1)):
        seen, moves = look(start)
        for _ in range(100):
            if not moves.get(key) or (key == "pgup" and 1 in seen):
                break
            more, moves = look(moves[key])
            seen |= more
        if key == "pgdn":
            seen |= look(0)[0]
        assert seen == set(range(1, 61)), key


def test_a_storm_over_the_item_cap_does_not_scan_all_combinations_for_every_line():
    rules, say, clock = ruled({"name": "any", "pattern": "x", "hold": "1m"})
    for i in range(sr.ITEMS_MAX):
        say("x", host=f"h{i}")
    looks = []
    expire, rules.expire = rules.expire, lambda: (looks.append(1), expire())
    for i in range(500):
        say("x", host=f"g{i}")
    assert len(looks) <= 1
    clock.t += 61
    say("x", host="new")
    assert [i.key for i in rules.items() if i.key != "rules"] == ["rule/any/new"]


def test_pem_with_a_comment_that_is_not_ascii(tmp_path):
    pki = make_pki(tmp_path)
    sl.tls_context("subject=Montr\u00e9al\n" + (tmp_path / "server.crt").read_text(), (tmp_path / "server.key").read_text(),
                   client_ca="# \u00e9\n" + pki["good_ca"])


def test_metrics_take_numbers_of_a_syslog_source_only():
    from ttywall.control.http import _syslog_metrics
    from ttywall.control.metrics import Metrics
    from ttywall.core.state import Snapshot, Store

    store, metrics, plugin = Store(), Metrics(), SyslogPlugin()
    plugin.setup({"allow": ["192.0.2.1"]})
    store.register_source("log", 30, plugin.widgets)
    store.publish("log", plugin.snapshot(0, T0))
    store.register_source("other", 30, {})
    store.publish("other", Snapshot(facts={"accepted_udp": "many", "dropped_not_allowed": "x", "dropped_evil": 1}))
    _syslog_metrics(store, metrics)
    text = metrics.exposition()
    assert 'reason="tls"' in text and "other" not in text and "evil" not in text


def test_a_moment_without_the_processor_does_not_lose_a_match():
    class Rx:
        def __init__(self, fail):
            self.fail = fail

        def search(self, text, timeout):
            self.fail -= 1
            if self.fail >= 0:
                raise TimeoutError
            return text

    p = sl.Pattern("x", "p")
    p.rx = Rx(1)
    assert p.search("x") is True and p._strikes == 0
    p.rx = Rx(2)
    assert p.match("x") is None and p._strikes == 1
