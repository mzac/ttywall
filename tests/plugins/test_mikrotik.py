"""mikrotik plugin against the fake RouterOS REST API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.mikrotik import FakeRouterOS, iface
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.mikrotik import MikrotikPlugin

PW = "synthetic-routeros-pw-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def ros():
    f = FakeRouterOS()
    await f.start()
    yield f
    await f.stop()


def make(ros: FakeRouterOS, password: str | None = PW, clock: Clock | None = None, **config):
    cfg = {"url": ros.url, "username": ros.user, **config}
    h = Harness(MikrotikPlugin(now=clock or Clock()), cfg, {"password": password} if password else {})
    return h


async def poll(ros: FakeRouterOS, password: str | None = PW, **config):
    h = make(ros, password, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(MikrotikPlugin.config_schema)
    validate_options(MikrotikPlugin, {"id": "r", "type": "mikrotik", "url": "https://router1.example.net",
                                      "username": "ttywall", "password_env": "R", "interfaces": ["ether*"],
                                      "verify": False, "interval": 30})
    for bad in ({"id": "r", "type": "mikrotik", "url": "https://x"},
                {"id": "r", "type": "mikrotik", "url": "https://x", "username": "u", "password": "clear"},
                {"id": "r", "type": "mikrotik", "url": "https://x", "username": "u", "severity": {"bgp_down": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(MikrotikPlugin, bad)
    assert MikrotikPlugin.api == 1 and set(MikrotikPlugin.secrets) == {"password"}


async def test_healthy_facts_and_everything_ok(ros):
    snap = await poll(ros)
    assert all(i.severity is Severity.OK for i in snap.items)
    k = by_key(snap)
    assert set(k) == {"cpu", "temp/temperature", "if/ether1", "if/ether2", "if/sfp-sfpplus1", "bgp/peer1",
                      "ospf/198.51.100.2@ether2"}  # ether8 is disabled
    f = snap.facts
    assert (f["cpu"], f["mem"], f["temperature"], f["if_up"], f["if_down"], f["bgp_up"], f["ospf_ok"]) == (
        7.0, 40.0, 42.0, 3, 0, 1, 1)
    assert (f["voltage"], f["dhcp_leases"]) == (24.0, 2)
    assert f["uptime"] == 604800 + 2 * 86400 + 3 * 3600 + 4 * 60 + 5 and "uplink" in k["if/ether1"].detail


async def test_interface_down_appears_and_clears_and_filters(ros):
    ros.interfaces = [iface("ether1", running=False), iface("ether2"), iface("bridge1", running=False, typ="bridge")]
    k = by_key(await poll(ros))
    assert k["if/ether1"].severity is Severity.WARN and k["if/bridge1"].severity is Severity.WARN
    k = by_key(await poll(ros, ignore=["bridge*"], severity={"interface_down": "crit"}))
    assert k["if/ether1"].severity is Severity.CRIT and "if/bridge1" not in k
    k = by_key(await poll(ros, interfaces=["ether2"]))
    assert set(k) >= {"if/ether2"} and "if/ether1" not in k
    ros.interfaces = [iface("ether1")]
    assert by_key(await poll(ros))["if/ether1"].severity is Severity.OK


async def test_flapping_from_the_link_down_counter(ros):
    clock = Clock()
    h = make(ros, clock=clock)
    try:
        async def step(downs: int, dt: float = 60):
            ros.interfaces = [iface("ether1", downs=downs)]
            clock.advance(dt)
            return by_key(await h.plugin.poll(h.ctx))["if/ether1"]

        assert (await step(10)).severity is Severity.OK  # first poll: no baseline
        assert (await step(11)).severity is Severity.OK
        item = await step(13)
        assert item.severity is Severity.WARN and "flapping: 3" in item.detail
        assert (await step(13, 700)).severity is Severity.OK  # the window moved on, the link is stable
        assert (await step(1)).severity is Severity.OK  # counter reset by a reboot
    finally:
        await h.sessions.close()


async def test_traffic_rates_from_the_byte_counters(ros):
    clock = Clock()
    h = make(ros, clock=clock)
    try:
        async def step(rx: int, tx: int, dt: float = 30):
            ros.interfaces = [iface("ether1", rx=rx, tx=tx)]
            clock.advance(dt)
            return by_key(await h.plugin.poll(h.ctx))["if/ether1"].labels

        assert "rx_bps" not in await step(1_000_000, 500_000)  # first poll: no baseline
        labels = await step(1_000_000 + 3_750_000, 500_000 + 375_000)
        assert (labels["rx_bps"], labels["tx_bps"]) == ("1000000", "100000")
        assert "rx_bps" not in await step(10, 10)  # counters reset (reboot)
        ros.interfaces = []
        clock.advance(30)
        await h.plugin.poll(h.ctx)
        assert h.plugin._bytes == {} and h.plugin._downs == {}  # removed interfaces are forgotten
    finally:
        await h.sessions.close()


async def test_info_severity_is_shown_as_info(ros):
    from ttywall.render.term import LINUX

    ros.bgp[0]["established"] = "false"
    view = view_of(await poll(ros, severity={"bgp_down": "info"}), now=NOW)
    assert "INFO" in render(MikrotikPlugin.widgets["routing"]({}), view, 80, 24, LINUX)


async def test_cpu_and_temperature_thresholds_both_health_forms(ros):
    ros.resource["cpu-load"] = "97"
    ros.health = {"temperature": "70", "cpu-temperature": "85", "voltage": "24"}  # RouterOS before 7.14
    k = by_key(await poll(ros))
    assert k["cpu"].severity is Severity.CRIT
    assert k["temp/temperature"].severity is Severity.WARN and k["temp/cpu-temperature"].severity is Severity.CRIT
    ros.resource["cpu-load"] = "85"
    ros.health = []
    snap = await poll(ros, cpu_warn=90, cpu_crit=99)
    assert by_key(snap)["cpu"].severity is Severity.OK and snap.facts["temperature"] is None


async def test_bgp_and_ospf_problems_appear_and_clear(ros):
    ros.bgp.append({"name": "peer2", "remote.address": "192.0.2.2", "remote.as": "64501", "established": "false",
                    "state": "active"})
    ros.bgp.append({"name": "peer3", "disabled": "true", "established": "false"})
    ros.ospf = [{"router-id": "198.51.100.2", "state": "ExStart", "interface": "ether2"},
                {"router-id": "198.51.100.3", "state": "2-Way", "interface": "ether2"}]
    snap = await poll(ros)
    k = by_key(snap)
    assert k["bgp/peer2"].severity is Severity.CRIT and k["bgp/peer2"].detail == "active" and "bgp/peer3" not in k
    assert k["ospf/198.51.100.2@ether2"].severity is Severity.WARN
    assert k["ospf/198.51.100.3@ether2"].severity is Severity.OK  # 2-Way between non-DR routers is normal
    assert (snap.facts["bgp_down"], snap.facts["ospf_bad"]) == (1, 1)
    ros.bgp[1]["established"] = "true"
    ros.ospf[0]["state"] = "Full"
    assert all(i.severity is Severity.OK for i in (await poll(ros)).items)


async def test_missing_routing_package_and_options(ros):
    ros.missing = {"/rest/routing/bgp/session", "/rest/routing/ospf/neighbor", "/rest/system/health",
                   "/rest/ip/dhcp-server/lease"}
    snap = await poll(ros)
    assert snap.facts["has_bgp"] is False and snap.facts["temperature"] is None and snap.facts["voltage"] is None
    assert snap.facts["dhcp_leases"] is None
    assert not any(i.key.startswith(("bgp/", "ospf/")) for i in snap.items)
    ros.missing = set()
    ros.requests.clear()
    await poll(ros, bgp=False, ospf=False, dhcp=False)
    assert not any("routing" in p or "dhcp" in p for _, p in ros.requests)


async def test_wrong_password_is_auth_error_without_the_secret(ros, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(ros, password="wrong-marker-pw-9999")
    assert "wrong-marker-pw-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(ros, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "r1", "type": "mikrotik", "url": ros.url, "username": ros.user, "password_env": "ROS_TEST_PW"}
    async with scheduled(Clock(), cfg, {"ROS_TEST_PW": "wrong-marker-pw-9999"}) as store:
        await wait_state(store, "r1", SourceState.AUTH_FAILED)
        assert "wrong-marker-pw-9999" not in (store.view("r1").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(ros):
    url = ros.url
    await ros.stop()
    cfg = {"id": "r1", "type": "mikrotik", "url": url, "username": "u", "password_env": "ROS_TEST_PW"}
    async with scheduled(Clock(), cfg, {"ROS_TEST_PW": PW}) as store:
        await wait_state(store, "r1", SourceState.FAILED)
        assert store.view("r1").status.last_error and not store.view("r1").items


async def test_malformed_answer_raises_nothing_invented(ros):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", "null"):
        ros.raw = raw
        with pytest.raises(ValueError):
            await poll(ros)
    ros.raw = None
    ros.resource["cpu-load"] = "lots"
    with pytest.raises(ValueError):
        await poll(ros)
    ros.resource["cpu-load"] = "5"
    ros.interfaces = ["x"]
    with pytest.raises(ValueError):
        await poll(ros)
    ros.interfaces = [{"running": "true"}]  # no name
    with pytest.raises(ValueError):
        await poll(ros)
    ros.interfaces, ros.status_override = [], 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(ros)


async def test_only_reads_and_secret_never_leaks(ros, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-ros-4242"
    ros.password = marker
    ros.interfaces = [iface("ether1", running=False)]
    snap = await poll(ros, password=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert ros.violations == [] and {m for m, _ in ros.requests} == {"GET"}
    assert {p for _, p in ros.requests} == {"/rest/system/resource", "/rest/system/health", "/rest/interface",
                                           "/rest/routing/bgp/session", "/rest/routing/ospf/neighbor",
                                           "/rest/ip/dhcp-server/lease?.proplist=status"}


async def test_tls_with_ca_file_and_verify_off(ros, tmp_path):
    from tests.plugins.fakes.base import self_signed

    ctx, cert = self_signed(tmp_path)
    await ros.stop()
    url = await ros.start(ssl_context=ctx)
    cfg = {"url": url, "username": ros.user}
    for extra in ({"ca_file": str(cert)}, {"verify": False}):
        h = Harness(MikrotikPlugin(), {**cfg, **extra}, {"password": PW})
        try:
            assert (await h.plugin.poll(h.ctx)).facts["board"] == "RB5009UG+S+"
        finally:
            await h.sessions.close()


async def test_test_method(ros):
    h = make(ros)
    try:
        assert await h.plugin.test(h.ctx) == "connected; RouterOS 7.14.3 (stable) on RB5009UG+S+"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(ros):
    ros.resource["cpu-load"] = "91"
    ros.health = [{"name": "temperature", "value": "72", "type": "C"}, {"name": "voltage", "value": "24.1", "type": "V"}]
    ros.bgp.append({"name": "peer2", "remote.address": "192.0.2.2", "established": "false", "state": "active"})
    ros.ospf = [{"router-id": "198.51.100.2", "state": "Full", "interface": "ether3"}]
    clock = Clock()
    h = make(ros, clock=clock)
    try:
        for k in (0, 1):  # two polls: the traffic rates need a baseline
            ros.interfaces = [iface("ether1", comment="uplink", rx=k * 3_456_000_000, tx=k * 412_000_000),
                              iface("ether2", running=False), iface("ether3", rx=k * 9_000_000, tx=k * 1_200_000),
                              iface("sfp-sfpplus1", rx=k * 37_500_000_000, tx=k * 30_000_000_000)]
            clock.advance(30)
            snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    view = view_of(snap, now=NOW)
    for name in ("health", "interfaces", "routing", "problems"):
        check_golden(f"mikrotik_{name}", MikrotikPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(ros):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(ros)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in MikrotikPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_traffic_graph_samples_between_polls(ros, monkeypatch):
    import asyncio

    from ttywall.plugins import _rates as R

    clock = Clock()
    real_sleep, octets = asyncio.sleep, [0]

    async def sleep(seconds, *args):
        if seconds >= 1:
            clock.advance(seconds)
            octets[0] += int(seconds) * 125_000                        # 1 Mbit/s
            ros.interfaces = [dict(iface("ether1"), **{"rx-byte": str(octets[0]), "tx-byte": "0"})]
            seconds = 0
        await real_sleep(seconds, *args)

    ros.interfaces = [dict(iface("ether1"), **{"rx-byte": "0", "tx-byte": "0"})]
    monkeypatch.setattr(R.asyncio, "sleep", sleep)
    h = make(ros, clock=clock, graphs=["wan=ether*"], sample_interval=5)
    h.ctx.interval = 30.0
    try:
        h.start()
        await h.until(lambda: len(h.snaps) > 8)
        part = h.snaps[1]
        assert part.partial and part.items == ()
        rx = next(s for s in h.snaps[-1].series if s.name == "wan.rx")
        assert rx.points and {v for _t, v in rx.points} == {1_000_000}
    finally:
        await h.stop()
