"""tailscale plugin reading a tailscaled LocalAPI (a fake one on a Unix socket, synthetic data only)."""

from __future__ import annotations

import tempfile
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.tailscaled import FakeTailscaled
from tests.plugins.harness import Harness
from tests.plugins.s2_helpers import Clock
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._tailscaled import LOCALAPI_PATHS, MULLVAD_DOMAIN, local_get
from ttywall.plugins.base import validate_options
from ttywall.plugins.tailscale import TailscalePlugin

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp()
INFRA = {"infra_tags": ["tag:infra"], "infra_names": ["nas*"]}


@pytest.fixture
async def td():
    with tempfile.TemporaryDirectory() as d:  # short: a Unix socket path is limited to about 100 bytes
        f = FakeTailscaled(f"{d}/tailscaled.sock")
        await f.start()
        yield f
        await f.stop()


def mk(td: FakeTailscaled, **config) -> Harness:
    return Harness(TailscalePlugin(now=Clock(NOW)), {"socket_path": td.socket_path, **INFRA, **config})


async def poll(td: FakeTailscaled, **config):
    h = mk(td, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_a_socket_needs_no_oauth_client_and_one_of_the_two_is_required():
    validate_options(TailscalePlugin, {"id": "t", "type": "tailscale",
                                       "socket_path": "/var/run/tailscale/tailscaled.sock"})
    for bad in ({"id": "t", "type": "tailscale"}, {"id": "t", "type": "tailscale", "socket_path": "tailscaled.sock"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TailscalePlugin, bad)


async def test_devices_from_the_local_status(td):
    snap = await poll(td)
    k = by_key(snap)
    assert snap.facts["devices"] == 4 and snap.facts["devices_online"] == 3  # the sharee node is left out
    assert {"device/ttywall", "device/router1", "device/nas1"} <= set(k)
    assert "device/phone-alice" not in k and "device/nas-guest" not in k
    assert snap.facts["infra/ttywall/version"] == "1.106.7" and snap.facts["infra/router1/version"] == ""
    assert snap.facts["infra/ttywall/expires"] == 0  # key expiry disabled: no KeyExpiry
    assert all(i.severity is Severity.OK for i in snap.items)


async def test_offline_key_expiry_and_watched_routes(td):
    router = td.peer("router1")
    router.update(Online=False, LastSeen="2026-12-17T11:00:00Z")
    nas = td.peer("nas1")
    nas["KeyExpiry"] = "2026-12-20T00:00:00Z"
    k = by_key(await poll(td, watch_routes=["192.0.2.0/24"]))
    assert k["device/router1"].severity is Severity.CRIT
    assert k["key/nas1"].severity is Severity.WARN
    assert k["route/192.0.2.0/24"].severity is Severity.CRIT
    router.update(Online=True, PrimaryRoutes=None)  # approved but not the primary: still counted by AllowedIPs
    nas.pop("KeyExpiry")
    nas["Expired"] = True
    k = by_key(await poll(td, watch_routes=["192.0.2.0/24", "100.64.0.1/32"]))
    assert k["route/192.0.2.0/24"].severity is Severity.OK
    assert k["route/100.64.0.1/32"].severity is Severity.CRIT  # a node's own address is not a route
    assert k["key/nas1"].severity is Severity.CRIT


async def test_only_get_status_is_ever_asked(td):
    h = mk(td)
    try:
        await h.plugin.poll(h.ctx)
        assert await h.plugin.test(h.ctx) == "connected to tailscaled; 4 devices visible to this node"
        with pytest.raises(ValueError, match="allow-list"):
            await local_get(td.socket_path, "/localapi/v0/logout", 5)
    finally:
        await h.sessions.close()
    assert LOCALAPI_PATHS == ("/localapi/v0/status",)
    assert td.requests == [("GET", "/localapi/v0/status")] * 2 and td.violations == []


@pytest.mark.parametrize("change,match", [({"BackendState": "NeedsLogin"}, "NeedsLogin"),
                                          ({"BackendState": "made up"}, "unknown"),
                                          ({"Self": {"HostName": "ttywall", "Online": False}}, "control server")])
async def test_a_daemon_that_is_not_connected_fails_the_source(td, change, match):
    td.data.update(change)
    with pytest.raises(ConnectionError, match=match):
        await poll(td)


async def test_bad_answers_and_refusals(td):
    for raw in ("<html>", "[1]", "{}", '{"BackendState": "Running"}',
                '{"BackendState": "Running", "Self": {"Online": true}, "Peer": {"a": 5}}',
                '{"BackendState": "Running", "Self": {"Online": true, "Tags": 5}}'):
        td.raw = raw
        with pytest.raises(ValueError):
            await poll(td)
    td.raw = None
    td.status_override = 403
    with pytest.raises(AuthError, match="403"):
        await poll(td)
    td.status_override = 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(td)


async def test_a_missing_socket_is_a_connection_error(td):
    await td.stop()
    with pytest.raises(ConnectionError, match="cannot reach tailscaled"):
        await poll(td)


async def test_a_daemon_that_does_not_answer_in_time_is_named(td):
    td.delay = 5
    with pytest.raises(ConnectionError, match="did not answer within 0.1 s"):
        await poll(td, timeout=0.1)


async def test_mullvad_exit_nodes_are_not_devices_but_an_own_exit_node_is(td):
    td.data["Peer"]["nodekey:synthetic-6"] = {
        "ID": "nSYN6", "HostName": "xx-syn-wg-001", "DNSName": f"xx-syn-wg-001{MULLVAD_DOMAIN}.", "Online": True,
        "ExitNodeOption": True, "AllowedIPs": ["0.0.0.0/0", "::/0"], "Tags": ["tag:mullvad-exit-node"]}
    td.peer("router1").update(ExitNodeOption=True, AllowedIPs=["100.64.0.1/32", "0.0.0.0/0", "::/0"])
    snap = await poll(td, watch_routes=["0.0.0.0/0"])
    assert snap.facts["devices"] == 4 and "device/router1" in by_key(snap)
    assert snap.facts["route/0.0.0.0/0"] == 1
