"""librenms plugin against the fake LibreNMS API (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.librenms import FakeLibreNMS
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_for, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.librenms import LibreNMSPlugin

TOKEN = "synthetic-nms-token-0001"
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
async def nms():
    f = FakeLibreNMS(TOKEN)
    await f.start()
    yield f
    await f.stop()


async def poll(nms: FakeLibreNMS, token: str = TOKEN, **config):
    h = Harness(LibreNMSPlugin(now=lambda: NOW), {"url": nms.url, **config}, {"token": token})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(LibreNMSPlugin.config_schema)
    validate_options(LibreNMSPlugin, {"id": "n", "type": "librenms", "url": "https://nms.example.com",
                                      "token_file": "/run/secrets/nms", "interval": 60, "port_watch": ["core*/Eth*"]})
    for bad in ({"id": "n", "type": "librenms"}, {"id": "n", "type": "librenms", "url": "https://x", "token": "clear"},
                {"id": "n", "type": "librenms", "url": "https://x", "severity": {"device_down": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(LibreNMSPlugin, bad)
    assert LibreNMSPlugin.api == 1 and set(LibreNMSPlugin.secrets) == {"token"}


async def test_healthy(nms):
    snap = await poll(nms)
    k = by_key(snap)
    assert {i.key for i in snap.items} == {"device/core1", "device/sw1", "device/ap1"}  # lab1 is ignored in LibreNMS
    assert all(i.severity is Severity.OK for i in snap.items)
    assert snap.facts["devices"] == 3 and snap.facts["devices_down"] == 0 and snap.facts["alerts"] == 0
    assert snap.facts["ports"] == 4 and snap.facts["ports_down"] == 0
    assert nms.violations == [] and k["device/core1"].labels["host"] == "core1"


async def test_alert_appears_and_clears_with_rule_severity(nms):
    crit = nms.alert(1, "Interface down", "critical", note="Ethernet1 is down")
    warn = nms.alert(2, "High CPU", "warning")
    k = by_key(await poll(nms))
    assert k[f"alert/{crit}"].severity is Severity.CRIT and k[f"alert/{crit}"].title == "core1: Interface down"
    assert k[f"alert/{crit}"].detail == "Ethernet1 is down" and not k[f"alert/{crit}"].upstream_ack
    assert k[f"alert/{warn}"].severity is Severity.WARN
    assert k[f"alert/{crit}"].since == datetime(2026, 12, 17, 11, 30, tzinfo=timezone.utc).timestamp()
    nms.clear_alert(crit)  # the alert resolves in LibreNMS
    snap = await poll(nms)
    assert f"alert/{crit}" not in by_key(snap) and snap.facts["alerts"] == 1
    k = by_key(await poll(nms, severity={"alert_warning": "info"}))
    assert k[f"alert/{warn}"].severity is Severity.INFO


async def test_acknowledged_alert_is_upstream_ack(nms):
    a = nms.alert(1, "Interface down", "critical", acked=True)
    snap = await poll(nms)
    assert by_key(snap)[f"alert/{a}"].upstream_ack is True
    assert snap.facts["alerts"] == 0 and snap.facts["alerts_acked"] == 1


async def test_device_down_appears_clears_and_ack_follows_alerts(nms):
    nms.device(2).update(status=0, status_reason="icmp")
    k = by_key(await poll(nms))
    assert k["device/sw1"].severity is Severity.CRIT and "down" in k["device/sw1"].detail
    assert not k["device/sw1"].upstream_ack
    a = nms.alert(2, "Device down", "critical", acked=True)  # acknowledged in LibreNMS: the device follows
    assert by_key(await poll(nms))["device/sw1"].upstream_ack is True
    nms.alert(2, "Device down 2", "critical")  # a second, unacknowledged alert: it flashes again
    assert by_key(await poll(nms))["device/sw1"].upstream_ack is False
    nms.clear_alert(a)
    nms.device(2).update(status=1)
    assert by_key(await poll(nms))["device/sw1"].severity is Severity.OK  # cleared


async def test_poller_not_run_for_15_minutes(nms):
    nms.device(3)["last_polled"] = "2026-12-17 11:40:00"  # 20 minutes ago
    k = by_key(await poll(nms))
    assert k["poller/ap1"].severity is Severity.WARN and "20m" in k["poller/ap1"].detail
    assert "device/ap1" not in k
    nms.device(3)["last_polled"] = "2026-12-17 11:59:00"
    assert by_key(await poll(nms))["device/ap1"].severity is Severity.OK  # cleared


async def test_times_are_read_in_the_configured_time_zone(nms):
    """LibreNMS returns local times without a zone: a server 5 h behind UTC must not make every device look stale."""
    for d in nms.data["devices"]:
        d["last_polled"] = "2026-12-17 06:58:00"  # 11:58 UTC, written in New York time (UTC-5 in December)
    k = by_key(await poll(nms, timezone="America/New_York"))
    assert not [i for i in k if i.startswith("poller/")] and k["device/core1"].severity is Severity.OK
    assert [i for i in by_key(await poll(nms)) if i.startswith("poller/")]  # read as UTC they would all be stale
    a = nms.alert(1, "Interface down", timestamp="2026-12-17 06:30:00")
    assert by_key(await poll(nms, timezone="America/New_York"))[f"alert/{a}"].since == NOW - 1800
    with pytest.raises(ValueError, match="unknown timezone"):
        await poll(nms, timezone="Mars/Olympus")


async def test_watched_ports_only(nms):
    nms.data["ports"][0]["ifOperStatus"] = "down"  # core1/Ethernet1
    nms.data["ports"][2]["ifOperStatus"] = "down"  # sw1/Gi1/0/1
    k = by_key(await poll(nms, port_watch=["core1/Ethernet*"]))
    assert k["port/core1/Ethernet1"].severity is Severity.WARN
    assert "port/sw1/Gi1/0/1" not in k
    snap = await poll(nms)  # nothing watched: counted, never a problem
    assert snap.facts["ports_down"] == 2 and not [i for i in snap.items if i.key.startswith("port/")]
    nms.data["ports"][0]["ifOperStatus"] = "up"
    assert "port/core1/Ethernet1" not in by_key(await poll(nms, port_watch=["core1/Ethernet*"]))  # clears
    snap = await poll(nms, ports=False)
    assert "ports" not in snap.facts and not any(p.startswith("/api/v0/ports") for _, p in nms.requests[-3:])


async def test_wrong_token_is_an_auth_error_without_the_secret(nms, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(nms, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(nms, caplog):
    caplog.set_level(logging.DEBUG)
    clock = Clock()
    cfg = {"id": "nms", "type": "librenms", "url": nms.url, "token_env": "NMS_TEST_TOKEN"}
    async with scheduled(clock, cfg, {"NMS_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "nms", SourceState.AUTH_FAILED)
        st = store.view("nms").status
    assert "wrong-marker-token-9999" not in (st.last_error or "") + caplog.text


async def test_unreachable_from_the_start_is_failed(nms):
    url = nms.url
    await nms.stop()
    cfg = {"id": "nms", "type": "librenms", "url": url, "token_env": "NMS_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"NMS_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "nms", SourceState.FAILED)
        assert store.view("nms").status.last_error and not store.view("nms").items


async def test_failed_state_keeps_the_old_items_with_their_age(nms):
    clock = Clock()
    cfg = {"id": "nms", "type": "librenms", "url": nms.url, "token_env": "NMS_TEST_TOKEN3", "interval": 0.05}
    async with scheduled(clock, cfg, {"NMS_TEST_TOKEN3": TOKEN}) as store:
        await wait_for(lambda: store.view("nms").facts.get("devices") == 3)
        await nms.stop()
        await wait_state(store, "nms", SourceState.FAILED)
        v = store.view("nms")
        assert v.facts["devices"] == 3 and v.items  # old data stays on screen
        clock.advance(90)
        assert store.view("nms").age == pytest.approx(90, abs=5)


async def test_malformed_answer_raises_nothing_invented(nms):
    for raw in ("<html>oops</html>", "[1, 2]", '{"status": "ok"}', '{"status": "error"}',
                '{"status": "ok", "alerts": "x", "devices": []}'):
        nms.raw = raw
        with pytest.raises((ValueError, KeyError)):
            await poll(nms)
    nms.raw = None
    nms.data["devices"][0].pop("device_id")  # a device without its id
    with pytest.raises(ValueError):
        await poll(nms)


async def test_http_error_is_a_connection_failure(nms):
    nms.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(nms)


async def test_only_reads_and_secret_never_leaks(nms, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-nms-4242"
    nms.token = marker
    nms.alert(1, "Interface down", "critical")
    snap = await poll(nms, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert nms.violations == [] and {m for m, _ in nms.requests} == {"GET"}


async def test_test_method(nms):
    h = Harness(LibreNMSPlugin(), {"url": nms.url}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; LibreNMS 99.1-synthetic"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def _problem_view(nms):
    nms.alert(1, "Interface down", "critical", note="Ethernet1 is down")
    nms.alert(2, "High CPU load on a switch", "warning", acked=True)
    nms.alert(3, "Memory", "warning")
    nms.device(2).update(status=0, status_reason="icmp")
    nms.data["ports"][0]["ifOperStatus"] = "down"
    return view_of(await poll(nms, port_watch=["core1/*"]), now=NOW)


async def test_widget_golden_frames(nms):
    view = await _problem_view(nms)
    for name in ("summary", "alerts", "problems"):
        check_golden(f"librenms_{name}", LibreNMSPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(nms):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(nms), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in LibreNMSPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


def test_summary_ports_line_is_readable():
    from tests.plugins.harness import render
    from ttywall.plugins.librenms import LibreNMSPlugin
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX
    facts = {"devices": 5, "devices_down": 0, "alerts": 0, "alerts_acked": 0, "pollers_stale": 0, "ports": 736,
             "ports_down": 26}
    w = LibreNMSPlugin.widgets["summary"]({})
    out = render(w, view_of(Snapshot(facts=facts)), 60, 6, LINUX)
    assert "736  (26 down)" in out and "admin up" not in out
    out = render(w, view_of(Snapshot(facts={**facts, "ports_down": 0})), 60, 6, LINUX)
    assert "736  (all up)" in out
