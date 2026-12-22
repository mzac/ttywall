"""fleet plugin against the fake Fleet API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.fleet import FakeFleet, host, policy
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.fleet import FleetPlugin

NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z
TOKEN = "synthetic-fleet-token-0001"
SEC = {"api_token": TOKEN}
OLD = "2027-01-01T08:00:00Z"  # 14 days before NOW
RECENT = "2027-01-14T08:00:00Z"  # 1 day


async def poll(fake, secrets=SEC, **config):
    p = FleetPlugin(now=lambda: NOW)
    h = Harness(p, {"url": fake.url, **config}, secrets)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def run_test(fake, **config):
    p = FleetPlugin()
    h = Harness(p, {"url": fake.url, **config}, SEC)
    try:
        return await p.test(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def fleet():
    f = FakeFleet()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(FleetPlugin.config_schema)
    validate_options(FleetPlugin, {"id": "a", "type": "fleet", "url": "https://fleet.example.com", "interval": 600})
    for bad in ({"id": "a", "type": "fleet"},
                {"id": "a", "type": "fleet", "url": "https://x", "severity": {"offline": "boom"}},
                {"id": "a", "type": "fleet", "url": "https://x", "offline_days": -1},
                {"id": "a", "type": "fleet", "url": "https://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(FleetPlugin, bad)
    validate_options(FleetPlugin, {"id": "a", "type": "fleet", "url": "https://x", "api_token_file": "/k"})
    assert set(FleetPlugin.secrets) == {"api_token"}


async def test_healthy_has_no_problems(fleet):
    snap = await poll(fleet)
    assert snap.items == ()
    f = snap.facts
    assert (f["total"], f["online"], f["offline"], f["stale"], f["failing_policies"]) == (2, 2, 0, 0, 0)


async def test_offline_hosts_and_policies_appear_and_clear(fleet):
    fleet.hosts += [host(3, "laptop1", "offline", OLD, "darwin", "Staff"), host(4, "node3", "offline", RECENT),
                    host(5, "old1", "mia", "0001-01-01T00:00:00Z"), host(6, "new1", "new")]
    fleet.policies = [policy(1, "Disk encryption on", 3, 2), policy(2, "Firewall on", 1, 4, critical=True),
                      policy(3, "Fine", 0, 6), policy(4, "Fresh", None, 0)]
    snap = await poll(fleet)
    k = by_key(snap)
    assert set(k) == {"host laptop1", "host old1", "policy Disk encryption on", "policy Firewall on"}
    assert k["host laptop1"].severity is Severity.INFO and k["host laptop1"].detail == "offline 14d"
    assert k["host old1"].detail == "never seen"
    assert k["policy Disk encryption on"].severity is Severity.INFO
    assert k["policy Firewall on"].severity is Severity.WARN and "critical" in k["policy Firewall on"].detail
    f = snap.facts
    assert (f["total"], f["online"], f["offline"], f["stale"], f["failing_policies"]) == (6, 3, 3, 2, 2)
    assert [h["name"] for h in f["hosts"]] == ["old1", "laptop1"]
    assert f["policies"][0]["name"] == "Firewall on"  # critical first
    # options: threshold, severity, policies off, min_failing
    k = by_key(await poll(fleet, offline_days=30, policies=False, severity={"offline": "warn"}))
    assert set(k) == {"host old1"} and k["host old1"].severity is Severity.WARN
    assert set(by_key(await poll(fleet, min_failing=2))) == {"host laptop1", "host old1", "policy Disk encryption on"}
    # clears
    fleet.hosts[2]["status"], fleet.hosts[2]["seen_time"] = "online", "2027-01-15T07:59:00Z"
    fleet.hosts[4]["status"] = "online"
    fleet.policies = []
    snap = await poll(fleet)
    assert snap.items == () and snap.facts["failing_policies"] == 0
    assert fleet.violations == [] and {m for m, _ in fleet.requests} == {"GET"}


async def test_paging_and_test_method(fleet):
    fleet.hosts = [host(i, f"node{i}", "offline", OLD) for i in range(1, 1202)]
    fleet.hosts += [host(i, f"up{i}") for i in range(1202, 1300)]
    snap = await poll(fleet)
    assert snap.facts["total"] == 1299 and snap.facts["stale"] == len(snap.items) == 1201
    assert fleet.page_size_seen == [500, 500, 500]  # only offline hosts are listed
    assert all("status=offline" in path for m, path in fleet.requests if "/hosts" in path)
    assert await run_test(fleet) == "connected; 1299 hosts"
    fleet.hosts = [host(1, "node1")]
    assert await run_test(fleet) == "connected; 1 host"


async def test_wrong_token_malformed_and_status(fleet, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(fleet, {"api_token": "wrong-marker-token-9999"})
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text
    for raw in ("<html>x</html>", "[]", '{"hosts": 3}', '{"totals_hosts_count": "3"}'):
        fleet.raw = raw
        with pytest.raises(ValueError):
            await poll(fleet)
    fleet.raw, fleet.status_override = None, 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(fleet)
    with pytest.raises(Exception):  # the secret is required
        await poll(fleet, {})


async def test_unknown_status_is_judged_by_seen_time(fleet):
    fleet.hosts += [host(3, "odd1", "missing", OLD), host(4, "odd2", "weird", RECENT)]
    assert set(by_key(await poll(fleet))) == {"host odd1"}


async def test_secret_never_in_snapshot(fleet):
    snap = await poll(fleet)
    assert TOKEN not in repr(snap)


async def test_widget_golden_frames(fleet):
    fleet.hosts += [host(3, "laptop1", "offline", OLD, "darwin", "Staff"), host(5, "old1", "mia", "0001-01-01T00:00:00Z")]
    fleet.policies = [policy(1, "Disk encryption on", 3, 2), policy(2, "Firewall on", 1, 4, critical=True)]
    view = view_of(await poll(fleet), now=NOW)
    for wn in ("summary", "hosts", "policies", "problems"):
        check_golden(f"fleet_{wn}", FleetPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(fleet):
    from ttywall.render.term import LINUX

    fleet.hosts.append(host(3, "laptop1", "offline", OLD))
    fleet.policies = [policy(1, "Disk encryption on", 3, 2)]
    snap = await poll(fleet)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in FleetPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(FleetPlugin.widgets["hosts"]({"max": 1}), view, 80, 24, LINUX)


async def test_unreachable_raises(fleet):
    await fleet.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(fleet)


async def test_policies_off_says_so(fleet):
    from ttywall.render.term import LINUX

    fleet.policies = [policy(1, "Disk encryption on", 3, 2)]
    snap = await poll(fleet, policies=False)
    assert snap.items == () and "failing_policies" not in snap.facts and "policies" not in snap.facts
    view = view_of(snap, now=NOW)
    assert "not read" in render(FleetPlugin.widgets["summary"]({}), view, 80, 24, LINUX)
    assert "all pass" not in render(FleetPlugin.widgets["summary"]({}), view, 80, 24, LINUX)
    assert "not read" in render(FleetPlugin.widgets["policies"]({}), view, 80, 24, LINUX)
