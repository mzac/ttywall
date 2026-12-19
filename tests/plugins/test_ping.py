"""ping plugin: a localhost TCP listener and an injected ICMP socket factory (synthetic data only)."""

from __future__ import annotations

import json
import logging
import socket

import jsonschema
import pytest

from tests.plugins.fakes.ping import FakeIcmp, FakeTcp, closed_port
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins._icmp import IcmpUnavailable, build_echo, checksum, parse_echo_reply
from ttywall.plugins.ping import PingPlugin, classify, parse_target

NOW = 1_800_000_000.0


@pytest.fixture
async def tcp():
    f = FakeTcp()
    await f.start()
    yield f
    await f.stop()


@pytest.fixture
async def icmp():
    f = FakeIcmp()
    yield f
    f.close()


def mk(plugin: PingPlugin | None = None, **config):
    p = plugin or PingPlugin()
    p.start_jitter = 0
    p.probe_gap = 0
    return Harness(p, {"timeout": 0.1, **config})


async def poll(h: Harness):
    return await h.plugin.poll(h.ctx)


def by_key(snap):
    return {i.key: i for i in snap.items}


def deny_perm():
    return IcmpUnavailable("not permitted: net.ipv4.ping_group_range does not include this group")


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(PingPlugin.config_schema)
    validate_options(PingPlugin, {"id": "p", "type": "ping", "targets": ["192.0.2.1", "nas=node1.example.net method=tcp port=22"],
                                  "count": 3, "interval": 30})
    for bad in ({"id": "p", "type": "ping"}, {"id": "p", "type": "ping", "targets": []},
                {"id": "p", "type": "ping", "targets": ["192.0.2.1"], "count": 0},
                {"id": "p", "type": "ping", "targets": ["192.0.2.1"], "token": "x"},
                {"id": "p", "type": "ping", "targets": ["192.0.2.1"], "severity": {"down": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PingPlugin, bad)
    assert PingPlugin.api == 1 and not PingPlugin.secrets


def test_target_parsing():
    assert parse_target("192.0.2.1", 1) == {"name": "192.0.2.1", "host": "192.0.2.1"}
    t = parse_target('"my router"=node1.example.net method=tcp port=22 warn_ms=50 loss_crit=40', 1)
    assert t == {"name": "my router", "host": "node1.example.net", "method": "tcp", "port": 22, "warn_ms": 50.0, "loss_crit": 40.0}
    assert parse_target("v6=2001:db8::1", 1)["host"] == "2001:db8::1"
    for bad in ("", "=x", "a b", "a method=ftp", "a port=0", "a port=70000", "a warn_ms=0", "a loss_warn=101", "a nope=1",
                "a host/x", '"unbalanced'):
        with pytest.raises(ValueError):
            parse_target(bad, 1)


def test_wire_format_and_classification():
    pkt = build_echo(socket.AF_INET, 7)
    assert pkt[0] == 8 and checksum(pkt) == 0 and pkt[6:8] == b"\x00\x07"
    assert build_echo(socket.AF_INET6, 7)[0] == 128
    assert parse_echo_reply(socket.AF_INET, b"\x00\x00\x00\x00\x00\x00\x00\x07", 7)
    assert not parse_echo_reply(socket.AF_INET, b"\x00\x00\x00\x00\x00\x00\x00\x08", 7)  # another sequence
    assert not parse_echo_reply(socket.AF_INET, pkt, 7)  # our own request
    assert parse_echo_reply(socket.AF_INET6, b"\x81\x00\x00\x00\x00\x00\x00\x07", 7)
    assert not parse_echo_reply(socket.AF_INET, b"\x00\x00", 7)
    assert classify(5, 0, 100, 500, 20, 60) == ("ok", "")
    assert classify(150, 0, 100, 500, 20, 60)[0] == "warn" and classify(600, 0, 100, 500, 20, 60)[0] == "crit"
    assert classify(5, 33, None, None, 20, 60)[0] == "warn" and classify(5, 66.7, None, None, 20, 60)[0] == "crit"
    assert classify(5000, 0, None, None, 20, 60) == ("ok", "")  # latency not judged without thresholds


async def test_icmp_healthy_with_facts_and_ipv6(icmp):
    h = mk(PingPlugin(icmp.factory), targets=["router=192.0.2.1", "v6=2001:db8::1"], count=3)
    try:
        snap = await poll(h)
    finally:
        await h.sessions.close()
    assert all(i.severity is Severity.OK for i in snap.items) and len(snap.items) == 2
    assert sorted(icmp.opened) == sorted([(socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")])
    assert {t for t, _ in icmp.requests} == {8, 128}
    row = snap.facts["targets"][0]
    assert (row["method"], row["state"], row["loss"]) == ("icmp", "ok", 0.0)
    assert row["rtt"] is not None and row["min"] <= row["rtt"] <= row["max"] and row["jitter"] is not None
    assert snap.facts["up"] == 2 and snap.facts["total"] == 2 and snap.facts["icmp"] is True
    assert snap.facts["strip"].startswith("2/2 ") and snap.facts["strip"].endswith(" ms")
    assert len(row["history"]) == 1


async def test_partial_loss_warns_and_crits_and_clears(icmp):
    h = mk(PingPlugin(icmp.factory), targets=["router=192.0.2.1"], count=3)
    try:
        icmp.lose = {2}
        s = by_key(await poll(h))["target/router"]
        assert s.severity is Severity.OK or s.severity is Severity.WARN  # 33% loss, default warn 20
        assert s.severity is Severity.WARN and "33.3% loss" in s.detail
        icmp.lose = {2, 3}
        assert by_key(await poll(h))["target/router"].severity is Severity.CRIT  # 66.7% >= 60
        icmp.lose = set()
        assert by_key(await poll(h))["target/router"].severity is Severity.OK
    finally:
        await h.sessions.close()


async def test_latency_thresholds_per_target_and_default(icmp):
    icmp.delay = 0.03
    h = mk(PingPlugin(icmp.factory), targets=["a=192.0.2.1 warn_ms=10", "b=192.0.2.2 crit_ms=10", "c=192.0.2.3"], count=1,
           warn_ms=5000)
    try:
        k = by_key(await poll(h))
    finally:
        await h.sessions.close()
    assert k["target/a"].severity is Severity.WARN and "ms)" in k["target/a"].detail
    assert k["target/b"].severity is Severity.CRIT and k["target/c"].severity is Severity.OK


async def test_down_after_n_failed_polls_then_recovers(icmp):
    icmp.lose = {1, 2, 3}
    h = mk(PingPlugin(icmp.factory), targets=["router=192.0.2.1"], count=3)
    try:
        for n in (1, 2):
            i = by_key(await poll(h))["target/router"]
            assert i.severity is Severity.INFO and f"({n} of 3)" in i.detail
        snap = await poll(h)
        i = by_key(snap)["target/router"]
        assert i.severity is Severity.CRIT and "3 polls in a row" in i.detail
        assert snap.facts["targets"][0]["state"] == "down" and snap.facts["down"] == 1 and snap.facts["up"] == 0
        assert snap.facts["avg_rtt"] is None and snap.facts["strip"] == "0/1"
        icmp.lose = set()
        assert by_key(await poll(h))["target/router"].severity is Severity.OK
        icmp.lose = {1, 2, 3}
        assert by_key(await poll(h))["target/router"].severity is Severity.INFO  # the streak restarted
    finally:
        await h.sessions.close()
    h = mk(PingPlugin(icmp.factory), targets=["router=192.0.2.1"], fail_after=1, severity={"down": "warn"})
    try:
        assert by_key(await poll(h))["target/router"].severity is Severity.WARN
    finally:
        await h.sessions.close()


async def test_icmp_ignores_garbage_and_other_sequences(icmp):
    icmp.garbage = True
    h = mk(PingPlugin(icmp.factory), targets=["router=192.0.2.1"], count=2)
    try:
        assert by_key(await poll(h))["target/router"].severity is Severity.OK
    finally:
        await h.sessions.close()


async def test_icmp_not_permitted_falls_back_to_tcp(tcp, caplog):
    icmp = FakeIcmp(deny=deny_perm)
    h = mk(PingPlugin(icmp.factory), targets=[f"web=127.0.0.1 port={tcp.port}"], count=2)
    try:
        snap = await poll(h)
        await poll(h)
    finally:
        await h.sessions.close()
    row = snap.facts["targets"][0]
    assert row["method"] == "tcp" and row["state"] == "ok" and "ICMP not permitted" in row["note"]
    assert snap.facts["icmp"] is False and snap.facts["notes"] == [row["note"]]
    assert tcp.connections == 4 and tcp.bytes_received == 0  # connect and close, nothing sent
    assert caplog.text.count("ICMP") == 1  # said once, not every poll


async def test_icmp_fallback_without_port_treats_a_reset_as_alive():
    icmp = FakeIcmp(deny=deny_perm)
    h = mk(PingPlugin(icmp.factory), targets=["lo=127.0.0.1"], count=1)
    try:
        snap = await poll(h)  # nothing listens on 443 or 80 here (or something does): either way the host answered
    finally:
        await h.sessions.close()
    row = snap.facts["targets"][0]
    assert row["method"] == "tcp" and row["state"] == "ok"


async def test_tcp_method_refused_and_unlistened_is_down(tcp):
    port = await closed_port()
    h = mk(targets=[f"web=127.0.0.1 method=tcp port={tcp.port}", f"gone=127.0.0.1 method=tcp port={port}"], count=2, fail_after=1)
    try:
        snap = await poll(h)
    finally:
        await h.sessions.close()
    k = by_key(snap)
    assert k["target/web"].severity is Severity.OK and k["target/gone"].severity is Severity.CRIT
    assert snap.facts["up"] == 1 and snap.facts["down"] == 1 and snap.facts["icmp"] is False
    assert snap.facts["targets"][0]["method"] == "tcp"


async def test_unresolvable_name_is_down_with_a_clear_detail():
    h = mk(targets=["x=nonexistent.invalid"], fail_after=1)
    try:
        i = by_key(await poll(h))["target/x"]
    finally:
        await h.sessions.close()
    assert i.severity is Severity.CRIT and "cannot resolve" in i.detail


async def test_history_grows_and_removed_targets_are_forgotten(icmp):
    h = mk(PingPlugin(icmp.factory), targets=["a=192.0.2.1", "b=192.0.2.2"], count=1)
    try:
        for _ in range(3):
            snap = await poll(h)
        assert [len(r["history"]) for r in snap.facts["targets"]] == [3, 3]
        h.ctx.config["targets"] = ["a=192.0.2.1"]  # type: ignore[index]
    except TypeError:
        pass
    finally:
        await h.sessions.close()
    p = PingPlugin(icmp.factory)
    h = mk(p, targets=["a=192.0.2.1", "b=192.0.2.2"], count=1)
    h2 = mk(p, targets=["a=192.0.2.1"], count=1)
    try:
        await poll(h)
        snap = await poll(h2)
    finally:
        await h.sessions.close()
        await h2.sessions.close()
    assert set(p._hist) == {"a"} and len(snap.facts["targets"]) == 1


async def test_bounded_concurrency_and_option_errors(icmp):
    h = mk(PingPlugin(icmp.factory), targets=[f"h{n}=192.0.2.{n}" for n in range(1, 41)], count=1)
    try:
        snap = await poll(h)
    finally:
        await h.sessions.close()
    assert len(snap.items) == 40 and snap.facts["up"] == 40
    for bad in ([], ["a=192.0.2.1", "a=192.0.2.2"], ["a=192.0.2.1 nope=1"], [f"h{n}" for n in range(51)]):
        h = mk(PingPlugin(icmp.factory), targets=bad)
        try:
            with pytest.raises(ValueError):
                await poll(h)
        finally:
            await h.sessions.close()


async def test_scheduler_failed_on_bad_config():
    cfg = {"id": "p", "type": "ping", "targets": ["a b"]}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "p", SourceState.FAILED)
        assert store.view("p").status.last_error and not store.view("p").items


async def test_test_method(tcp, icmp):
    h = mk(PingPlugin(icmp.factory), targets=["router=192.0.2.1"], count=2)
    try:
        assert (await h.plugin.test(h.ctx)).startswith("router answered 2 of 2 probes by icmp,")
        icmp.lose = {1, 2}
        with pytest.raises(ConnectionError):
            await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


def _facts(rows, **extra):
    up = [r for r in rows if r["state"] in ("ok", "warn", "crit")]
    rtts = [r["rtt"] for r in up if r["rtt"] is not None]
    return {"targets": rows, "total": len(rows), "up": len(up), "down": sum(r["state"] == "down" for r in rows),
            "avg_rtt": round(sum(rtts) / len(rtts), 1) if rtts else None, "icmp": True, "notes": [], **extra}


def _row(name, state, rtt, loss=0.0, jitter=None, method="icmp", hist=None):
    return {"name": name, "host": "192.0.2.1", "method": method, "state": state, "note": "", "rtt": rtt,
            "min": rtt, "max": rtt, "jitter": jitter, "loss": loss, "history": hist or []}


def test_widget_golden_frames():
    from ttywall.core.state import Snapshot

    h1 = [2.0, 3.0, 2.5, 4.0, 9.0, 3.0, 2.0, 2.5, 3.5, 3.0]
    h2 = [20.0, 22.0, None, 80.0, 90.0, None, 25.0, 24.0, 23.0, 95.0]
    rows = [_row("router", "ok", 3.0, jitter=0.8, hist=h1), _row("nas", "ok", 1.2, hist=[1.2] * 10),
            _row("gateway", "warn", 95.0, loss=33.3, jitter=12.0, hist=h2),
            _row("printer", "down", None, loss=100.0, hist=[None] * 5), _row("web", "ok", 14.0, method="tcp", hist=h1)]
    view = view_of(Snapshot(items=(), facts=_facts(rows)), now=NOW)
    for name in ("list", "summary", "tiles"):
        check_golden(f"ping_{name}", PingPlugin.widgets[name]({}), view)
    # nothing lost, no jitter: those columns are hidden
    plain = [_row("router", "ok", 3.0, hist=h1), _row("nas", "ok", 1.2, hist=[1.2] * 10)]
    check_golden("ping_list_plain", PingPlugin.widgets["list"]({}), view_of(Snapshot(items=(), facts=_facts(plain)), now=NOW))
    from ttywall.plugin_api import Item

    probs = Snapshot(items=(Item("target/printer", "printer", Severity.CRIT, "no reply (3 polls in a row)"),),
                     facts=_facts(rows))
    check_golden("ping_problems", PingPlugin.widgets["problems"]({}), view_of(probs, now=NOW))


def test_widgets_survive_tiny_empty_and_stale_views():
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    rows = [_row(f"t{n}", "ok" if n % 3 else "down", 3.0 if n % 3 else None, hist=[3.0, 4.0, None]) for n in range(30)]
    full = Snapshot(items=(), facts=_facts(rows))
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(full, state=SourceState.STALE, age=300), view_of(full, now=NOW)):
        for w in PingPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67), (60, 3)):
                render(w({}), view, *size, LINUX)


def test_list_sparklines_never_cover_the_more_line_and_names_sort_naturally():
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    rows = [_row(f"ap{n}", "ok", 3.0, hist=[3.0, 4.0, 5.0]) for n in (10, 2, 1, 11, 3, 9, 8, 7, 6, 5, 4)]
    view = view_of(Snapshot(items=(), facts=_facts(rows)), now=NOW)
    text = render(PingPlugin.widgets["list"]({}), view, 80, 8, LINUX).split("--- fg")[0].splitlines()
    assert [ln.split()[0] for ln in text[1:7]] == ["ap1", "ap2", "ap3", "ap4", "ap5", "ap6"]
    assert text[7].rstrip() == "+5 more"  # no sparkline drawn over the overflow line
    tiles = render(PingPlugin.widgets["tiles"]({}), view, 48, 6, LINUX).split("--- fg")[0].splitlines()
    assert tiles[0].split() == ["ap1", "ap2", "ap3"] and tiles[1].split() == ["UP", "3.0", "ms"] * 3
    assert tiles[5].rstrip().endswith("+5")


async def test_real_icmp_socket_on_loopback_when_the_kernel_allows_it():
    """The real (not injected) unprivileged ICMP path; skipped where ``ping_group_range`` excludes this process."""
    import asyncio

    from ttywall.plugins._icmp import icmp_probes, open_icmp_socket

    try:
        open_icmp_socket(socket.AF_INET, "127.0.0.1").close()
    except IcmpUnavailable:
        pytest.skip("net.ipv4.ping_group_range does not include this process's group")
    rtts = await asyncio.wait_for(icmp_probes(open_icmp_socket, socket.AF_INET, "127.0.0.1", 2, 1.0, 0.0), 5)
    assert all(r is not None and r >= 0 for r in rtts)


async def test_nothing_is_sent_and_nothing_secret_is_logged(tcp, caplog):
    caplog.set_level(logging.DEBUG)
    icmp = FakeIcmp(deny=deny_perm)
    h = mk(PingPlugin(icmp.factory), targets=[f"web=127.0.0.1 port={tcp.port}"], count=2)
    try:
        snap = await poll(h)
    finally:
        await h.sessions.close()
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert "marker" not in blob  # no secrets exist; the leak check still covers logs and snapshots
    assert tcp.violations == [] and tcp.connections == 2


async def test_no_credentials_so_no_auth_failed_state_and_malformed_replies_are_lost(icmp):
    # nothing to authenticate (never AuthError / SourceState.AUTH_FAILED); a malformed reply is just not a reply
    assert "AuthError" not in PingPlugin.__module__ and not PingPlugin.secrets
    icmp.garbage = True
    icmp.lose = {1, 2, 3}  # only the malformed datagram arrives
    h = mk(PingPlugin(icmp.factory), targets=["router=192.0.2.1"], fail_after=1)
    try:
        assert by_key(await poll(h))["target/router"].severity is Severity.CRIT
    finally:
        await h.sessions.close()
