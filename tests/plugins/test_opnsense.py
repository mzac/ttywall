"""opnsense plugin against the fake OPNsense API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.opnsense import FakeOpnsense, gw
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.opnsense import OpnsensePlugin

KEY, SECRET = "synthetic-key-0001", "synthetic-secret-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def fw():
    f = FakeOpnsense()
    await f.start()
    yield f
    await f.stop()


def make(fw: FakeOpnsense, secrets=None, **config):
    secrets = {"api_key": KEY, "api_secret": SECRET} if secrets is None else secrets
    return Harness(OpnsensePlugin(), {"url": fw.url, **config}, secrets)


async def poll(fw: FakeOpnsense, secrets=None, **config):
    h = make(fw, secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(OpnsensePlugin.config_schema)
    validate_options(OpnsensePlugin, {"id": "f", "type": "opnsense", "url": "https://fw1.example.net",
                                      "api_key_env": "K", "api_secret_env": "S", "gateways": ["WAN*"], "interval": 30})
    for bad in ({"id": "f", "type": "opnsense"},
                {"id": "f", "type": "opnsense", "url": "https://x", "api_secret": "clear"},
                {"id": "f", "type": "opnsense", "url": "https://x", "severity": {"gateway_down": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(OpnsensePlugin, bad)
    assert OpnsensePlugin.api == 1 and set(OpnsensePlugin.secrets) == {"api_key", "api_secret"}


async def test_healthy_everything_ok(fw):
    snap = await poll(fw)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert set(by_key(snap)) == {"gw/WAN_GW", "gw/WAN2_GW", "firmware"}  # interfaces and services are opt-in
    f = snap.facts
    assert (f["gw_up"], f["gw_down"], f["updates"], f["version"]) == (2, 0, 0, "24.7.1")
    assert by_key(snap)["gw/WAN_GW"].labels["delay_ms"] == "4.2"


async def test_gateway_down_degraded_and_filter(fw):
    fw.gateways["items"] = [gw("WAN_GW", status="down", delay="~", loss="100.0 %"),
                            gw("WAN2_GW", status="loss", loss="25.0 %"),
                            gw("LTE_GW", delay="350.5 ms"), gw("PEND_GW", status="pending", delay="~", loss="~")]
    snap = await poll(fw)
    k = by_key(snap)
    assert k["gw/WAN_GW"].severity is Severity.CRIT and k["gw/WAN_GW"].detail == "down"
    assert k["gw/WAN2_GW"].severity is Severity.WARN and "loss 25%" in k["gw/WAN2_GW"].detail
    assert k["gw/LTE_GW"].severity is Severity.WARN and "latency 350.5 ms" in k["gw/LTE_GW"].detail
    assert k["gw/PEND_GW"].severity is Severity.OK
    assert (snap.facts["gw_down"], snap.facts["gw_degraded"]) == (1, 2)
    fw.gateways["items"] = [gw("OWN_GW", status="delay+loss", delay="150.0 ms", loss="5.0 %"),
                            gw("LAT_GW", status="delay", delay="~", loss="~")]
    k = by_key(await poll(fw))  # under ttywall's thresholds, over the gateway's own ones in OPNsense
    assert k["gw/OWN_GW"].severity is Severity.WARN and k["gw/OWN_GW"].detail == "loss 5%, latency 150 ms"
    assert k["gw/LAT_GW"].severity is Severity.WARN and k["gw/LAT_GW"].detail == "high latency"
    fw.gateways["items"] = [gw("LTE_GW", delay="350.5 ms"), gw("WAN_GW")]
    k = by_key(await poll(fw, gateways=["LTE*"], delay_warn=400, severity={"gateway_down": "warn"}))
    assert set(k) == {"gw/LTE_GW", "firmware"} and k["gw/LTE_GW"].severity is Severity.OK
    fw.gateways["items"] = [gw("WAN_GW")]
    assert all(i.severity is Severity.OK for i in (await poll(fw)).items)  # clears


async def test_firmware_update_error_and_reboot(fw):
    fw.firmware.update(status="update", upgrade_packages=[{"name": "a"}], new_packages=[{"name": "b"}], needs_reboot="1")
    snap = await poll(fw)
    k = by_key(snap)
    assert k["firmware"].severity is Severity.INFO and "2 packages" in k["firmware"].detail
    assert k["reboot"].severity is Severity.INFO and snap.facts["needs_reboot"] is True
    fw.firmware.update(status="upgrade", needs_reboot="0")
    assert "upgrade available" in by_key(await poll(fw))["firmware"].detail
    fw.firmware.update(status="error", status_msg="Could not connect to the mirror")
    assert by_key(await poll(fw))["firmware"].severity is Severity.WARN
    fw.requests.clear()
    snap = await poll(fw, firmware=False)
    assert "firmware" not in by_key(snap) and not any("firmware" in p for _, p in fw.requests)


async def test_interfaces_and_services_opt_in(fw):
    snap = await poll(fw, interfaces=["wan", "opt*"], services=["unbound", "openvpn"])
    k = by_key(snap)
    assert k["if/wan"].severity is Severity.OK and "if/lan" not in k
    assert k["if/opt1"].severity is Severity.WARN and k["if/opt1"].detail == "no carrier"
    assert k["svc/unbound"].severity is Severity.OK and k["svc/openvpn"].severity is Severity.WARN
    assert "svc/dhcpd" not in k
    fw.interfaces["rows"].append({"identifier": "opt2", "device": "igb3", "description": "SPARE", "status": "down",
                                  "enabled": False})
    assert "if/opt2" not in by_key(await poll(fw, interfaces=["*"]))
    assert (snap.facts["if_down"], snap.facts["svc_stopped"]) == (1, 1)
    fw.services["rows"][2]["running"] = 1
    fw.interfaces["rows"][2]["status"] = "up"
    assert all(i.severity is Severity.OK for i in (await poll(fw, interfaces=["*"], services=["*"])).items)


async def test_wrong_secret_is_auth_error_without_the_secret(fw, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(fw, secrets={"api_key": KEY, "api_secret": "wrong-marker-secret-9999"})
    assert "wrong-marker-secret-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(fw):
    cfg = {"id": "f1", "type": "opnsense", "url": fw.url, "api_key_env": "OPN_K", "api_secret_env": "OPN_S"}
    async with scheduled(Clock(), cfg, {"OPN_K": KEY, "OPN_S": "wrong"}) as store:
        await wait_state(store, "f1", SourceState.AUTH_FAILED)


async def test_unreachable_is_failed(fw):
    url = fw.url
    await fw.stop()
    cfg = {"id": "f1", "type": "opnsense", "url": url, "api_key_env": "OPN_K", "api_secret_env": "OPN_S"}
    async with scheduled(Clock(), cfg, {"OPN_K": KEY, "OPN_S": SECRET}) as store:
        await wait_state(store, "f1", SourceState.FAILED)
        assert store.view("f1").status.last_error and not store.view("f1").items


async def test_malformed_answer_raises_nothing_invented(fw):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", "null", '{"items": ["x"]}', '{"items": [{"status": "none"}]}'):
        fw.raw = raw
        with pytest.raises(ValueError):
            await poll(fw)
    fw.raw = None
    fw.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(fw)


async def test_only_allow_listed_reads_and_secret_never_leaks(fw, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-opn-4242"
    fw.secret = marker
    fw.gateways["items"] = [gw("WAN_GW", status="down")]
    snap = await poll(fw, secrets={"api_key": KEY, "api_secret": marker}, interfaces=["*"], services=["*"])
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert fw.violations == [] and {m for m, _ in fw.requests} == {"GET"}
    assert {p for _, p in fw.requests} == {"/api/routes/gateway/status", "/api/core/firmware/status",
                                           "/api/interfaces/overview/interfacesInfo", "/api/core/service/search"}


async def test_test_method(fw):
    h = make(fw)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 2 gateways"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(fw):
    fw.gateways["items"] = [gw("WAN_GW", status="down", delay="~", loss="100.0 %"), gw("WAN2_GW", delay="20.5 ms"),
                            gw("LTE_GW", status="loss", delay="120.0 ms", loss="22.5 %")]
    fw.firmware.update(status="update", new_packages=[{"name": "a"}], needs_reboot="1")
    snap = await poll(fw, interfaces=["*"], services=["*"])
    view = view_of(snap, now=NOW)
    for name in ("gateways", "status", "problems"):
        check_golden(f"opnsense_{name}", OpnsensePlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(fw):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(fw, interfaces=["*"], services=["*"])
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in OpnsensePlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
