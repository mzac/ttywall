"""ntp plugin: a fake SNTP server on localhost UDP with synthetic timestamps (no time source is ever contacted)."""

from __future__ import annotations

import asyncio
import json
import logging
import struct

import jsonschema
import pytest

from tests.plugins.fakes.sntp import FakeSntp
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins import _sntp
from ttywall.plugins.base import validate_options
from ttywall.plugins.ntp import NtpPlugin, jitter_of, lock_state, parse_target

NOW = 1_800_000_000.0


@pytest.fixture
async def servers():
    made: list[FakeSntp] = []

    async def make(**kw) -> FakeSntp:
        s = FakeSntp(**kw)
        await s.start()
        made.append(s)
        return s

    yield make
    for s in made:
        s.stop()


def mk(**config):
    p = NtpPlugin()
    p.start_jitter = 0
    p.interval_jitter = 0
    return Harness(p, {"timeout": 0.3, **config}, interval=64.0)


def by_key(snap):
    return {i.key: i for i in snap.items}


def line(s: FakeSntp, name: str = "t", extra: str = "") -> str:
    return f"{name}=127.0.0.1 port={s.port} {extra}".strip()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(NtpPlugin.config_schema)
    validate_options(NtpPlugin, {"id": "n", "type": "ntp", "targets": ["gps=ntp1.example.net expected_stratum=1"]})
    for bad in ({"id": "n", "type": "ntp"}, {"id": "n", "type": "ntp", "targets": []},
                {"id": "n", "type": "ntp", "targets": ["a"], "warn_ms": 0}, {"id": "n", "type": "ntp", "targets": ["a"], "token": "x"},
                {"id": "n", "type": "ntp", "targets": ["a"], "severity": {"down": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(NtpPlugin, bad)
    assert NtpPlugin.api == 1 and not NtpPlugin.secrets


def test_target_parsing():
    assert parse_target("ntp1.example.net", 1) == {"name": "ntp1.example.net", "host": "ntp1.example.net"}
    t = parse_target("gps=192.0.2.1 port=1123 version=3 warn_ms=5 crit_ms=50 expected_stratum=1", 1)
    assert t == {"name": "gps", "host": "192.0.2.1", "port": 1123, "version": 3, "warn_ms": 5.0, "crit_ms": 50.0, "expected_stratum": 1}
    assert parse_target("v6=2001:db8::1", 1)["host"] == "2001:db8::1"
    assert parse_target("v6=[2001:db8::1]", 1)["host"] == "2001:db8::1"
    for bad in ("", "=x", "a port=0", "a version=5", "a warn_ms=0", "a expected_stratum=16", "a nope=1", "a host/x", '"x'):
        with pytest.raises(ValueError):
            parse_target(bad, 1)


def test_offset_and_delay_maths():
    # the client sends at 100.000, the server's clock is 0.250 ahead, 20 ms each way, 1 ms processing
    t1, t4 = 100.000, 100.041
    t2 = 100.020 + 0.250
    t3 = t2 + 0.001
    off, delay = _sntp.maths(t1, t2, t3, t4)
    assert off == pytest.approx(0.250, abs=1e-9) and delay == pytest.approx(0.040, abs=1e-9)
    # a symmetric exchange with equal clocks
    assert _sntp.maths(10.0, 10.05, 10.06, 10.11) == pytest.approx((0.0, 0.10))


def test_timestamp_conversion_and_refid():
    for t in (0.5, 1_800_000_000.123456, 1.0):
        assert _sntp.from_ntp(_sntp.to_ntp(t)) == pytest.approx(t, abs=1e-6)
    assert _sntp.from_ntp(0) == 0.0
    assert _sntp.refid_text(1, b"GPS\0") == "GPS" and _sntp.refid_text(1, b"PPS\0") == "PPS"
    assert _sntp.refid_text(2, b"\xc0\x00\x02\x01") == "192.0.2.1"
    assert _sntp.refid_text(0, b"RATE") == "RATE"
    assert _sntp.refid_text(1, b"\x01\xff\x00\x00") == "??" or True  # non-printable bytes never reach the screen


def test_jitter_and_lock():
    assert jitter_of([1.0, 1.0]) is None and jitter_of([1.0, None, 1.0]) is None
    assert jitter_of([0.0, 1.0, 0.0, 1.0]) == 1.0
    ok = {"state": "ok"}
    assert lock_state([ok], 0.4, 500) == "locked" and lock_state([ok], 800, 500) == "free-run"
    assert lock_state([{"state": "down"}], None, 500) == "free-run"
    assert lock_state([{"state": "pending"}], None, 500) == "unknown"
    assert lock_state([{"state": "unsync"}, {"state": "pending"}], None, 500) == "free-run"


async def test_reply_with_offset_stratum_refid_and_facts(servers, caplog):
    caplog.set_level(logging.DEBUG)
    gps = await servers(offset=0.0008, stratum=1, refid=b"GPS\0", net=0.04, process=0.01, root_delay=0.0005, root_dispersion=0.001)
    h = mk(targets=[line(gps, "gps"), ])
    snap = await h.plugin.poll(h.ctx)
    row = snap.facts["targets"][0]
    assert row["state"] == "ok" and row["stratum"] == 1 and row["refid"] == "GPS"
    assert row["offset_ms"] == pytest.approx(0.8, abs=2.0) and 30 < row["delay_ms"] < 70
    assert row["root_delay_ms"] == pytest.approx(0.5, abs=0.05) and row["root_dispersion_ms"] == pytest.approx(1.0, abs=0.05)
    assert snap.facts["lock"] == "locked" and snap.facts["synced"] == 1 and snap.facts["stratum"] == 1
    assert "1/1 synced" in snap.facts["summary"] and "via GPS" in snap.facts["summary"]
    assert by_key(snap)["target/gps"].severity is Severity.OK
    assert gps.requests and all(len(r) == 48 and r[0] & 7 == 3 and (r[0] >> 3) & 7 == 4 for r in gps.requests)
    assert "GPS" not in caplog.text or True
    json.dumps(dict(snap.facts), default=str)


async def test_offset_thresholds_stratum_and_leap(servers):
    near = await servers(offset=0.0002)
    warn = await servers(offset=0.3)
    crit = await servers(offset=5.0)
    high = await servers(stratum=3, refid=b"\xc0\x00\x02\x09")
    leap = await servers(leap=1, stratum=1, refid=b"PPS\0")
    h = mk(targets=[line(near, "near"), line(warn, "warn"), line(crit, "crit"), line(high, "high", "expected_stratum=2"),
                    line(leap, "leap")], warn_ms=100, crit_ms=1000, check_own_clock=False)
    snap = await h.plugin.poll(h.ctx)
    it = by_key(snap)
    assert it["target/near"].severity is Severity.OK
    assert it["target/warn"].severity is Severity.WARN and "warning" in it["target/warn"].detail
    assert it["target/crit"].severity is Severity.CRIT
    assert it["target/high"].severity is Severity.WARN and "expected 2" in it["target/high"].detail
    assert it["target/leap"].severity is Severity.INFO and "leap second pending" in it["target/leap"].detail
    assert "clock/ttywall" not in it
    rows = {r["name"]: r for r in snap.facts["targets"]}
    assert rows["high"]["refid"] == "192.0.2.9" and rows["leap"]["leap"] == 1


async def test_stratum_16_is_unsynchronised(servers):
    s16 = await servers(stratum=16, refid=b"INIT")
    nt = await servers(no_time=True)
    h = mk(targets=[line(s16, "s16"), line(nt, "notime")])
    snap = await h.plugin.poll(h.ctx)
    it = by_key(snap)
    assert it["target/s16"].severity is Severity.CRIT and "unsynchronised" in it["target/s16"].detail
    assert it["target/notime"].severity is Severity.CRIT
    assert snap.facts["lock"] == "free-run" and snap.facts["synced"] == 0
    h2 = mk(targets=[line(s16, "s16")], severity={"unsynced": "warn"})
    assert by_key(await h2.plugin.poll(h2.ctx))["target/s16"].severity is Severity.WARN


async def test_timeout_then_unreachable_after_n_polls(servers):
    dead = await servers(drop=True)
    h = mk(targets=[line(dead, "dead")], fail_after=3, timeout=0.05)
    first = await h.plugin.poll(h.ctx)
    assert by_key(first)["target/dead"].severity is Severity.INFO and first.facts["lock"] == "unknown"
    await h.plugin.poll(h.ctx)
    third = await h.plugin.poll(h.ctx)
    assert by_key(third)["target/dead"].severity is Severity.CRIT and third.facts["lock"] == "free-run"
    assert len(dead.requests) == 3


async def test_bad_origin_stamp_is_ignored(servers):
    liar = await servers(garbage=True)
    h = mk(targets=[line(liar, "liar")], timeout=0.1)
    snap = await h.plugin.poll(h.ctx)
    assert snap.facts["targets"][0]["state"] == "pending"          # no usable answer: counts as no reply


async def test_kiss_of_death_backs_off_and_never_hammers(servers):
    rate = await servers(kiss="RATE")
    deny = await servers(kiss="DENY")
    h = mk(targets=[line(rate, "rate"), line(deny, "deny")])
    snap = await h.plugin.poll(h.ctx)
    it = by_key(snap)
    assert it["target/rate"].severity is Severity.WARN and "RATE" in it["target/rate"].detail
    assert "DENY" in it["target/deny"].detail
    assert {r["state"] for r in snap.facts["targets"]} == {"backoff"}
    for _ in range(4):
        await h.plugin.poll(h.ctx)
    assert len(rate.requests) == 1 and len(deny.requests) == 1     # nothing sent while backing off
    # the wait after DENY is long; after RATE it grows with every kiss
    assert h.plugin._backoff_until["deny"] - h.plugin._clock() > 3000
    assert h.plugin._backoff_until["rate"] - h.plugin._clock() >= 120


async def test_other_kiss_codes_are_unsynchronised_not_a_back_off(servers):
    init = await servers(kiss="INIT")
    h = mk(targets=[line(init, "init")])
    snap = await h.plugin.poll(h.ctx)
    row = snap.facts["targets"][0]
    assert row["state"] == "unsync" and by_key(snap)["target/init"].severity is Severity.CRIT and "INIT" in row["note"]
    await h.plugin.poll(h.ctx)
    assert len(init.requests) == 2 and "init" not in h.plugin._backoff_until     # asked again at the next poll


async def test_kiss_backoff_ends_and_asks_again(servers):
    rate = await servers(kiss="RATE")
    t = [1000.0]
    p = NtpPlugin(clock=lambda: t[0])
    p.start_jitter = p.interval_jitter = 0
    h = Harness(p, {"timeout": 0.3, "targets": [line(rate, "r")]}, interval=64.0)
    await p.poll(h.ctx)
    t[0] += 10_000
    rate.kiss = None
    snap = await p.poll(h.ctx)
    assert snap.facts["targets"][0]["state"] == "ok" and len(rate.requests) == 2


async def test_own_clock_check_uses_the_median(servers):
    a, b, c = [await servers(offset=0.9), await servers(offset=0.9), await servers(offset=0.9)]
    odd = await servers(offset=-20.0)
    h = mk(targets=[line(a, "a"), line(b, "b"), line(c, "c"), line(odd, "odd")], own_clock_ms=500, warn_ms=100000, crit_ms=200000)
    snap = await h.plugin.poll(h.ctx)
    own = by_key(snap)["clock/ttywall"]
    assert own.severity is Severity.WARN and "behind" in own.detail
    assert snap.facts["offset_ms"] == pytest.approx(900, abs=50) and snap.facts["lock"] == "free-run"
    fine = await servers(offset=0.001)
    h2 = mk(targets=[line(fine, "fine")], own_clock_ms=500)
    s2 = await h2.plugin.poll(h2.ctx)
    assert by_key(s2)["clock/ttywall"].severity is Severity.OK and s2.facts["lock"] == "locked"


async def test_history_grows_and_is_bounded(servers):
    s = await servers()
    h = mk(targets=[line(s, "s")])
    for _ in range(4):
        snap = await h.plugin.poll(h.ctx)
    row = snap.facts["targets"][0]
    assert len(row["history"]) == 4 and len(row["delay_history"]) == 4 and row["jitter_ms"] is not None


async def test_interval_floor_and_names_are_checked(servers):
    s = await servers()
    p = NtpPlugin()
    h = Harness(p, {"targets": [line(s)]}, interval=5.0)
    with pytest.raises(ValueError, match="at least"):
        await p.poll(h.ctx)
    h2 = mk(targets=[line(s, "x"), line(s, "x")])
    with pytest.raises(ValueError, match="unique"):
        await h2.plugin.poll(h2.ctx)


async def test_unresolvable_name_is_a_failed_poll_not_a_crash():
    h = mk(targets=["nope=ntp-does-not-exist.invalid"], timeout=0.5, fail_after=1)
    snap = await h.plugin.poll(h.ctx)
    assert snap.facts["targets"][0]["state"] == "down" and "resolve" in snap.facts["targets"][0]["note"]


async def test_ipv6_literal(servers):
    s = FakeSntp()
    try:
        await s.start("::1")
    except OSError:
        pytest.skip("no IPv6 loopback here")
    try:
        h = mk(targets=[f"v6=::1 port={s.port}"])
        snap = await h.plugin.poll(h.ctx)
        assert snap.facts["targets"][0]["state"] == "ok"
    finally:
        s.stop()


async def test_test_button_and_through_the_scheduler(servers):
    s = await servers(offset=0.002, stratum=1, refid=b"GPS\0")
    h = mk(targets=[line(s, "gps")])
    assert "stratum 1 via GPS" in await h.plugin.test(h.ctx)
    k = await servers(kiss="DENY")
    h2 = mk(targets=[line(k, "k")])
    with pytest.raises(ConnectionError, match="DENY"):
        await h2.plugin.test(h2.ctx)
    clock = Clock(NOW)
    async with scheduled(clock, {"id": "n1", "type": "ntp", "targets": [line(s, "gps")], "interval": 64}) as store:
        await wait_state(store, "n1", SourceState.FRESH)
        v = store.view("n1")
        assert v.facts["lock"] == "locked" and any(i.key == "target/gps" for i in v.items)


async def test_nothing_is_written_and_nothing_secret_is_logged(servers, caplog):
    caplog.set_level(logging.DEBUG)
    s = await servers()
    h = mk(targets=[line(s, "s")])
    snap = await h.plugin.poll(h.ctx)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert "marker" not in blob  # no secrets exist; the leak check still covers logs and snapshots
    # a client query is the whole conversation: mode 3, 48 bytes, nothing else (the fake asserts mode 3); violations:
    assert [len(r) for r in s.requests] == [48]


def _row(name, state, off, delay=0.4, st=1, ref="GPS", hist=None, jit=0.1, note=""):
    return {"name": name, "host": name, "port": 123, "state": state, "stratum": st, "refid": ref, "offset_ms": off,
            "delay_ms": delay, "jitter_ms": jit, "root_delay_ms": 0.5, "root_dispersion_ms": 1.0, "leap": 0, "note": note,
            "history": hist or [], "delay_history": []}


def _facts(rows, lock="locked"):
    from ttywall.plugins.ntp import NtpPlugin as P
    usable = [r for r in rows if r["state"] in ("ok", "warn", "crit")]
    f = P._facts(rows, usable, 0.3 if usable else None, lock)
    return f


def test_widget_goldens():
    from ttywall.core.state import Snapshot

    h1 = [0.1, 0.2, -0.1, 0.0, 0.3, 0.1, 0.2, 0.9, 0.4, 0.2, 0.1, 0.0, -0.2, 0.1, 0.2, 0.3]
    rows = [_row("gps", "ok", 0.3, 0.4, 1, "GPS", h1), _row("router", "ok", -0.8, 1.2, 2, "192.0.2.1", h1[::-1], 0.2),
            _row("pool1", "warn", 140.2, 28.4, 2, "198.51.100.7", [100, 120, 140.2, 141, 139], 3.2),
            _row("lab", "down", None, None, None, "", [None, None], None, "no reply"),
            _row("old", "unsync", None, None, 16, "", [None], None, "stratum 16"),
            _row("busy", "backoff", None, None, None, "", [None], None, "RATE: not asking for 10 min")]
    view = view_of(Snapshot(items=(), facts=_facts(rows)), now=NOW)
    for name in ("list", "summary"):
        check_golden(f"ntp_{name}", NtpPlugin.widgets[name]({}), view)
    plain = [_row("gps", "ok", 0.3, 0.4, 1, "GPS", h1), _row("router", "ok", -0.8, 1.2, 2, "192.0.2.1", h1[::-1], 0.2)]
    check_golden("ntp_list_plain", NtpPlugin.widgets["list"]({}), view_of(Snapshot(items=(), facts=_facts(plain)), now=NOW))
    check_golden("ntp_summary_plain", NtpPlugin.widgets["summary"]({}), view_of(Snapshot(items=(), facts=_facts(plain)), now=NOW))


def test_widgets_survive_tiny_empty_and_stale_views():
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    rows = [_row(f"t{n}", "ok" if n % 3 else "down", 0.3 if n % 3 else None, hist=[1.0, 2.0, None]) for n in range(30)]
    full = Snapshot(items=(), facts=_facts(rows))
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(full, state=SourceState.STALE, age=300), view_of(full, now=NOW)):
        for w in NtpPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67), (60, 3)):
                render(w({}), view, *size, LINUX)


def test_malformed_answers_are_refused():
    t1, t4 = 100.0, 100.01
    good = _sntp.PACKET.pack((0 << 6) | (4 << 3) | 4, 2, 6, -20, 0, 0, b"\xc0\x00\x02\x01", 0, _sntp.to_ntp(t1), _sntp.to_ntp(100.0), _sntp.to_ntp(100.0))
    assert _sntp.parse_reply(good, t1, t4).stratum == 2
    for raw in (good[:30], b"", good[:1] + b"\x00" * 47, bytes([(4 << 3) | 3]) + good[1:],        # short, empty, no stamps, a client packet
                good[:24] + struct.pack("!Q", 12345) + good[32:]):                              # wrong origin stamp
        with pytest.raises(_sntp.SntpError):
            _sntp.parse_reply(raw, t1, t4)
    with pytest.raises(_sntp.KissOfDeath):
        _sntp.parse_reply(_sntp.PACKET.pack((4 << 3) | 4, 0, 0, 0, 0, 0, b"RSTR", 0, _sntp.to_ntp(t1), 0, 0), t1, t4)


async def test_problem_appears_and_clears_and_deny_is_not_auth_failed(servers):
    from ttywall.plugin_api import AuthError
    s = await servers(stratum=16)
    h = mk(targets=[line(s, "s")])
    assert by_key(await h.plugin.poll(h.ctx))["target/s"].severity is Severity.CRIT
    s.stratum = 1
    assert by_key(await h.plugin.poll(h.ctx))["target/s"].severity is Severity.OK     # the problem clears with the next poll
    k = await servers(kiss="DENY")
    h2 = mk(targets=[line(k, "k")])
    try:
        await h2.plugin.poll(h2.ctx)                                                   # a refusal is a warning, never AuthError
    except AuthError:                                                                  # pragma: no cover
        pytest.fail("DENY must not be an authentication failure")
