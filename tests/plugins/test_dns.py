"""dns plugin against a fake resolver on a local UDP port (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.dns import FakeDNS
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.dns import DnsPlugin, build_query, parse_name, parse_resolver, parse_response

NOW = 1_800_000_000.0


@pytest.fixture
async def dns():
    f = FakeDNS()
    await f.start()
    yield f
    await f.stop()


def mk(*servers: FakeDNS, **config):
    cfg = {"resolvers": [s.addr for s in servers], "names": ["example.com"], "timeout": 0.3, **config}
    return Harness(DnsPlugin(), cfg)


async def poll(dns: FakeDNS, **config):
    h = mk(dns, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(DnsPlugin.config_schema)
    validate_options(DnsPlugin, {"id": "d", "type": "dns", "resolvers": ["192.0.2.53", "[2001:db8::53]:53"],
                                 "names": ["example.com", "nas.example.net=192.0.2.10"], "interval": 60})
    for bad in ({"id": "d", "type": "dns"}, {"id": "d", "type": "dns", "resolvers": [], "names": ["a.example.com"]},
                {"id": "d", "type": "dns", "resolvers": ["192.0.2.53"], "names": ["a.example.com"], "token": "x"},
                {"id": "d", "type": "dns", "resolvers": ["192.0.2.53"], "names": ["a"], "severity": {"slow": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(DnsPlugin, bad)
    assert DnsPlugin.api == 1 and not DnsPlugin.secrets


def test_option_parsing():
    assert parse_resolver("192.0.2.53") == ("192.0.2.53", 53)
    assert parse_resolver("192.0.2.53:5353") == ("192.0.2.53", 5353)
    assert parse_resolver("[2001:db8::53]:53") == ("2001:db8::53", 53)
    assert parse_resolver("2001:db8::53") == ("2001:db8::53", 53)
    for bad in ("", "x:abc", "192.0.2.1:0", "192.0.2.1:70000", "a b", "[::1]x"):
        with pytest.raises(ValueError):
            parse_resolver(bad)
    assert parse_name("nas.example.net=192.0.2.10") == ("nas.example.net", "192.0.2.10")
    for bad in ("", "a..b", "x" * 64 + ".example.com", "ex ample.com", "a.example.com=notanip", "caf\u00e9.example.com"):
        with pytest.raises(ValueError):
            parse_name(bad)


def test_query_and_response_wire_format():
    q = build_query(0x1234, "Example.com.", 1)
    assert q[:4] == b"\x12\x34\x01\x00" and q[12:].startswith(b"\x07Example\x03com\x00") and q.endswith(b"\x00\x01\x00\x01")
    with pytest.raises(ValueError):
        parse_response(b"\x12\x34", 0x1234)
    with pytest.raises(ValueError):  # compression loop / truncated record must not hang or read past the end
        parse_response(b"\x12\x34\x81\x80\x00\x00\x00\x05\x00\x00\x00\x00" + b"\xc0\x0c" * 3, 0x1234)
    with pytest.raises(ValueError):
        parse_response(build_query(1, "a.example.com", 1), 1)  # a question, not an answer


async def test_healthy_probes_and_facts(dns):
    snap = await poll(dns, names=["example.com", "nas.example.net=192.0.2.10"])
    assert all(i.severity is Severity.OK for i in snap.items) and len(snap.items) == 2
    row = snap.facts["resolvers"][0]
    assert (row["probes"], row["answered"], row["ok"]) == (2, 2, 2) and row["ms"] is not None
    assert by_key(snap)[f"probe/{dns.addr}/example.com"].detail.startswith("198.51.100.7 in ")
    assert dns.violations == [] and {q for _, q in dns.requests} == {1}


async def test_aaaa_when_the_expected_address_is_ipv6(dns):
    dns.records["v6.example.net"] = ["2001:db8::7"]
    snap = await poll(dns, names=["v6.example.net=2001:db8::7"])
    assert snap.items[0].severity is Severity.OK and dns.requests == [("v6.example.net", 28)]


async def test_silence_three_times_in_a_row_is_critical_and_clears(dns):
    dns.drop = {"*"}
    h = mk(dns, slow_ms=500)
    try:
        for n in (1, 2):
            i = (await h.plugin.poll(h.ctx)).items[0]
            assert i.severity is Severity.INFO and f"({n} of 3)" in i.detail  # not a problem yet
        i = (await h.plugin.poll(h.ctx)).items[0]
        assert i.severity is Severity.CRIT and "3 times in a row" in i.detail
        dns.drop = set()
        assert (await h.plugin.poll(h.ctx)).items[0].severity is Severity.OK  # cleared
        dns.drop = {"*"}
        assert (await h.plugin.poll(h.ctx)).items[0].severity is Severity.INFO  # the streak restarted
    finally:
        await h.sessions.close()
    snap = await poll(dns, fail_after=1, severity={"no_answer": "warn"})
    assert snap.items[0].severity is Severity.WARN and snap.facts["resolvers"][0]["answered"] == 0


async def test_servfail_nxdomain_and_wrong_answer_warn_and_clear(dns):
    dns.rcode["example.com"] = 2
    s = (await poll(dns)).items[0]
    assert s.severity is Severity.WARN and s.detail == "SERVFAIL"
    dns.rcode.clear()
    dns.records["example.com"] = ["203.0.113.99"]
    s = (await poll(dns, names=["example.com=198.51.100.7"])).items[0]
    assert s.severity is Severity.WARN and s.detail == "wrong answer: 203.0.113.99"
    assert (await poll(dns, names=["example.com=203.0.113.99"])).items[0].severity is Severity.OK
    assert (await poll(dns, names=["missing.example.com"])).items[0].detail == "NXDOMAIN"
    assert (await poll(dns, severity={"error": "crit"}, names=["missing.example.com"])).items[0].severity is Severity.CRIT


async def test_slow_answer_is_info(dns):
    dns.delay = 0.05
    s = (await poll(dns, slow_ms=10)).items[0]
    assert s.severity is Severity.INFO and s.detail.startswith("slow:")
    assert (await poll(dns, slow_ms=10, severity={"slow": "warn"})).items[0].severity is Severity.WARN


async def test_two_resolvers_one_down(dns):
    other = FakeDNS()
    await other.start()
    try:
        other.drop = {"*"}
        h = mk(dns, other, fail_after=1)
        try:
            snap = await h.plugin.poll(h.ctx)
        finally:
            await h.sessions.close()
        k = by_key(snap)
        assert k[f"probe/{dns.addr}/example.com"].severity is Severity.OK
        assert k[f"probe/{other.addr}/example.com"].severity is Severity.CRIT
        assert [r["answered"] for r in snap.facts["resolvers"]] == [1, 0] and snap.facts["failing"] == 1
    finally:
        await other.stop()


async def test_garbage_and_wrong_id_are_not_trusted(dns):
    dns.garbage = True
    s = (await poll(dns)).items[0]
    assert s.severity is Severity.WARN and s.detail == "malformed answer"
    dns.garbage, dns.wrong_id = False, True
    assert (await poll(dns)).items[0].detail == "malformed answer"


async def test_scheduler_failed_on_bad_config_and_unreachable_resolver_is_a_probe_result(dns):
    cfg = {"id": "d", "type": "dns", "resolvers": ["a b"], "names": ["example.com"]}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "d", SourceState.FAILED)
        assert store.view("d").status.last_error and not store.view("d").items
    # a closed port answers ICMP unreachable: still a silent resolver, never an exception
    addr = dns.addr
    await dns.stop()
    snap = await poll(dns, resolvers=[addr], fail_after=1)
    assert snap.items[0].severity is Severity.CRIT and snap.items[0].detail.startswith("no answer")


async def test_too_many_probes_and_missing_options(dns):
    with pytest.raises(ValueError, match="at most"):
        await poll(dns, resolvers=[dns.addr] * 3, names=[f"h{n}.example.com" for n in range(14)])
    with pytest.raises(ValueError):
        await poll(dns, names=[])


async def test_only_standard_queries_and_nothing_secret_logged(dns, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(dns, names=["example.com", "nas.example.net=192.0.2.10"])
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert "marker" not in blob  # no secrets exist; the leak check still covers logs and snapshots
    assert dns.violations == [] and {q for _, q in dns.requests} == {1}  # one A question per name, nothing else
    assert len(dns.requests) == 2


async def test_test_method(dns):
    h = mk(dns)
    try:
        assert (await h.plugin.test(h.ctx)).startswith(f"{dns.addr} answered example.com: 198.51.100.7 in ")
        dns.drop = {"*"}
        with pytest.raises(ConnectionError):
            await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(dns):
    other = FakeDNS()
    await other.start()
    other.rcode["example.com"] = 2
    try:
        h = mk(dns, other, names=["example.com", "nas.example.net=192.0.2.10"], fail_after=1)
        try:
            snap = await h.plugin.poll(h.ctx)
        finally:
            await h.sessions.close()
    finally:
        await other.stop()
    snap = _normalise(snap)
    view = view_of(snap, now=NOW)
    for name in ("summary", "probes", "problems"):
        check_golden(f"dns_{name}", DnsPlugin.widgets[name]({}), view)


def _normalise(snap):
    """Ports and timings are random: replace them so the golden frames are stable."""
    from dataclasses import replace
    from ttywall.core.state import Snapshot

    names = {}
    items = []
    for i in snap.items:
        res = i.labels["resolver"]
        new = names.setdefault(res, f"192.0.2.{53 + len(names)}")
        detail = i.detail
        if " in " in detail:
            detail = detail.split(" in ")[0] + " in 3 ms"
        items.append(replace(i, key=i.key.replace(res, new), title=i.title.replace(res, new), detail=detail,
                             labels={**i.labels, "resolver": new}))
    rows = [{**r, "resolver": names[r["resolver"]], "ms": 3.0 if r["ms"] is not None else None} for r in snap.facts["resolvers"]]
    return Snapshot(items=tuple(items), facts={**snap.facts, "resolvers": rows})


async def test_widgets_survive_tiny_empty_and_stale_views(dns):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(dns)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in DnsPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_no_credentials_so_no_auth_failed_state(dns):
    # a refusing resolver (REFUSED) is a warning on a probe, never AuthError / SourceState.AUTH_FAILED
    dns.rcode["example.com"] = 5
    s = (await poll(dns)).items[0]
    assert s.severity is Severity.WARN and s.detail == "REFUSED"
    assert "AuthError" not in DnsPlugin.__module__ and not DnsPlugin.secrets
