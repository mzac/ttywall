"""unifi plugin against the fake gateway (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.base import self_signed
from tests.plugins.fakes.unifi import FakeUnifi
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_for, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.unifi import UnifiPlugin

KEY = "synthetic-unifi-key-0001"


@pytest.fixture
async def gw():
    f = FakeUnifi(KEY)
    await f.start()
    yield f
    await f.stop()


class Run:
    """The plugin's ``run`` in a task with an injected clock; ``step`` advances the clock and waits for a full cycle."""

    def __init__(self, gw: FakeUnifi, key: str = KEY, **config) -> None:
        self.clock = Clock(1000.0)
        self.h = Harness(UnifiPlugin(now=self.clock), {"url": gw.url, **config}, {"api_key": key}, interval=0.02)

    async def __aenter__(self) -> "Run":
        self.h.start()
        await self.h.until(lambda: self.h.snaps)
        return self

    async def __aexit__(self, *a) -> None:
        await self.h.stop()

    async def step(self, dt: float = 60.0, cycles: int = 2) -> None:
        n = len(self.h.snaps) + len(self.h.statuses)
        self.clock.advance(dt)
        await self.h.until(lambda: len(self.h.snaps) + len(self.h.statuses) >= n + cycles)

    def sev(self, key: str):
        i = self.h.item(key)
        return None if i is None else i.severity


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(UnifiPlugin.config_schema)
    validate_options(UnifiPlugin, {"id": "u", "type": "unifi", "url": "https://gw.example.com", "api": "integration",
                                   "api_key_env": "UNIFI_KEY", "fingerprint": "ab" * 32, "interval": 10})
    for bad in ({"id": "u", "type": "unifi"}, {"id": "u", "type": "unifi", "url": "https://x", "api": "v3"},
                {"id": "u", "type": "unifi", "url": "https://x", "api_key": "clear text"},
                {"id": "u", "type": "unifi", "url": "https://x", "device_interval": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(UnifiPlugin, bad)
    assert UnifiPlugin.api == 1 and set(UnifiPlugin.secrets) == {"api_key"}


async def test_healthy_classic_and_at_most_two_requests_in_flight(gw):
    gw.delay = 0.05  # overlapping answers make a burst visible
    async with Run(gw) as r:
        snap = r.h.last
        assert {i.key: i.severity for i in snap.items} == {
            "wan/wan": Severity.OK, "wan/wan2": Severity.OK, "device/gw1": Severity.OK, "device/sw1": Severity.OK,
            "device/ap1": Severity.OK, "device/ap2": Severity.OK}  # the un-adopted AP is not shown
        f = snap.facts
        assert (f["devices"], f["devices_online"], f["clients"], f["clients_wired"], f["clients_wireless"]) == (4, 4, 5, 2, 3)
        assert f["wan/ip"] == "203.0.113.10" and f["gw/cpu"] == 7.5 and f["gw/temp"] == 58
        assert set(gw.hits) == {"stat/health", "stat/device", "stat/sta", "aggregated-dashboard"}
    assert 1 <= gw.max_inflight <= 2 and gw.violations == []


async def test_endpoints_are_polled_at_their_own_rates(gw):
    async with Run(gw) as r:
        await r.step(10)  # only health is due
        await r.step(10)
        assert gw.hits["stat/health"] >= 3 and gw.hits["stat/device"] == 1 and gw.hits["stat/sta"] == 1
        await r.step(30)
        assert gw.hits["stat/device"] == 2 and gw.hits["stat/sta"] == 1
        await r.step(30)
        assert gw.hits["stat/sta"] == 2


async def test_wan_down_and_failover_are_crit_and_clear(gw):
    async with Run(gw) as r:
        gw.health("wan")["status"] = "error"
        await r.step()
        assert r.sev("wan/wan") is Severity.CRIT and r.h.item("wan/wan").detail == "down"
        gw.health("wan")["status"] = "warning"  # primary degraded, traffic on the secondary
        await r.step()
        assert r.sev("wan/wan") is Severity.CRIT and "failed over" in r.h.item("wan/wan").detail
        gw.health("wan")["status"] = "ok"
        await r.step()
        assert r.sev("wan/wan") is Severity.OK  # cleared


async def test_devices_offline_by_role_busy_and_clear(gw):
    async with Run(gw) as r:
        gw.device("sw1")["state"] = 0
        gw.device("ap1")["state"] = 6
        gw.device("ap2")["state"] = 4  # upgrading
        gw.device("gw1")["state"] = 0
        await r.step()
        assert r.sev("device/sw1") is Severity.CRIT and r.sev("device/gw1") is Severity.CRIT
        assert r.sev("device/ap1") is Severity.WARN  # an AP is less critical than a switch
        assert r.sev("device/ap2") is Severity.INFO  # upgrading is not a problem
        gw.device("sw1")["state"] = 1
        gw.device("ap1")["state"] = 1
        await r.step()
        assert r.sev("device/sw1") is Severity.OK and r.sev("device/ap1") is Severity.OK  # cleared


async def test_severity_override(gw):
    async with Run(gw, severity={"ap_offline": "info", "device_offline": "warn"}) as r:
        gw.device("ap1")["state"] = 0
        gw.device("sw1")["state"] = 0
        await r.step()
        assert r.sev("device/ap1") is Severity.INFO and r.sev("device/sw1") is Severity.WARN


async def test_gateway_temperature_and_memory(gw):
    async with Run(gw) as r:
        g = gw.device("gw1")
        g["general_temperature"] = 91
        g["system-stats"]["mem"] = "95.0"
        await r.step()
        assert r.sev("hot/gw1") is Severity.WARN and r.sev("mem/gw1") is Severity.WARN
        g["general_temperature"], g["system-stats"]["mem"] = 60, "40"
        await r.step()
        assert r.h.item("hot/gw1") is None and r.h.item("mem/gw1") is None


async def test_wan_loss_and_latency_need_three_polls(gw):
    async with Run(gw) as r:
        w = gw.health("wan")["uptime_stats"]["WAN"]
        w["availability"], w["latency_average"] = 95.0, 400
        await r.step(10)
        await r.step(10)
        assert r.h.item("wanloss/wan") is None and r.h.item("wanlat/wan") is None  # 2 polls: not yet
        await r.step(10)
        assert r.sev("wanloss/wan") is Severity.WARN and "5.0%" in r.h.item("wanloss/wan").detail
        assert r.sev("wanlat/wan") is Severity.WARN
        w["availability"], w["latency_average"] = 100.0, 10
        await r.step(10)
        assert r.h.item("wanloss/wan") is None and r.h.item("wanlat/wan") is None  # recovered at once


async def test_unreachable_only_after_180_seconds(gw):
    async with Run(gw) as r:
        gw.status_override = 504
        await r.step(100)  # the first failures: normal, no problem, the source stays alive
        n = len(r.h.statuses)
        await r.step(60)
        assert not r.h.task.done() and len(r.h.statuses) > n and r.h.statuses[-1][0].value == "fresh"
        assert r.sev("device/sw1") is Severity.OK  # the old picture is kept in the meantime
        gw.status_override = None  # a hiccup is over: the failure clock resets
        await r.step(100)
        gw.status_override = 504
        await r.step(100)
        assert not r.h.task.done()
        await r.step(100)  # 100 s of failures in a row: still alive
        assert not r.h.task.done()
        r.clock.advance(100)  # 200 s of failures in a row
        with pytest.raises(ConnectionError, match="unreachable for 2"):
            await asyncio.wait_for(r.h.task, 5)


async def test_wrong_key_is_an_auth_error_without_the_secret(gw, caplog):
    caplog.set_level(logging.DEBUG)
    h = Harness(UnifiPlugin(), {"url": gw.url}, {"api_key": "wrong-marker-key-9999"}, interval=0.02)
    with pytest.raises(AuthError) as e:
        await h.plugin.run(h.ctx)
    await h.sessions.close()
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_view_only_key_refused_on_a_path_names_the_role(gw):
    gw.forbidden_paths = {"stat/device"}
    h = Harness(UnifiPlugin(), {"url": gw.url}, {"api_key": KEY}, interval=0.02)
    with pytest.raises(AuthError, match="View Only"):
        await h.plugin.run(h.ctx)
    await h.sessions.close()


async def test_scheduler_shows_auth_failed(gw, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "gw", "type": "unifi", "url": gw.url, "api_key_env": "UNIFI_TEST_KEY"}
    async with scheduled(Clock(), cfg, {"UNIFI_TEST_KEY": "wrong-marker-key-9999"}) as store:
        await wait_state(store, "gw", SourceState.AUTH_FAILED)
        st = store.view("gw").status
    assert "wrong-marker-key-9999" not in (st.last_error or "") + caplog.text


async def test_scheduler_unreachable_is_failed_with_old_data_and_age(gw):
    clock = Clock()
    cfg = {"id": "gw", "type": "unifi", "url": gw.url, "api_key_env": "UNIFI_TEST_KEY2", "interval": 0.05,
           "unreachable_after": 0}  # no grace: the first failed cycle counts
    async with scheduled(clock, cfg, {"UNIFI_TEST_KEY2": KEY}) as store:
        await wait_for(lambda: store.view("gw").facts.get("devices") == 4)
        await gw.stop()
        await wait_state(store, "gw", SourceState.FAILED)
        v = store.view("gw")
        assert v.facts["devices"] == 4 and v.items and "unreachable" in (v.status.last_error or "")
        clock.advance(90)
        assert store.view("gw").age == pytest.approx(90, abs=5)


async def test_pinned_self_signed_certificate(gw, dev_tmp):
    from aiohttp import ClientConnectorCertificateError

    ctx, cert = self_signed(dev_tmp)
    tls = FakeUnifi(KEY)
    await tls.start(ssl_context=ctx)
    try:
        async with Run(tls, ca_file=str(cert)) as r:
            assert r.h.last.facts["devices"] == 4
        h = Harness(UnifiPlugin(), {"url": tls.url}, {"api_key": KEY}, interval=0.02)  # no pin: refused, never auth
        with pytest.raises(Exception) as e:
            await h.plugin.run(h.ctx)
        await h.sessions.close()
        assert not isinstance(e.value, AuthError) and isinstance(e.value, ClientConnectorCertificateError)
    finally:
        await tls.stop()


async def test_pinned_fingerprint_and_a_mismatch_fails_at_once(gw, dev_tmp):
    """The design pins the gateway's self-signed certificate: a matching fingerprint works; a different one fails at
    the first request (no 180 s grace), and is not an auth failure."""
    import hashlib
    import ssl as _ssl

    ctx, cert = self_signed(dev_tmp)
    der = _ssl.PEM_cert_to_DER_cert(cert.read_text())
    fp = ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())
    tls = FakeUnifi(KEY)
    await tls.start(ssl_context=ctx)
    try:
        async with Run(tls, fingerprint=fp) as r:
            assert r.h.last.facts["devices"] == 4
        wrong = "AB:" * 31 + "AB"
        h = Harness(UnifiPlugin(now=Clock(1000.0)), {"url": tls.url, "fingerprint": wrong}, {"api_key": KEY},
                    interval=0.02)
        with pytest.raises(Exception) as e:
            await asyncio.wait_for(h.plugin.run(h.ctx), 5)  # unreachable_after is 180 s: only an immediate raise ends it
        await h.sessions.close()
        assert not isinstance(e.value, (AuthError, asyncio.TimeoutError)), e.value
    finally:
        await tls.stop()


async def test_device_names_with_a_slash_or_twice_the_same_name(gw):
    gw.device("sw1")["name"] = "rack/sw1"
    twin = dict(gw.device("ap1"))
    twin["mac"] = "02:00:00:00:00:99"
    twin["state"] = 0
    gw.data["devices"].append(twin)
    async with Run(gw) as r:
        f = r.h.last.facts
        assert f["dev/rack_sw1/state"] == "online" and f["devices"] == 5
        assert r.sev("device/ap1") is Severity.OK and r.sev("device/ap1 00:99") is Severity.WARN
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX

    render(UnifiPlugin.widgets["devices"]({}), view_of(r.h.last), 80, 24, LINUX)


async def test_malformed_answers_raise_nothing_invented(gw):
    for raw in ("<html>", "[1]", "{}", '{"data": "x"}'):
        gw.raw = raw
        h = Harness(UnifiPlugin(), {"url": gw.url}, {"api_key": KEY}, interval=0.02)
        with pytest.raises(ValueError):
            await h.plugin.run(h.ctx)
        await h.sessions.close()
        assert not h.snaps
    gw.raw = None
    gw.data["devices"][0]["state"] = None  # a device without a usable state
    h = Harness(UnifiPlugin(), {"url": gw.url}, {"api_key": KEY}, interval=0.02)
    with pytest.raises(ValueError):
        await h.plugin.run(h.ctx)
    await h.sessions.close()


# ---- Integration API -------------------------------------------------------------------------------------------


async def test_integration_api_devices_pagination_and_no_wan(gw):
    gw.page_cap = 2
    async with Run(gw, api="integration") as r:
        f = r.h.last.facts
        assert f["devices"] == 3 and f["devices_online"] == 3 and f["clients"] == 5  # PENDING_ADOPTION is not shown
        assert not any(k.startswith("wan") for k in f) and not any(i.key.startswith("wan/") for i in r.h.last.items)
        assert gw.hits["sites"] == 1  # the site id is looked up once
        gw.device("sw1", "integration_devices")["state"] = "OFFLINE"
        gw.device("ap1", "integration_devices")["state"] = "CONNECTION_INTERRUPTED"
        gw.device("gw1", "integration_devices")["state"] = "UPDATING"
        await r.step()
        assert r.sev("device/sw1") is Severity.CRIT and r.sev("device/ap1") is Severity.WARN
        assert r.sev("device/gw1") is Severity.INFO
        gw.device("sw1", "integration_devices")["state"] = "ONLINE"
        await r.step()
        assert r.sev("device/sw1") is Severity.OK  # cleared
    assert gw.violations == [] and all("/integration/" in p for _, p in gw.requests)


async def test_integration_unknown_site_is_a_failure(gw):
    h = Harness(UnifiPlugin(), {"url": gw.url, "api": "integration", "site": "nonesuch"}, {"api_key": KEY},
                interval=0.02)
    with pytest.raises(ValueError, match="not found"):
        await h.plugin.run(h.ctx)
    await h.sessions.close()


async def test_only_reads_and_secret_never_leaks(gw, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-unifi-4242"
    gw.key = marker
    gw.device("sw1")["state"] = 0
    async with Run(gw, key=marker) as r:
        blob = json.dumps([[i.__dict__ for i in r.h.last.items], dict(r.h.last.facts)], default=str)
        blob += json.dumps([str(s) for s in r.h.statuses]) + caplog.text
    assert marker not in blob
    assert gw.violations == [] and {m for m, _ in gw.requests} == {"GET"}


async def test_test_method(gw):
    h = Harness(UnifiPlugin(), {"url": gw.url}, {"api_key": KEY})
    try:
        assert await h.plugin.test(h.ctx) == "connected; site default, 5 devices"
    finally:
        await h.sessions.close()
    h = Harness(UnifiPlugin(), {"url": gw.url, "api": "integration"}, {"api_key": KEY})
    try:
        assert "found (integration API)" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def test_widget_golden_frames(gw):
    gw.health("wan")["status"] = "error"
    gw.device("sw1")["state"] = 0
    gw.device("ap2")["state"] = 4
    gw.device("gw1")["system-stats"]["mem"] = "93"
    async with Run(gw) as r:
        view = view_of(r.h.last, now=1000.0)
    for name in ("summary", "devices", "problems"):
        check_golden(f"unifi_{name}", UnifiPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(gw):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    async with Run(gw) as r:
        healthy = view_of(r.h.last, now=1000.0)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in UnifiPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_wan_history_series_and_graph_widget(gw):
    async with Run(gw) as r:
        await r.h.until(lambda: r.h.last.series)
        ser = {s.name: s for s in r.h.last.series}
        assert set(ser) == {"wan.rx", "wan.rx_max", "wan.tx", "wan.tx_max", "wan.latency", "wan.latency_max", "wan.loss"}
        assert len(ser["wan.rx"].points) == 289 and ser["wan.rx"].unit == "bit/s"
        assert ser["wan.rx"].points[-1][0] == 1_700_000_000.0
        assert gw.history_query == {"historySeconds": "86400"}
        assert gw.hits["aggregated-dashboard"] == 1
        await r.step(60)            # polls again, the history only every 5 minutes
        assert gw.hits["aggregated-dashboard"] == 1
        await r.step(300)
        assert gw.hits["aggregated-dashboard"] == 2
    assert gw.violations == []


async def test_wan_history_denied_does_not_fail_the_source(gw):
    gw.forbidden_paths = {"aggregated-dashboard"}
    async with Run(gw) as r:
        assert r.h.last.items and not r.h.last.series
        assert r.h.statuses == [] or all(str(s) != "failed" for s in r.h.statuses)


async def test_wan_history_off_by_option(gw):
    async with Run(gw, wan_history=False) as r:
        assert "aggregated-dashboard" not in gw.hits and not r.h.last.series


def test_graph_widget_golden():
    from tests.plugins.fakes.unifi import synthetic_history
    from ttywall.core.state import SourceState, SourceStatus, SourceView
    from ttywall.plugins.unifi import parse_wan_history

    ser = parse_wan_history({"wan_activity": {"total_activity": {"history": synthetic_history()}}})
    v = SourceView("u", (), {"wan/ip": "203.0.113.10", "wan2/ip": "198.51.100.10"}, SourceStatus(state=SourceState.FRESH, last_ok=1.7e9), 1_700_000_000.0, "UTC",
                   {s.name: s for s in ser})
    check_golden("unifi_graph", UnifiPlugin.widgets["graph"]({}), v)


def test_strip_fact_text():
    from ttywall.plugins.unifi import _strip

    assert _strip({"wan/status": "ok", "wan/latency": 14.2, "devices": 3, "devices_online": 3}) == "ok 14 ms"
    assert _strip({"wan/status": "error", "devices": 3, "devices_online": 1}) == "down 2 off"
    assert _strip({"devices": 0, "devices_online": 0}) == ""


# ---- top talkers (#543) ------------------------------------------------------------------------------------------


def _traffic(gw) -> None:
    """Synthetic rates in bytes/s on the five clients: one wired, one with only a hostname, one nameless, one idle."""
    sta = gw.data["sta"]
    sta[0].update({"name": "nas-box", "wired-tx_bytes-r": 5_000_000, "wired-rx_bytes-r": 250_000,
                   "tx_bytes-r": 9e9})  # the radio field of a wired client is not read
    sta[2].update({"hostname": "alex-phone", "tx_bytes-r": 1_000_000, "rx_bytes-r": 125_000, "ip": "192.0.2.77"})
    sta[3].update({"tx_bytes-r": 2_000, "rx_bytes-r": 1_000})
    sta[4].update({"name": "quiet", "tx_bytes-r": 0, "rx_bytes-r": 0})


def _talk(facts) -> list[tuple[str, int, int]]:
    return [(facts[f"talk/{n}/name"], facts[f"talk/{n}/down"], facts[f"talk/{n}/up"])
            for n in range(1, 21) if f"talk/{n}/name" in facts]


async def test_talkers_off_by_default_keeps_no_name(gw):
    _traffic(gw)
    async with Run(gw) as r:
        assert not any(k.startswith("talk/") for k in r.h.last.facts)
        assert "nas-box" not in str(dict(r.h.last.facts))


@pytest.mark.parametrize("mode,names", [("full", ["nas-box", "alex-phone", "unnamed"]),
                                        ("short", ["N.B.", "A.P.", "U."]), ("hidden", ["", "", ""])])
async def test_talkers_busiest_first_under_the_name_option(gw, mode, names):
    _traffic(gw)
    async with Run(gw, talkers=mode) as r:
        f = r.h.last.facts
        assert f["talk/on"] is True
        assert _talk(f) == [(names[0], 40_000_000, 2_000_000), (names[1], 8_000_000, 1_000_000),
                            (names[2], 16_000, 8_000)]
        blob = str(dict(f))
        assert "02:00:00:00:10" not in blob and "192.0.2.77" not in blob
        if mode != "full":
            assert "alex" not in blob and "nas-box" not in blob
    assert gw.violations == [] and gw.hits["stat/sta"] == 1  # the read for the client counts, nothing more


async def test_talkers_need_the_classic_api(gw):
    async with Run(gw, api="integration", talkers="full") as r:
        assert r.h.last.facts["talk/on"] is False
        assert "need the classic API" in _draw(r.h.last, {})


def _draw(snap, options, w=60, h=8, **kw):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX_BLOCKS

    return render(UnifiPlugin.widgets["talkers"](options), view_of(snap, **kw), w, h, LINUX_BLOCKS)


async def test_talkers_widget(gw):
    _traffic(gw)
    async with Run(gw, talkers="full") as r:
        snap = r.h.last
    out = _draw(snap, {})
    assert "nas-box" in out and "40.0M" in out and "2.0M" in out and "█" in out
    assert "alex-phone" not in _draw(snap, {"max": 1})
    assert "A.P." in _draw(snap, {"names": "short"}) and "alex" not in _draw(snap, {"names": "short"})
    hidden = _draw(snap, {"names": "hidden"})
    assert "client 1" in hidden and "client 3" in hidden and "nas" not in hidden
    for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
        _draw(snap, {}, *size)
    assert "nas-box" in _draw(snap, {}, 40, 8)
    async with Run(gw) as r:
        assert "top talkers are off" in _draw(r.h.last, {})
    async with Run(gw, talkers="short") as r:
        assert "A.P." in _draw(r.h.last, {"names": "short"})  # initials are not cut again
    assert "no traffic" in _draw(snap.__class__(facts={"devices": 1, "talk/on": True}), {})


def test_talkers_ignore_rates_that_are_no_traffic():
    """A rate that rounds to nothing (the controller averages down to fractions of a byte) was a division by zero."""
    from ttywall.plugins.unifi import top_talkers

    rows = [{"name": n, "tx_bytes-r": v} for n, v in
            (("tiny", 0.04), ("neg", -5), ("nan", "nan"), ("inf", "inf"), ("text", "x"), ("none", None))]
    assert top_talkers(rows, "full") == []
    assert top_talkers([*rows, {"name": "one", "rx_bytes-r": 1}], "full") == [("one", 0, 8)]
    many = [{"name": f"c{i}", "tx_bytes-r": i} for i in range(1, 50)]
    assert [t[0] for t in top_talkers(many, "full")] == [f"c{i}" for i in range(49, 29, -1)]
