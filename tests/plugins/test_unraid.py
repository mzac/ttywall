"""unraid plugin against the fake Unraid GraphQL API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.unraid import GB, FakeUnraid, disk
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.unraid import QUERY, UnraidPlugin

NOW = 1_800_000_000.0
KEY = "synthetic-unraid-key-0001"
SEC = {"api_key": KEY}


async def poll(fake, secrets=SEC, **config):
    plugin = UnraidPlugin()
    h = Harness(plugin, {"url": fake.url, **config}, secrets)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def srv():
    f = FakeUnraid()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(UnraidPlugin.config_schema)
    validate_options(UnraidPlugin, {"id": "a", "type": "unraid", "url": "https://tower.example.com"})
    for bad in ({"id": "a", "type": "unraid"},
                {"id": "a", "type": "unraid", "url": "https://x", "severity": {"cache_full": "boom"}},
                {"id": "a", "type": "unraid", "url": "https://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(UnraidPlugin, bad)
    assert set(UnraidPlugin.secrets) == {"api_key"}


def test_query_is_a_plain_query():
    assert QUERY.startswith("query ") and "mutation" not in QUERY and "subscription" not in QUERY


async def test_healthy(srv):
    snap = await poll(srv)
    k = by_key(snap)
    assert not [i for i in snap.items if i.severity > Severity.OK]
    assert set(k) == {"array", "data/disk1", "data/disk2", "parity/parity", "cache/cache", "parity"}  # empty slot skipped
    assert snap.facts["disk_count"] == 4 and snap.facts["started"] and snap.facts["array_pct"] == 33.3
    assert snap.facts["cache_pct"] == 20.0


async def test_array_states(srv):
    srv.array["state"] = "STOPPED"
    assert by_key(await poll(srv))["array"].severity is Severity.CRIT
    srv.array["state"] = "RECON_DISK"
    assert by_key(await poll(srv))["array"].severity is Severity.WARN
    srv.array["state"] = "DISABLE_DISK"
    assert by_key(await poll(srv))["array"].severity is Severity.CRIT
    assert by_key(await poll(srv, severity={"array_degraded": "warn"}))["array"].severity is Severity.WARN
    srv.array["state"] = "STARTED"
    assert by_key(await poll(srv))["array"].severity is Severity.OK


async def test_disk_problems_appear_and_clear(srv):
    srv.array["disks"][0] = disk("disk1", "DISK_DSBL")
    srv.array["disks"][1] = disk("disk2", numErrors=4, temp=61)
    srv.array["parities"][0] = disk("parity", "DISK_NP_MISSING", type_="PARITY")
    snap = await poll(srv)
    k = by_key(snap)
    assert k["data/disk1"].severity is Severity.CRIT and "disabled" in k["data/disk1"].detail
    assert k["data/disk2"].severity is Severity.WARN and "4 errors" in k["data/disk2"].detail and "61 C" in k["data/disk2"].detail
    assert k["parity/parity"].severity is Severity.CRIT and snap.facts["disks_bad"] == 3
    assert by_key(await poll(srv, warn_temp=0, severity={"disk_errors": "ok"}))["data/disk2"].severity is Severity.OK
    # a missing disk without a name is still a problem; an empty slot without one is not
    srv.array["disks"][1] = {**disk("x", "DISK_NP_MISSING"), "name": None, "device": None}
    k = by_key(await poll(srv))
    assert k["data/data1"].severity is Severity.CRIT and k["data/data1"].detail == "missing"
    srv.array["disks"][0], srv.array["disks"][1] = disk("disk1"), disk("disk2")
    srv.array["parities"][0] = disk("parity", type_="PARITY")
    assert not [i for i in (await poll(srv)).items if i.severity > Severity.OK]


async def test_cache_usage(srv):
    srv.array["caches"][0] = disk("cache", type_="CACHE", fsSize=str(1000 * GB), fsUsed=str(910 * GB), fsFree=str(90 * GB))
    k = by_key(await poll(srv))["cache/cache"]
    assert k.severity is Severity.WARN and "91% full" in k.detail
    assert by_key(await poll(srv, warn_cache=95))["cache/cache"].severity is Severity.OK
    # a data disk that is nearly full is not a cache problem
    srv.array["caches"][0] = disk("cache", type_="CACHE")
    srv.array["disks"][0] = disk("disk1", fsSize=str(1000 * GB), fsUsed=str(990 * GB), fsFree=str(10 * GB))
    assert by_key(await poll(srv))["data/disk1"].severity is Severity.OK


async def test_parity_check(srv):
    srv.array["parityCheckStatus"] = {"status": "COMPLETED", "errors": 12, "progress": 100, "running": False}
    k = by_key(await poll(srv))["parity"]
    assert k.severity is Severity.WARN and "12 errors" in k.detail
    srv.array["parityCheckStatus"] = {"status": "FAILED", "errors": 0}
    assert by_key(await poll(srv))["parity"].severity is Severity.WARN
    srv.array["parityCheckStatus"] = {"status": "RUNNING", "errors": 0, "progress": 42.0, "running": True}
    snap = await poll(srv)
    assert by_key(snap)["parity"].severity is Severity.OK and snap.facts["parity_running"]
    assert "42%" in by_key(snap)["parity"].detail
    srv.array["parityCheckStatus"] = {"status": "PAUSED", "errors": 0, "progress": 50.0, "running": False, "paused": True}
    assert by_key(await poll(srv))["parity"].detail == "paused 50%"
    srv.array["parityCheckStatus"] = None
    assert "parity" not in by_key(await poll(srv))


async def test_errors_and_read_only(srv, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(srv, {"api_key": "wrong-marker-key-9999"})
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text
    srv.errors = [{"message": "Unauthorized", "extensions": {"code": "UNAUTHENTICATED"}}]
    with pytest.raises(AuthError):
        await poll(srv)
    srv.errors = [{"message": "Cannot query field x"}]
    with pytest.raises(ValueError, match="GraphQL error"):
        await poll(srv)
    srv.errors = None
    for raw in ("<html>x</html>", "{}", "[]", '{"data": {"array": 3}}'):
        srv.raw = raw
        with pytest.raises(ValueError):
            await poll(srv)
    srv.raw, srv.status_override = None, 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(srv)
    with pytest.raises(Exception):  # the secret is required
        await poll(srv, {})
    # every request was a POST of the one fixed query: no mutation, no subscription, no other path
    assert srv.violations == [] and {m for m, _ in srv.requests} == {"POST"}
    assert set(srv.documents) == {QUERY}
    assert KEY not in caplog.text
    plugin = UnraidPlugin()
    h = Harness(plugin, {"url": srv.url}, SEC)
    try:
        with pytest.raises(RuntimeError):
            await plugin._query(h.ctx, "mutation { array { stop } }")
        with pytest.raises(RuntimeError):
            await plugin._query(h.ctx, "query " + "x" * 3)
    finally:
        await h.sessions.close()


async def test_connection_test_and_unreachable(srv):
    plugin = UnraidPlugin()
    h = Harness(plugin, {"url": srv.url + "/graphql"}, SEC)  # the /graphql path may be given
    try:
        assert await plugin.test(h.ctx) == "connected; array started"
    finally:
        await h.sessions.close()
    await srv.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(srv)


async def test_widget_golden_frames(srv):
    srv.array["disks"][0] = disk("disk1", "DISK_DSBL", temp=None)
    srv.array["disks"][1] = disk("disk2", numErrors=3, temp=58)
    srv.array["caches"][0] = disk("cache", type_="CACHE", fsSize=str(1000 * GB), fsUsed=str(930 * GB), fsFree=str(70 * GB))
    srv.array["parityCheckStatus"] = {"status": "RUNNING", "errors": 0, "progress": 37.0, "running": True}
    view = view_of(await poll(srv), now=NOW)
    for wn in ("summary", "disks", "problems"):
        check_golden(f"unraid_{wn}", UnraidPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(srv):
    from ttywall.render.term import LINUX

    snap = await poll(srv)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in UnraidPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(UnraidPlugin.widgets["disks"]({"only_problems": True}), view, 80, 24, LINUX)
