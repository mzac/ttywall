"""cnpg plugin against the fake Kubernetes API serving postgresql.cnpg.io (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.cnpg import TOKEN, FakeCnpg, cluster
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._common import ProblemsWidget
from ttywall.plugins.base import validate_options
from ttywall.plugins.cnpg import ClustersWidget, CnpgPlugin, SummaryWidget

NOW = 1_800_000_000.0


async def poll(fake, plugin=None, secrets=None, **config):
    plugin = plugin or CnpgPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": fake.url, "namespace": "databases", **config},
                {"token": TOKEN} if secrets is None else secrets)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def pg():
    f = FakeCnpg()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(CnpgPlugin.config_schema)
    ok = {"id": "a", "type": "cnpg", "api_server": "https://192.0.2.10:6443"}
    validate_options(CnpgPlugin, ok)
    validate_options(CnpgPlugin, {**ok, "namespace": ""})
    for bad in ({**ok, "bogus": 1}, {**ok, "namespace": "Bad Ns"}, {**ok, "severity": {"down": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(CnpgPlugin, bad)


async def test_healthy(pg):
    snap = await poll(pg)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert set(by_key(snap)) == {"cluster/databases/pg-main", "cluster/databases/pg-app", "cluster/databases/pg-cache"}
    assert snap.facts["cluster_count"] == 3 and snap.facts["instances_ready"] == 6
    assert pg.violations == []


async def test_problems_appear_and_clear(pg):
    pg.apps = [cluster("a", 3, 0, phase="Waiting for the instances to become active"),
               cluster("b", 3, primary=None),
               cluster("c", 3, 2, phase="Creating a new replica"),
               cluster("d", phase="Unrecoverable"),
               cluster("e", archiving=False),
               cluster("f", 3, 0, primary=None, hibernated=True, phase="Cluster in healthy state")]
    k = by_key(await poll(pg, grace=0))
    p = "cluster/databases/"
    assert k[p + "a"].severity is Severity.CRIT and "no instance ready" in k[p + "a"].detail
    assert k[p + "b"].severity is Severity.CRIT and "no primary" in k[p + "b"].detail
    assert k[p + "c"].severity is Severity.WARN and "2/3" in k[p + "c"].detail
    assert k[p + "d"].severity is Severity.CRIT
    assert k[p + "e"].severity is Severity.WARN and "archiving" in k[p + "e"].detail
    assert k[p + "f"].severity is Severity.OK and k[p + "f"].detail == "hibernated"
    k = by_key(await poll(pg, grace=0, severity={"degraded": "crit", "archiving": "info"}))
    assert k[p + "c"].severity is Severity.CRIT and k[p + "e"].severity is Severity.INFO
    pg.apps = [cluster(n) for n in "abcdef"]
    assert all(i.severity is Severity.OK for i in (await poll(pg)).items)


async def test_grace_for_failover_and_rollout(pg):
    t = [NOW]
    plugin = CnpgPlugin(now=lambda: t[0])
    pg.apps = [cluster("a", 3, 2, phase="Switchover in progress"), cluster("b", 3, primary=None, phase="Failing over")]
    k = by_key(await poll(pg, plugin))
    assert k["cluster/databases/a"].severity is Severity.INFO and k["cluster/databases/b"].severity is Severity.INFO
    assert "for " in k["cluster/databases/a"].detail or "for " in k["cluster/databases/b"].detail
    t[0] = NOW + 601
    k = by_key(await poll(pg, plugin))
    assert k["cluster/databases/a"].severity is Severity.WARN and k["cluster/databases/b"].severity is Severity.CRIT
    pg.apps = [cluster("a"), cluster("b")]  # recovers, the clock resets
    assert all(i.severity is Severity.OK for i in (await poll(pg, plugin)).items)
    pg.apps = [cluster("a", 3, 2)]
    assert by_key(await poll(pg, plugin))["cluster/databases/a"].severity is Severity.INFO


async def test_namespaces_and_ignore(pg):
    pg.apps = [cluster("a"), cluster("x", 3, 0, ns="team-a"), cluster("y", 3, 0, ns="team-a")]
    assert set(by_key(await poll(pg))) == {"cluster/databases/a"}
    k = by_key(await poll(pg, namespace=""))
    assert set(k) == {"cluster/databases/a", "cluster/team-a/x", "cluster/team-a/y"}
    assert k["cluster/team-a/x"].title == "team-a/x"
    assert "cluster/team-a/x" not in by_key(await poll(pg, namespace="", ignore_clusters=["team-a/x"]))
    assert "cluster/team-a/y" not in by_key(await poll(pg, namespace="", ignore_clusters=["y"]))


async def test_paging(pg):
    pg.page = 1
    assert (await poll(pg)).facts["cluster_count"] == 3
    assert pg.violations == []


async def test_errors(pg):
    with pytest.raises(AuthError):
        await poll(pg, secrets={"token": "wrong"})
    pg.status = 403
    with pytest.raises(AuthError):
        await poll(pg)
    pg.status = 404
    with pytest.raises(ValueError, match="CloudNativePG"):
        await poll(pg)
    pg.status = 500
    with pytest.raises(ConnectionError):
        await poll(pg)
    pg.status = 0
    pg.raw = "<html>"
    with pytest.raises(ValueError):
        await poll(pg)
    pg.raw = '{"items": 5}'
    with pytest.raises(ValueError):
        await poll(pg)
    f = FakeCnpg()
    url = await f.start()
    await f.stop()
    plugin = CnpgPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": url}, {"token": TOKEN})
    try:
        with pytest.raises(Exception):
            await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_malformed_objects_are_skipped_or_defaulted(pg):
    pg.apps = [{"metadata": {}}, {"metadata": {"name": "z", "namespace": "databases"}, "spec": {"instances": "x"},
                                 "status": {"readyInstances": True, "phase": 5}}]
    snap = await poll(pg)
    assert set(by_key(snap)) == {"cluster/databases/z"}


async def test_secret_does_not_leak(pg, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(pg)
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text
    pg.status = 403
    with pytest.raises(AuthError) as e:
        await poll(pg)
    assert TOKEN not in str(e.value)


async def test_test_and_readonly(pg):
    plugin = CnpgPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": pg.url, "namespace": "databases"}, {"token": TOKEN})
    try:
        assert await plugin.test(h.ctx) == "connected; 3 clusters"
    finally:
        await h.sessions.close()
    assert {m for m, _ in pg.requests} == {"GET"} and pg.violations == []


async def test_golden_frames(pg):
    pg.apps = [cluster("pg-main"), cluster("pg-app", 3, 2, phase="Creating a new replica"),
               cluster("pg-cache", 1, 0, primary=None, phase="Setting up primary"),
               cluster("pg-old", archiving=False)]
    snap = await poll(pg, grace=0)
    view = view_of(snap, NOW)
    check_golden("cnpg_summary", SummaryWidget(), view)
    check_golden("cnpg_clusters", ClustersWidget(), view)
    old = next(r for r in snap.facts["clusters"] if r["name"] == "pg-old")
    assert old["why"] == "WAL archiving failing"  # the PHASE column shows it instead of the healthy phase
    check_golden("cnpg_problems", ProblemsWidget(), view)
    empty = view_of(type(snap)(items=(), facts={"clusters": [], "cluster_count": 0}), NOW)
    check_golden("cnpg_empty", ClustersWidget(), empty)
