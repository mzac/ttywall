"""cloudflare plugin against the fake Cloudflare API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.cloudflare import FakeCloudflare
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.cloudflare import CloudflarePlugin

NOW = 1_800_000_000.0
TOKEN = "synthetic-cf-token-0001"
SEC = {"api_token": TOKEN}


async def poll(fake, secrets=SEC, **config):
    plugin = CloudflarePlugin(now=lambda: NOW)
    h = Harness(plugin, {"url": fake.url, **config}, secrets)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def cf():
    f = FakeCloudflare()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(CloudflarePlugin.config_schema)
    validate_options(CloudflarePlugin, {"id": "a", "type": "cloudflare", "records": [{"name": "www.example.com"}]})
    for bad in ({"id": "a", "type": "cloudflare", "bogus": 1},
                {"id": "a", "type": "cloudflare", "severity": {"down": "boom"}},
                {"id": "a", "type": "cloudflare", "records": [{"type": "A"}]},
                {"id": "a", "type": "cloudflare", "account_id": "../zones"},
                {"id": "a", "type": "cloudflare", "cert_warn_days": 0}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(CloudflarePlugin, bad)
    assert set(CloudflarePlugin.secrets) == {"api_token"}


async def test_healthy(cf):
    k = by_key(await poll(cf))
    assert set(k) == {"zone example.com", "zone example.net", "tunnel node1", "tunnel node2"}
    assert all(i.severity is Severity.OK for i in k.values())
    assert k["zone example.com"].detail == "Free Website"
    assert cf.violations == [] and {m for m, _ in cf.requests} == {"GET"}


async def test_unknown_states_warn_instead_of_failing(cf):
    cf.zones[0]["status"] = "weird\x1b[2J"
    cf.tunnels[0]["status"] = "brand-new"
    k = by_key(await poll(cf))
    assert k["zone example.com"].severity is Severity.WARN and "\x1b" not in k["zone example.com"].detail
    assert k["tunnel node1"].severity is Severity.WARN and "brand-new" in k["tunnel node1"].detail


async def test_zone_filter_reports_missing_zone(cf):
    k = by_key(await poll(cf, tunnels=False, zone_names=["example.net", "example.org"]))
    assert set(k) == {"zone example.net", "zone example.org"}
    assert k["zone example.org"].severity is Severity.CRIT


async def test_certificates(cf):
    assert not any(key.startswith("cert ") for key in by_key(await poll(cf, tunnels=False)))
    k = by_key(await poll(cf, tunnels=False, certificates=True))
    assert k["cert example.com"].severity is Severity.OK and k["cert example.com"].detail == "expires in 35 d"
    cf.packs["z1"][0]["certificates"][1]["expires_on"] = "2027-01-20T00:00:00Z"
    cf.packs["z2"] = []
    k = by_key(await poll(cf, tunnels=False, certificates=True))
    assert k["cert example.com"].severity is Severity.WARN and k["cert example.com"].detail == "expires in 4 d"
    assert k["cert example.net"].severity is Severity.WARN
    assert by_key(await poll(cf, tunnels=False, certificates=True, cert_warn_days=3))["cert example.com"].severity \
        is Severity.OK
    cf.packs["z1"][0]["certificates"][1]["expires_on"] = "2027-01-01T00:00:00Z"
    assert by_key(await poll(cf, tunnels=False, certificates=True))["cert example.com"].severity is Severity.CRIT
    cf.zones[1]["paused"] = True
    assert "cert example.net" not in by_key(await poll(cf, tunnels=False, certificates=True))


async def test_missing_permission_names_it(cf):
    cf.forbid = {"cfd_tunnel"}
    with pytest.raises(AuthError, match="Cloudflare Tunnel Read"):
        await poll(cf)
    cf.forbid = {"certificate_packs"}
    with pytest.raises(AuthError, match="SSL and Certificates Read"):
        await poll(cf, tunnels=False, certificates=True)


async def test_ids_from_the_api_never_reach_the_path_unchecked(cf):
    cf.zones[0]["id"] = "../../accounts"
    with pytest.raises(ValueError, match="zone id"):
        await poll(cf, zones=False, tunnels=False, records=[{"name": "www.example.com"}])


async def test_problems_appear_and_clear(cf):
    cf.zones[0]["status"] = "pending"
    cf.zones[1]["paused"] = True
    cf.tunnels[0]["status"] = "down"
    cf.tunnels[0]["connections"] = []
    cf.tunnels[1]["status"] = "degraded"
    k = by_key(await poll(cf))
    assert k["zone example.com"].severity is Severity.WARN
    assert k["zone example.net"].severity is Severity.WARN and k["zone example.net"].detail == "paused"
    assert k["tunnel node1"].severity is Severity.CRIT and "0 connections" in k["tunnel node1"].detail
    assert k["tunnel node2"].severity is Severity.WARN
    k = by_key(await poll(cf, severity={"down": "warn"}))
    assert k["tunnel node1"].severity is Severity.WARN
    cf.zones[0]["status"] = "active"
    cf.tunnels[0]["status"] = "healthy"
    assert by_key(await poll(cf))["zone example.com"].severity is Severity.OK


async def test_options_and_pagination(cf):
    assert set(by_key(await poll(cf, tunnels=False))) == {"zone example.com", "zone example.net"}
    assert set(by_key(await poll(cf, zones=False, account_id="acc1"))) == {"tunnel node1", "tunnel node2"}
    assert set(by_key(await poll(cf, tunnels=False, zone_names=["Example.NET"]))) == {"zone example.net"}
    cf.zones = [{"id": f"z{i}", "name": f"d{i}.example.com", "status": "active"} for i in range(7)]
    cf.page_size = 3
    assert len(by_key(await poll(cf, tunnels=False))) == 7


async def test_dns_records(cf):
    recs = [{"name": "www.example.com", "type": "a", "content": "192.0.2.10"},
            {"name": "api.example.com"},
            {"name": "www.example.com", "type": "A", "content": "192.0.2.99"},
            {"name": "x.example.org"}]
    k = by_key(await poll(cf, zones=False, tunnels=False, records=recs))
    assert k["dns www.example.com A"].severity is Severity.OK
    assert k["dns api.example.com"].severity is Severity.CRIT and k["dns api.example.com"].detail == "missing"
    assert k["dns www.example.com A #2"].severity is Severity.WARN
    assert k["dns x.example.org"].detail == "zone not readable"
    assert cf.violations == []
    cf.records["z1"] += [{"name": "v6.example.com", "type": "AAAA", "content": "2001:db8::1"},
                         {"name": "alias.example.com", "type": "CNAME", "content": "www.example.com"}]
    k = by_key(await poll(cf, zones=False, tunnels=False, records=[
        {"name": "v6.example.com", "type": "AAAA", "content": "2001:0db8:0:0::1"},
        {"name": "alias.example.com", "type": "CNAME", "content": "WWW.example.com."}]))
    assert all(i.severity is Severity.OK for i in k.values())


async def test_wrong_token_malformed_unreachable_and_secret(cf, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(cf, {"api_token": "wrong-marker-token-9999"})
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text
    for raw in ("<html>x</html>", "[]", '{"success": false, "result": []}', '{"success": true, "result": 3}'):
        cf.raw = raw
        with pytest.raises(ValueError):
            await poll(cf, tunnels=False)
    cf.raw, cf.status_override = None, 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(cf)
    with pytest.raises(Exception):
        await poll(cf, {})
    cf.status_override = None
    await cf.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(cf)


def _hours(n=24, start=1_800_000_000 - 23 * 3600):
    import datetime as d
    return [d.datetime.fromtimestamp(start + i * 3600, d.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            for i in range(n)]


async def test_ssl_mode_and_dns_count(cf):
    k = by_key(await poll(cf, tunnels=False, ssl_mode=True, dns_count=True))
    assert k["zone example.com"].detail == "Free Website, SSL full, 1 record"
    assert k["zone example.net"].detail == "Pro Website, SSL strict, 0 records"
    assert all(i.severity is Severity.OK for i in k.values())
    snap = await poll(cf, tunnels=False, ssl_mode=True, dns_count=True)
    assert snap.facts["zones"][0] == {"name": "example.com", "status": "active", "plan": "Free Website",
                                      "ssl": "full", "records": 1}
    assert cf.violations == [] and {m for m, _ in cf.requests} == {"GET"}
    # off by default: no extra requests
    cf.requests.clear()
    await poll(cf, tunnels=False)
    assert not any("settings/ssl" in q or "per_page=1&" in q + "&" for _, q in cf.requests)
    cf.forbid = {"settings/ssl"}
    with pytest.raises(AuthError, match="Zone Settings Read"):
        await poll(cf, tunnels=False, ssl_mode=True)
    cf.forbid = set()
    cf.zones[1]["status"] = "moved"
    assert by_key(await poll(cf, tunnels=False, ssl_mode=True))["zone example.net"].detail == "moved"
    cf.zones[1]["status"] = "active"
    cf.ssl["z1"] = "\x1b[2Jodd"
    cf.forbid = set()
    k = by_key(await poll(cf, tunnels=False, ssl_mode=True))
    assert "\x1b" not in k["zone example.com"].detail


async def test_traffic(cf):
    hours = _hours()
    cf.analytics["z1"] = [(t, 100 * (i + 1), 1000 * (i + 1), 1 if i == 5 else 0) for i, t in enumerate(hours)]
    cf.analytics["z2"] = [(hours[-1], 7, 70, 0), ("2020-01-01T00:00:00Z", 999, 999, 999)]
    snap = await poll(cf, tunnels=False, traffic=True)
    rows = {r["zone"]: r for r in snap.facts["traffic"]}
    assert rows["example.com"]["requests"] == [100 * (i + 1) for i in range(24)]
    assert sum(rows["example.com"]["threats"]) == 1
    assert rows["example.net"]["requests"] == [0] * 23 + [7]
    assert cf.violations == [] and [m for m, _ in cf.requests].count("POST") == 2
    v = cf.queries[0]["variables"]
    assert v["since"] == hours[0] and v["zone"] == "z1"
    # cached between polls for traffic_interval; a paused zone is not queried
    plugin = CloudflarePlugin(now=lambda: NOW)
    h = Harness(plugin, {"url": cf.url, "tunnels": False, "traffic": True}, SEC)
    try:
        cf.queries.clear()
        await plugin.poll(h.ctx)
        await plugin.poll(h.ctx)
        assert len(cf.queries) == 2
        plugin._now = lambda: NOW + 301
        cf.zones[1]["paused"] = True
        snap = await plugin.poll(h.ctx)
        assert len(cf.queries) == 3 and [r["zone"] for r in snap.facts["traffic"]] == ["example.com"]
    finally:
        await h.sessions.close()
    # a plan that cannot query: shown per zone; a missing permission: auth failed
    cf.zones[1]["paused"] = False
    cf.graphql_errors = [{"message": "zone does not have access to the requested range", "extensions": {}}]
    rows = (await poll(cf, tunnels=False, traffic=True)).facts["traffic"]
    assert rows[0]["error"].startswith("zone does not have access")
    cf.graphql_errors = [{"message": "not authorized for that account", "extensions": {"code": "authz"}}]
    with pytest.raises(AuthError, match="Analytics Read"):
        await poll(cf, tunnels=False, traffic=True)
    cf.graphql_errors = None
    cf.forbid = {"graphql"}
    with pytest.raises(AuthError, match="Analytics Read"):
        await poll(cf, tunnels=False, traffic=True)


async def test_traffic_widget(cf):
    from ttywall.render.term import LINUX

    hours = _hours()
    cf.analytics["z1"] = [(t, 1000 + 50 * i, 2_000_000 * (i + 1), 3 if i > 20 else 0) for i, t in enumerate(hours)]
    cf.analytics["z2"] = [(t, 10 * (i % 5), 4000, 0) for i, t in enumerate(hours)]
    view = view_of(await poll(cf, tunnels=False, traffic=True), now=NOW)
    check_golden("cloudflare_traffic", CloudflarePlugin.widgets["traffic"]({}), view)
    for size in ((40, 8), (160, 45), (240, 67), (12, 3), (1, 1), (0, 0)):
        render(CloudflarePlugin.widgets["traffic"]({"max": 1}), view, *size, LINUX)
    cf.graphql_errors = [{"message": "plan limit", "extensions": {}}]
    view = view_of(await poll(cf, tunnels=False, traffic=True), now=NOW)
    render(CloudflarePlugin.widgets["traffic"]({}), view, 40, 8, LINUX)


async def test_test_action(cf):
    plugin = CloudflarePlugin()
    h = Harness(plugin, {"url": cf.url}, SEC)
    try:
        assert await plugin.test(h.ctx) == "connected; 2 zones"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(cf):
    cf.zones[0]["status"] = "pending"
    cf.tunnels[0].update(status="down", connections=[])
    view = view_of(await poll(cf), now=NOW)
    for wn in ("summary", "monitors", "problems"):
        check_golden(f"cloudflare_{wn}", CloudflarePlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(cf):
    from ttywall.render.term import LINUX

    snap = await poll(cf)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in CloudflarePlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
