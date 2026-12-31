"""spatiumddi plugin against the fake SpatiumDDI API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.spatiumddi import DNS_GROUP, FakeSpatiumDdi, alert, server, uid
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.spatiumddi import ALLOWED, SpatiumDdiPlugin, _fit
from ttywall.render.term import LINUX

TOKEN = "sddi_synthetic-token-0001"
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z


@pytest.fixture
async def ddi():
    f = FakeSpatiumDdi()
    await f.start()
    yield f
    await f.stop()


def mk(ddi, token=TOKEN, **config):
    return Harness(SpatiumDdiPlugin(), {"url": ddi.url, **config}, {"token": token})


async def poll(ddi, token=TOKEN, **config):
    h = mk(ddi, token, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def problems(snap):
    return {i.key for i in snap.items if i.severity in (Severity.WARN, Severity.CRIT)}


def paths(ddi):
    return [q.split("?")[0] for _, q in ddi.requests]


def text(widget, snap, w=80, h=24, **kw):
    return render(SpatiumDdiPlugin.widgets[widget]({}), view_of(snap, now=NOW, **kw), w, h, LINUX).split("--- fg")[0]


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(SpatiumDdiPlugin.config_schema)
    validate_options(SpatiumDdiPlugin, {"id": "d", "type": "spatiumddi", "url": "https://ddi.example.com",
                                        "token_file": "/run/secrets/t", "interval": 60})
    for bad in ({"id": "d", "type": "spatiumddi"}, {"id": "d", "type": "spatiumddi", "url": "https://x", "token": "c"},
                {"id": "d", "type": "spatiumddi", "url": "https://x", "severity": {"server_down": "boom"}},
                {"id": "d", "type": "spatiumddi", "url": "https://x", "warn_usage": 90, "crit_usage": 80}):
        with pytest.raises((jsonschema.ValidationError, ValueError)):
            validate_options(SpatiumDdiPlugin, bad)
    assert SpatiumDdiPlugin.api == 1 and set(SpatiumDdiPlugin.secrets) == {"token"}


def test_the_allow_list_is_closed():
    good = ["/summary", "/alerts/events", f"/dns/groups/{DNS_GROUP}/servers", "/dhcp/servers", "/ipam/subnets",
            "/metrics/dns/timeseries", "/metrics/dhcp/timeseries"]
    assert all(any(p.match(g) for p in ALLOWED) for g in good)
    for bad in ("/summary/", "/summary\n", "/alerts/rules", f"/alerts/events/{uid(1)}/resolve", "/api-tokens",
                "/dns/groups", "/dns/groups/../../users/servers", "/dhcp/servers/x/sync", "/ipam/subnets/x",
                "/metrics/x/timeseries", "/users"):
        assert not any(p.match(bad) for p in ALLOWED), bad


async def test_a_path_outside_the_list_is_never_sent(ddi):
    h = mk(ddi)
    try:
        for bad in ("/users", "/dhcp/servers/x/sync"):
            with pytest.raises(RuntimeError, match="allow-list"):
                await h.plugin._get(h.ctx, bad)
    finally:
        await h.sessions.close()
    assert ddi.requests == []


async def test_healthy(ddi):
    ddi.pools[0].update(occupancy_percent=50.0, assigned=50)
    ddi.subnets[0].update(utilization_percent=50.0)
    ddi.events.clear()
    snap = await poll(ddi)
    assert problems(snap) == set() and all(i.severity is Severity.OK for i in snap.items)
    assert set(by_key(snap)) == {"platform", f"dns_server/{uid(11)}", f"dns_server/{uid(12)}",
                                 f"dhcp_server/{uid(13)}"}
    f = snap.facts
    assert (f["dns_servers_online"], f["dns_servers_total"], f["dhcp_leases"], f["dns_qps"]) == (2, 2, 87, 1.0)
    assert (f["dns_servfail_pct"], f["dns_blocked_24h"], f["new_devices"], f["alerts_open"]) == (3.33, 1204, 3, 0)
    assert f["fullest_subnet_pct"] == 50.0 and f["fullest_pool_pct"] == 50.0 and f["withheld"] == {}
    assert not snap.series and not any("metrics" in p for p in paths(ddi))
    assert ddi.violations == [] and {m for m, _ in ddi.requests} == {"GET"}
    assert any("open_only=true" in q for _, q in ddi.requests)


@pytest.mark.parametrize("change,severity,word", [
    ({"status": "unreachable"}, Severity.CRIT, "down"),
    ({"status": "error"}, Severity.WARN, "error"),
    ({"config_apply_status": "reverted"}, Severity.WARN, "config"),
    ({"daemon_not_serving": True, "daemon_reason": "named stopped"}, Severity.CRIT, "down"),
    ({"status": "unreachable", "maintenance_mode": True}, Severity.OK, "maint"),
    ({"status": "disabled", "is_enabled": False}, Severity.OK, "disabled"),
    ({"last_seen_at": None}, Severity.UNKNOWN, "unknown"),
    ({"config_apply_status": None}, Severity.UNKNOWN, "unknown"),
    ({"daemon_not_serving": None}, Severity.UNKNOWN, "unknown"),
    ({"status": "pending"}, Severity.UNKNOWN, "unknown"),
    ({"is_agentless": True, "last_seen_at": None, "config_apply_status": None}, Severity.OK, "ok"),
])
async def test_dns_server_states(ddi, change, severity, word):
    ddi.dns_servers[0].update(change)
    snap = await poll(ddi)
    assert by_key(snap)[f"dns_server/{uid(11)}"].severity is severity
    assert next(s["state"] for s in snap.facts["servers"] if s["name"] == "node1") == word


async def test_dhcp_ha_trouble_and_never_seen(ddi):
    ddi.dhcp_servers[0].update(ha_state="partner-down")
    assert by_key(await poll(ddi))[f"dhcp_server/{uid(13)}"].severity is Severity.WARN
    ddi.dhcp_servers[0].update(ha_state=None, agent_last_seen=None)
    assert by_key(await poll(ddi))[f"dhcp_server/{uid(13)}"].severity is Severity.UNKNOWN
    ddi.dhcp_servers.append(server(14, "kea2", "dhcp"))
    assert by_key(await poll(ddi))[f"dhcp_server/{uid(14)}"].severity is Severity.OK


async def test_pool_and_subnet_limits_appear_and_clear(ddi):
    items = by_key(await poll(ddi))
    assert items[f"pool/{uid(41)}"].severity is Severity.WARN and items[f"subnet/{uid(21)}"].severity is Severity.WARN
    assert f"subnet/{uid(22)}" not in items
    ddi.pools[0].update(occupancy_percent=99.0)
    ddi.subnets[0].update(utilization_percent=96.0)
    items = by_key(await poll(ddi))
    assert items[f"pool/{uid(41)}"].severity is Severity.CRIT and items[f"subnet/{uid(21)}"].severity is Severity.CRIT
    items = by_key(await poll(ddi, warn_usage=99.5, crit_usage=100))
    assert f"pool/{uid(41)}" not in items and f"subnet/{uid(21)}" not in items


async def test_alerts_and_platform_health(ddi):
    ddi.events.append(alert(32, "critical", "dns_server", "node2", "node2 at 192.0.2.12 is down"))
    ddi.health = "degraded"
    items = by_key(await poll(ddi))
    a = items[f"alert/{uid(32)}"]
    assert a.severity is Severity.CRIT and a.title == "node2" and a.since == NOW - 3600
    assert items[f"alert/{uid(31)}"].severity is Severity.WARN and items["platform"].severity is Severity.WARN
    assert by_key(await poll(ddi, severity={"alert_critical": "info"}))[f"alert/{uid(32)}"].severity is Severity.INFO
    ddi.events.clear()
    ddi.health = "ok"
    snap = await poll(ddi)
    assert not any(i.key.startswith("alert/") for i in snap.items) and by_key(snap)["platform"].severity is Severity.OK


async def test_options_switch_the_other_paths_off(ddi):
    snap = await poll(ddi, servers=False, subnets=False, alerts=False)
    assert paths(ddi) == ["/api/v1/summary"]
    assert "servers" not in snap.facts and f"alert/{uid(31)}" in by_key(snap)  # the summary's newest
    assert [s["label"] for s in snap.facts["subnets"]] == ["iot-net 198.51.100.0/24"] and snap.facts["subnets_tracked_only"]
    assert "internal" in text("servers", snap) and "2/2" in text("servers", snap)


async def test_withheld_sections_are_not_zero_and_not_asked_for(ddi):
    ddi.withheld = {"dns": "permission", "dhcp": "module_disabled", "ipam": "token_scoped", "alerts": "permission",
                    "new_devices": "module_disabled"}
    snap = await poll(ddi, graphs=True)
    assert paths(ddi) == ["/api/v1/summary"] and set(by_key(snap)) == {"platform"}
    for key in ("dns_servers_total", "dhcp_leases", "alerts_open", "new_devices", "subnets", "dns_qps", "servers"):
        assert key not in snap.facts
    out = text("summary", snap, 40, 8)
    assert "not permitted" in out and "switched off" in out and " 0" not in out
    for name, word in (("servers", "not permitted"), ("subnets", "subnet: not permitted"),
                       ("pools", "pool: switched off"), ("alerts", "alerts: not permitted")):
        assert word in text(name, snap), name


async def test_withheld_sub_fields(ddi):
    ddi.withheld = {"dns.rpz": "permission", "dhcp.pools": "permission"}
    snap = await poll(ddi)
    assert "dns_blocked_24h" not in snap.facts and "pools" not in snap.facts and snap.facts["dns_qps"] == 1.0
    assert "pool: not permitted" in text("pools", snap)


async def test_a_refused_part_does_not_fail_the_source(ddi):
    ddi.denied = {"/api/v1/ipam/subnets": 403, "/api/v1/dhcp/servers": 404, "/api/v1/alerts/events": 403,
                  "/api/v1/metrics": 404}
    snap = await poll(ddi, graphs=True)
    assert snap.facts["withheld"] == {"ipam.subnets": "permission", "dhcp.servers": "module_disabled"}
    assert f"alert/{uid(31)}" in by_key(snap) and not snap.series
    assert "subnet: not permitted" in text("subnets", snap) and "DHCP: switched off" in text("servers", snap)


async def test_a_group_deleted_since_the_summary_is_skipped(ddi):
    ddi.denied = {f"/api/v1/dns/groups/{DNS_GROUP}": 404}
    snap = await poll(ddi)
    assert snap.facts["withheld"] == {} and [s["name"] for s in snap.facts["servers"]] == ["kea1"]
    ddi.denied = {f"/api/v1/dns/groups/{DNS_GROUP}": 403}
    assert (await poll(ddi)).facts["withheld"] == {"dns.servers": "permission"}


async def test_a_server_that_is_down_is_never_cut_off(ddi):
    ddi.dns_servers = [server(1000 + n, f"node{n:03d}", "dns", host="192.0.2.1") for n in range(250)]
    ddi.dns_servers[-1]["status"] = "unreachable"
    snap = await poll(ddi)
    assert len(snap.facts["servers"]) == 200 and snap.facts["servers"][0]["name"] == "node249"
    assert by_key(snap)[f"dns_server/{uid(1249)}"].severity is Severity.CRIT


async def test_hide_subnets(ddi):
    ddi.dns_servers[0].update(daemon_not_serving=True, daemon_reason="cannot bind 192.0.2.11")
    ddi.events.append(alert(32, "critical", "dns_server", "node2", "node2 at 192.0.2.12 and 2001:db8::12 is down"))
    snap = await poll(ddi, hide_subnets=True)
    blob = json.dumps([[i.title, i.detail] for i in snap.items]) + json.dumps(dict(snap.facts), default=str)
    for secret in ("192.0.2.", "198.51.100.", "203.0.113.", "2001:db8", "lab-net", "iot-net", "guest-net"):
        assert secret not in blob, secret
    items = by_key(snap)
    assert items[f"alert/{uid(32)}"].detail == "node2 at [address] and [address] is down"
    assert items[f"subnet/{uid(21)}"].title == f"subnet {uid(21)[:8]}"


async def test_graphs(ddi):
    snap = await poll(ddi, graphs=True)
    series = {s.name: s for s in snap.series}
    assert series["dns.queries"].unit == "q/s" and series["dns.queries"].points[-1][1] == 8.0
    assert series["dhcp.acks"].points[-1][1] == 480.0
    assert "peak 8 q/s" in text("traffic", snap)


async def test_graphs_cover_the_whole_day_in_a_narrow_box_and_never_fail_the_source(ddi):
    assert _fit([1.0] * 144 + [9.0] * 144, 40) == [1.0] * 20 + [9.0] * 20
    assert _fit([1.0, 2.0], 40) == [1.0, 2.0] and len(_fit([1.0] * 41, 40)) == 40
    ddi.denied = {"/api/v1/metrics": 502}
    snap = await poll(ddi, graphs=True)
    assert not snap.series and "platform" in by_key(snap)
    assert "no history" in text("traffic", snap) and "option graphs" not in text("traffic", snap)
    assert "option graphs" in text("traffic", await poll(ddi))


async def test_wrong_token_is_an_auth_error_without_the_secret(ddi, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(ddi, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text


async def test_scheduler_shows_auth_failed_and_failed(ddi):
    cfg = {"id": "d", "type": "spatiumddi", "url": ddi.url, "token_env": "DDI_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"DDI_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "d", SourceState.AUTH_FAILED)
        assert "wrong-marker-token-9999" not in (store.view("d").status.last_error or "")
    await ddi.stop()
    async with scheduled(Clock(), cfg, {"DDI_TEST_TOKEN": TOKEN}) as store:
        await wait_state(store, "d", SourceState.FAILED)
        err = store.view("d").status.last_error or ""
        assert err and TOKEN not in err and not store.view("d").items


async def test_malformed_and_http_errors(ddi):
    good = ddi.summary()
    for raw in ("<html>oops</html>", "[1]", "{}", json.dumps({**good, "dns": {"groups": "no"}}),
                json.dumps({**good, "dhcp": {"groups": [{"name": "x"}]}})):
        ddi.raw = raw
        with pytest.raises(ValueError):
            await poll(ddi)
    ddi.raw = None
    ddi.dns_servers[0]["id"] = "../../users"
    with pytest.raises(ValueError):
        await poll(ddi)
    ddi.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(ddi)


async def test_only_reads_and_secret_never_leaks(ddi, caplog):
    caplog.set_level(logging.DEBUG)
    ddi.token = marker = "sddi_marker-secret-4242"
    snap = await poll(ddi, token=marker, graphs=True)
    blob = json.dumps([[i.title, i.detail, dict(i.labels)] for i in snap.items]) + \
        json.dumps(dict(snap.facts), default=str) + caplog.text
    assert marker not in blob and ddi.violations == [] and {m for m, _ in ddi.requests} == {"GET"}


async def test_test_method(ddi):
    ddi.withheld = {"dns": "permission"}
    h = mk(ddi)
    try:
        assert await h.plugin.test(h.ctx) == "connected; SpatiumDDI 1.0.0; not permitted: dns"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(ddi):
    ddi.events.append(alert(32, "critical", "dns_server", "node2", "node2 is unreachable"))
    ddi.dns_servers[1]["status"] = "unreachable"
    view = view_of(await poll(ddi, graphs=True), now=NOW)
    for name in ("summary", "servers", "subnets", "pools", "alerts", "traffic", "problems"):
        check_golden(f"spatiumddi_{name}", SpatiumDdiPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(ddi):
    snap = await poll(ddi, graphs=True)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in SpatiumDdiPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
    assert "STALE" in text("summary", snap, state=SourceState.STALE, age=300)
