"""irc plugin (chat feed, issue #136) against the fake IRC server (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.irc import PASSWORD, FakeIrc
from tests.plugins.fakes.base import self_signed
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._chat import ChannelsWidget, FeedWidget
from ttywall.plugins._irc import ALLOWED, line, parse
from ttywall.plugins.base import validate_options
from ttywall.plugins.irc import IrcPlugin, fold, plain

NOW = 1_800_000_000.0


def irc_plugin() -> IrcPlugin:
    p = IrcPlugin()
    p.now = lambda: NOW
    return p


@pytest.fixture
async def irc():
    f = FakeIrc()
    await f.start()
    yield f
    await f.stop()


def harness(fake, p=None, secrets=None, **config):
    config = {"host": "127.0.0.1", "port": fake.port, "tls": False, "channels": ["#ops"], **config}
    return Harness(p or irc_plugin(), config, secrets, interval=30)


def messages(snap):
    return [i for i in snap.items if i.labels["kind"] == "message"]


async def say(h, fake, raw, n):
    fake.push(raw)
    await h.until(lambda: len(messages(h.last)) >= n)


def test_schema_and_the_closed_command_set():
    jsonschema.Draft202012Validator.check_schema(IrcPlugin.config_schema)
    validate_options(IrcPlugin, {"id": "i", "type": "irc", "host": "irc.example.com", "channels": ["#ops", "&local"]})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(IrcPlugin, {"id": "i", "type": "irc", "host": "irc.example.com", "channels": ["someone"]})
    assert ALLOWED == ("CAP", "AUTHENTICATE", "NICK", "USER", "JOIN", "PONG", "QUIT")
    for command in ("PRIVMSG", "NOTICE", "PART", "TOPIC", "MODE", "PASS", "privmsg", "JOIN #a\r\nPRIVMSG"):
        with pytest.raises(RuntimeError):
            line(command, "#ops", "hello")
    with pytest.raises(ValueError):
        line("JOIN", "#ops\r\nPRIVMSG #ops :x")
    with pytest.raises(ValueError):
        line("NICK", "a b", "c")
    assert line("PONG", "a b") == b"PONG :a b\r\n"


def test_parse_and_plain():
    tags, nick, command, params = parse(r"@time=2027-01-01T00:00:00Z;x=a\sb :alice!u@h PRIVMSG #ops :hi : there")
    assert (nick, command, params, tags["x"]) == ("alice", "PRIVMSG", ["#ops", "hi : there"], "a b")
    assert plain("\x0304,01red\x03 \x02bold\x0f") == "red bold"
    assert plain("\x01ACTION waves\x01") == "* waves" and plain("\x01VERSION\x01") is None
    assert fold("#Ops[1]") == fold("#ops{1}")


async def test_feed_privacy_private_messages_and_nothing_spoken(irc, caplog):
    caplog.set_level(logging.DEBUG)
    h = harness(irc, mentions=["@here"], channels=["#ops | title=ops"], names="initials")
    try:
        h.start()
        await h.until(lambda: h.snaps)
        irc.push("PING :abc")
        irc.push(":bob!u@h PRIVMSG ttywall :a private secret")
        irc.push(":bob!u@h PRIVMSG #other :not listed")
        irc.push(":bob!u@h PRIVMSG #ops :\x01VERSION\x01")
        irc.push(":bob.sample!u@h PRIVMSG #OPS :@here prod down")
        await say(h, irc, ":alice!u@h NOTICE #ops :backup done", 2)
    finally:
        await h.stop()
    got = sorted(messages(h.last), key=lambda i: i.key)
    assert [(i.labels["author"], i.detail) for i in got] == [("B.S.", "@here prod down"), ("A.", "backup done")]
    assert got[0].severity is Severity.INFO and h.last.facts["mentions"] == 1
    assert "private secret" not in repr(h.snaps) and "not listed" not in repr(h.snaps)
    assert "prod down" not in caplog.text
    assert "PONG abc" in irc.received
    assert irc.violations == [] and not {"PRIVMSG", "NOTICE"} & irc.commands()


async def test_counts_mode_keeps_no_text(irc):
    p = irc_plugin()
    h = harness(irc, p, channels=["#ops | show=counts"], mentions=["@here"])
    try:
        h.start()
        await h.until(lambda: h.snaps)
        irc.push(":alice!u@h PRIVMSG #ops :@here the database password is hunter2")
        irc.push(":alice!u@h PRIVMSG #ops :more words")
        await h.until(lambda: h.last.facts["messages"] == 2)
    finally:
        await h.stop()
    assert "hunter2" not in repr(h.last) and "alice" not in repr(h.last) and "hunter2" not in repr(p._buffers)
    assert h.last.facts["mentions"] == 1


async def test_sasl_over_tls_nick_taken_and_no_secret_leak(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    ctx, cert = self_signed(tmp_path)
    fake = FakeIrc()
    fake.taken = {"wall"}
    await fake.start(ssl_context=ctx)
    cfg = {"host": "127.0.0.1", "port": fake.port, "channels": ["#ops"], "nick": "wall", "account": "wall"}
    try:
        h = Harness(irc_plugin(), {**cfg, "ca_file": str(cert)}, {"password": PASSWORD})
        assert await h.plugin.test(h.ctx) == "connected as wall_; joined 1 channel(s)"
        with pytest.raises(ConnectionError, match="not trusted"):  # verification is on by default
            await Harness(irc_plugin(), cfg).plugin.test(Harness(irc_plugin(), cfg).ctx)
        with pytest.raises(ConnectionError, match="fingerprint"):
            h = Harness(irc_plugin(), {**cfg, "fingerprint": "00" * 32})
            await h.plugin.test(h.ctx)
        with pytest.raises(AuthError) as e:
            h = Harness(irc_plugin(), {**cfg, "verify": False}, {"password": "WRONG-PASS-9"})
            await h.plugin.test(h.ctx)
        assert "WRONG-PASS" not in str(e.value)
    finally:
        await fake.stop()
    assert PASSWORD not in caplog.text and fake.commands() <= set(ALLOWED)


async def test_setup_errors(irc):
    with pytest.raises(ValueError, match="only sent over TLS"):
        h = harness(irc, secrets={"password": PASSWORD})
        await h.plugin.test(h.ctx)
    irc.refuse = {"#secret": "474"}
    with pytest.raises(ValueError, match=r"line 2 \(banned\)"):
        h = harness(irc, channels=["#ops", "#secret"])
        await h.plugin.test(h.ctx)


async def test_a_kick_and_a_closed_connection_fail_the_source(irc):
    for end in ("kick", "close"):
        h = harness(irc)
        h.start()
        await h.until(lambda: h.snaps)
        if end == "kick":
            irc.push(":op!u@h KICK #ops ttywall :bye")
        else:
            irc.writers[-1].close()
        with pytest.raises(ConnectionError):
            await h.task
        await h.sessions.close()


async def test_golden_frames(irc):
    h = harness(irc, mentions=["@here"])
    try:
        h.start()
        await h.until(lambda: h.snaps)
        irc.push("@time=2027-01-15T07:45:00.000Z :alice!u@h PRIVMSG #ops :deploy of web finished")
        await say(h, irc, "@time=2027-01-15T07:55:00.000Z :bob!u@h PRIVMSG #ops :@here node1 is not answering", 2)
    finally:
        await h.stop()
    v = view_of(h.last, now=NOW)
    check_golden("irc_feed", FeedWidget({}), v)
    check_golden("irc_channels", ChannelsWidget({}), v)


async def test_malformed_lines_are_survived_and_a_match_problem_appears_and_clears(irc):
    p = irc_plugin()
    h = harness(irc, p, mentions=["@here"])
    try:
        h.start()
        await h.until(lambda: h.snaps)
        for junk in ("", ":", "@", "PRIVMSG", ":a PRIVMSG #ops", "@time=nonsense :a!u@h PRIVMSG #ops :@here x"):
            irc.push(junk)
        await h.until(lambda: h.last.facts["mentions"] == 1)
    finally:
        await h.stop()
    p.now = lambda: NOW + 7200  # the match ages out: the problem clears
    snap = await p.poll(h.ctx)
    assert snap.facts["mentions"] == 0 and snap.facts["messages"] == 1
    assert all(i.severity is Severity.OK for i in snap.items)


async def test_unreachable(irc):
    await irc.stop()
    h = harness(irc)
    with pytest.raises(ConnectionError, match="cannot connect"):
        await h.plugin.run(h.ctx)
    assert h.snaps == []


async def test_a_bouncer_replay_during_the_joins_is_kept_and_not_doubled_after_a_reconnect(irc):
    irc.replay = {"#ops": "@time=2027-01-15T07:55:00.000Z :bob!u@h PRIVMSG #ops :replayed"}
    p = irc_plugin()
    for _ in range(2):  # the runtime runs the same plugin object again after a failure
        h = harness(irc, p, channels=["#ops", "#dev"])
        try:
            h.start()
            await h.until(lambda: h.snaps)
        finally:
            await h.stop()
        assert [i.detail for i in messages(h.last)] == ["replayed"]


async def test_a_forwarded_channel_is_named(irc):
    irc.refuse = {"#ops": "470"}
    h = harness(irc)
    with pytest.raises(ValueError, match=r"line 1 \(forwards"):
        await h.plugin.test(h.ctx)
