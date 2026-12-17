"""tailscale plugin against the fake Tailscale API (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.tailscale import FakeTailscale
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_for, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.tailscale import TailscalePlugin

SECRET = "synthetic-client-secret-7777"
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp()
INFRA = {"client_id": "synthetic-client-id", "infra_tags": ["tag:infra"], "infra_names": ["nas*"]}


@pytest.fixture
async def ts():
    f = FakeTailscale()
    await f.start()
    yield f
    await f.stop()


def mk(ts: FakeTailscale, clock: Clock | None = None, secret: str = SECRET, **config) -> Harness:
    clock = clock or Clock(NOW)
    return Harness(TailscalePlugin(now=clock), {"api_base": ts.url, **INFRA, **config}, {"client_secret": secret})


async def poll(ts: FakeTailscale, **config):
    h = mk(ts, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(TailscalePlugin.config_schema)
    validate_options(TailscalePlugin, {"id": "t", "type": "tailscale", "client_id": "abc", "interval": 60,
                                       "client_secret_file": "/run/secrets/ts", "infra_tags": ["tag:infra"]})
    for bad in ({"id": "t", "type": "tailscale"},  # client_id is required
                {"id": "t", "type": "tailscale", "client_id": "a", "client_secret": "clear text"},
                {"id": "t", "type": "tailscale", "client_id": "a", "offline_after": -1},
                {"id": "t", "type": "tailscale", "client_id": "a", "severity": {"offline": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TailscalePlugin, bad)
    assert TailscalePlugin.api == 1 and set(TailscalePlugin.secrets) == {"client_secret"}


async def test_healthy_only_infrastructure_devices_have_items(ts):
    snap = await poll(ts)
    k = by_key(snap)
    assert {"device/router1", "device/router2", "device/nas1"} <= set(k)
    assert "device/phone-alice" not in k  # a phone: never an item, never a problem
    assert all(i.severity <= Severity.INFO for i in snap.items)
    assert snap.facts["devices"] == 4 and snap.facts["devices_online"] == 3
    assert snap.facts["infra"] == 3 and snap.facts["infra_online"] == 3
    assert k["update/nas1"].severity is Severity.INFO  # client update available = info
    assert ts.violations == []


async def test_an_old_entry_with_the_same_host_name_is_its_own_item(ts):
    """A reinstalled router leaves its old, offline entry behind with the same OS host name; Tailscale names the new
    one router1-1. Both are separate items, so the old one cannot overwrite the healthy one."""
    import copy

    old = copy.deepcopy(ts.device("router1"))
    old.update(id="1099", nodeId="nOLD", name="router1-1.tailnet-synthetic.ts.net", connectedToControl=False,
               lastSeen="2026-11-01T00:00:00Z")
    ts.data["devices"].append(old)
    k = by_key(await poll(ts))
    assert k["device/router1"].severity is Severity.OK and k["device/router1-1"].severity is Severity.CRIT


async def test_phones_going_offline_and_expiring_are_never_problems(ts):
    ts.device("phone-alice")["expires"] = "2026-12-18T00:00:00Z"  # tomorrow
    snap = await poll(ts)
    assert not any("phone" in i.key for i in snap.items)


async def test_offline_longer_than_5_minutes_is_crit_then_clears(ts):
    d = ts.device("router1")
    d.update(connectedToControl=False, lastSeen="2026-12-17T11:58:00Z")  # 2 minutes: not yet
    k = by_key(await poll(ts))
    assert k["device/router1"].severity is Severity.INFO and "2m" in k["device/router1"].detail
    d["lastSeen"] = "2026-12-17T11:50:00Z"  # 10 minutes
    k = by_key(await poll(ts))
    assert k["device/router1"].severity is Severity.CRIT and "10m" in k["device/router1"].detail
    assert k["device/router1"].since == datetime(2026, 12, 17, 11, 50, tzinfo=timezone.utc).timestamp()
    assert by_key(await poll(ts, offline_after=3600))["device/router1"].severity is Severity.INFO
    assert by_key(await poll(ts, severity={"offline": "warn"}))["device/router1"].severity is Severity.WARN
    d.update(connectedToControl=True, lastSeen="2026-12-17T11:59:59Z")  # back: cleared
    assert by_key(await poll(ts))["device/router1"].severity is Severity.OK


async def test_key_expiry_warn_crit_and_disabled(ts):
    d = ts.device("router2")
    d["expires"] = "2026-12-27T00:00:00Z"  # 9.5 days
    k = by_key(await poll(ts))
    assert k["key/router2"].severity is Severity.WARN and "9d" in k["key/router2"].detail
    d["expires"] = "2026-12-16T00:00:00Z"
    assert by_key(await poll(ts))["key/router2"].severity is Severity.CRIT
    d["keyExpiryDisabled"] = True
    assert "key/router2" not in by_key(await poll(ts))
    d.update(keyExpiryDisabled=False, expires="2027-06-01T00:00:00Z")  # renewed: cleared
    assert "key/router2" not in by_key(await poll(ts))
    d["expires"] = "2027-01-10T00:00:00Z"  # 24 days: outside the window
    assert "key/router2" not in by_key(await poll(ts))
    assert "key/router2" in by_key(await poll(ts, key_expiry_warn_days=30))


async def test_subnet_route_advertised_but_not_approved(ts):
    ts.device("router1")["enabledRoutes"] = []
    k = by_key(await poll(ts))
    assert k["routes/router1"].severity is Severity.WARN and "192.0.2.0/24" in k["routes/router1"].detail
    ts.device("router1")["enabledRoutes"] = ["192.0.2.0/24"]  # approved: cleared
    assert "routes/router1" not in by_key(await poll(ts))


async def test_watched_route_without_primary_router_is_crit(ts):
    snap = await poll(ts, watch_routes=["192.0.2.0/24", "203.0.113.0/24"])
    k = by_key(snap)
    assert k["route/192.0.2.0/24"].severity is Severity.OK
    assert k["route/203.0.113.0/24"].severity is Severity.CRIT  # nobody advertises it
    ts.device("router1").update(connectedToControl=False, lastSeen="2026-12-17T11:00:00Z")
    k = by_key(await poll(ts, watch_routes=["192.0.2.0/24"]))
    assert k["route/192.0.2.0/24"].severity is Severity.CRIT  # its only router is offline
    ts.device("router1").update(connectedToControl=True)
    assert by_key(await poll(ts, watch_routes=["192.0.2.0/24"]))["route/192.0.2.0/24"].severity is Severity.OK


async def test_token_is_cached_refreshed_before_expiry_and_after_a_401(ts):
    clock = Clock(NOW)
    h = mk(ts, clock)
    try:
        await h.plugin.poll(h.ctx)
        await h.plugin.poll(h.ctx)
        assert ts.token_requests == 1  # one token serves both polls
        clock.advance(3600 - 60)  # within the refresh margin of the 1 hour token
        await h.plugin.poll(h.ctx)
        assert ts.token_requests == 2
        ts.revoke_tokens()  # revoked server side: one 401, one refresh, the poll still succeeds
        await h.plugin.poll(h.ctx)
        assert ts.token_requests == 3
        assert ts.violations == []
    finally:
        await h.sessions.close()


async def test_wrong_client_secret_is_an_auth_error_without_the_secret(ts, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(ts, secret="wrong-marker-secret-9999")
    assert "wrong-marker-secret-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_missing_scope_names_the_scope(ts):
    ts.scope_missing = True
    with pytest.raises(AuthError, match="devices:core:read"):
        await poll(ts)


async def test_scheduler_shows_auth_failed(ts, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "ts", "type": "tailscale", "api_base": ts.url, "client_id": "synthetic-client-id",
           "client_secret_env": "TS_TEST_SECRET"}
    async with scheduled(Clock(), cfg, {"TS_TEST_SECRET": "wrong-marker-secret-9999"}) as store:
        await wait_state(store, "ts", SourceState.AUTH_FAILED)
        st = store.view("ts").status
    assert "wrong-marker-secret-9999" not in (st.last_error or "") + caplog.text


async def test_unreachable_is_failed_with_the_old_data_and_its_age(ts):
    clock = Clock()
    cfg = {"id": "ts", "type": "tailscale", "api_base": ts.url, "client_id": "synthetic-client-id",
           "client_secret_env": "TS_TEST_SECRET2", "infra_tags": ["tag:infra"], "interval": 0.05}
    async with scheduled(clock, cfg, {"TS_TEST_SECRET2": SECRET}) as store:
        await wait_for(lambda: store.view("ts").facts.get("devices") == 4)
        await ts.stop()
        await wait_state(store, "ts", SourceState.FAILED)
        assert store.view("ts").facts["devices"] == 4 and store.view("ts").items  # old data stays
        clock.advance(120)
        assert store.view("ts").age == pytest.approx(120, abs=5)


async def test_unreachable_from_the_start_is_not_an_auth_error(ts):
    url = ts.url
    await ts.stop()
    h = Harness(TailscalePlugin(), {"api_base": url, **INFRA}, {"client_secret": SECRET})
    try:
        with pytest.raises(Exception) as e:
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert not isinstance(e.value, AuthError)


async def test_malformed_answer_raises_nothing_invented(ts):
    for raw in ("<html>", "[1]", "{}", '{"devices": "x"}', '{"devices": [{"hostname": "x"}]}',
                '{"devices": [{"name": "a.b.ts.net", "tags": 5, "connectedToControl": true}]}'):
        ts.raw = raw
        with pytest.raises((ValueError, KeyError)):
            await poll(ts)
    ts.raw = None
    ts.status_override = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(ts)


async def test_only_reads_and_secret_never_leaks(ts, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-ts-4242"
    ts.client_secret = marker
    ts.device("router1").update(connectedToControl=False, lastSeen="2026-12-17T11:00:00Z")
    snap = await poll(ts, secret=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob and "synthetic-access" not in blob  # not even the access token
    assert ts.violations == []
    assert [(m, p) for m, p in ts.requests if m != "GET"] == [("POST", "/api/v2/oauth/token")]


async def test_test_method(ts):
    h = mk(ts)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 4 devices in the tailnet"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def _problem_view(ts):
    ts.device("router1").update(connectedToControl=False, lastSeen="2026-12-17T11:40:00Z", enabledRoutes=[])
    ts.device("router2")["expires"] = "2026-12-24T00:00:00Z"
    return view_of(await poll(ts, watch_routes=["192.0.2.0/24", "198.51.100.0/24"]), now=NOW)


async def test_widget_golden_frames(ts):
    view = await _problem_view(ts)
    for name in ("devices", "summary", "problems"):
        check_golden(f"tailscale_{name}", TailscalePlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(ts):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(ts), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in TailscalePlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
