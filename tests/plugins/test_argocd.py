"""argocd plugin against the fake Kubernetes API serving argoproj.io (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.argocd import TOKEN, FakeArgocd, app
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.argocd import AppsWidget, ArgocdPlugin, SummaryWidget
from ttywall.plugins.base import validate_options
from ttywall.plugins._common import ProblemsWidget

NOW = 1_800_000_000.0


async def poll(fake, plugin=None, secrets=None, **config):
    plugin = plugin or ArgocdPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def ar():
    f = FakeArgocd()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(ArgocdPlugin.config_schema)
    ok = {"id": "a", "type": "argocd", "api_server": "https://192.0.2.10:6443"}
    validate_options(ArgocdPlugin, ok)
    validate_options(ArgocdPlugin, {**ok, "namespace": ""})
    for bad in ({**ok, "bogus": 1}, {**ok, "namespace": "Bad Ns"}, {**ok, "severity": {"degraded": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ArgocdPlugin, bad)


async def test_healthy(ar):
    snap = await poll(ar)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert set(by_key(snap)) == {"app/argocd/web", "app/argocd/db", "app/argocd/cache"}
    assert snap.facts["app_count"] == 3 and snap.facts["apps_healthy"] == 3
    assert ar.violations == []


async def test_health_and_failed_sync(ar):
    ar.apps = [app("a", "Degraded", message="pod crash"), app("b", "Missing"),
               app("c", "Healthy", "OutOfSync", "Failed", message="hook failed"),
               app("d", "Healthy", "Synced", "Failed"),  # stale failure: synced again
               app("e", "Suspended"), app("f", "Unknown", "Unknown")]
    k = by_key(await poll(ar))
    assert k["app/argocd/a"].severity is Severity.CRIT and "pod crash" in k["app/argocd/a"].detail
    assert k["app/argocd/b"].severity is Severity.CRIT
    assert k["app/argocd/c"].severity is Severity.WARN and "hook failed" in k["app/argocd/c"].detail
    assert k["app/argocd/d"].severity is Severity.OK
    assert k["app/argocd/e"].severity is Severity.OK
    assert k["app/argocd/f"].severity is Severity.INFO
    k = by_key(await poll(ar, severity={"degraded": "warn", "sync_failed": "crit"}))
    assert k["app/argocd/a"].severity is Severity.WARN and k["app/argocd/c"].severity is Severity.CRIT


async def test_grace_for_out_of_sync_and_progressing(ar):
    """A problem appears and clears (and info comes first, for the grace time)."""
    ar.apps = [app("a", "Healthy", "OutOfSync"), app("b", "Progressing")]
    t = [NOW]
    plugin = ArgocdPlugin(now=lambda: t[0])
    k = by_key(await poll(ar, plugin))
    assert k["app/argocd/a"].severity is Severity.INFO and k["app/argocd/b"].severity is Severity.INFO
    t[0] = NOW + 601
    k = by_key(await poll(ar, plugin))
    assert k["app/argocd/a"].severity is Severity.INFO  # out of sync is info by default (manual sync)
    assert k["app/argocd/b"].severity is Severity.WARN
    k = by_key(await poll(ar, plugin, severity={"out_of_sync": "warn"}))
    assert k["app/argocd/a"].severity is Severity.WARN
    ar.apps = [app("a"), app("b")]  # recovers, the clock resets
    assert all(i.severity is Severity.OK for i in (await poll(ar, plugin)).items)
    ar.apps = [app("a", "Healthy", "OutOfSync")]
    assert by_key(await poll(ar, plugin, severity={"out_of_sync": "warn"}))["app/argocd/a"].severity is Severity.INFO
    k = by_key(await poll(ar, grace=0, severity={"out_of_sync": "warn"}))
    assert k["app/argocd/a"].severity is Severity.WARN
    k = by_key(await poll(ar, grace=0))
    assert k["app/argocd/a"].severity is Severity.INFO


async def test_grace_has_its_own_clock(ar):
    """Degraded for an hour, then a new sync starts: the out-of-sync part still gets its grace time."""
    t = [NOW]
    plugin = ArgocdPlugin(now=lambda: t[0])
    ar.apps = [app("a", "Degraded")]
    assert by_key(await poll(ar, plugin))["app/argocd/a"].severity is Severity.CRIT
    t[0] = NOW + 3600
    ar.apps = [app("a", "Progressing")]
    item = by_key(await poll(ar, plugin))["app/argocd/a"]
    assert item.severity is Severity.INFO and item.since == NOW  # the item keeps its first time
    t[0] = NOW + 3600 + 601
    assert by_key(await poll(ar, plugin))["app/argocd/a"].severity is Severity.WARN


async def test_namespaces_and_ignore(ar):
    ar.apps = [app("web"), app("x", "Degraded", ns="team-a", project="p1"), app("y", "Degraded", ns="team-a")]
    assert set(by_key(await poll(ar))) == {"app/argocd/web"}
    k = by_key(await poll(ar, namespace=""))
    assert set(k) == {"app/argocd/web", "app/team-a/x", "app/team-a/y"} and k["app/team-a/x"].title == "team-a/x"
    assert "app/team-a/x" not in by_key(await poll(ar, namespace="", ignore_apps=["p1/*"]))
    assert "app/team-a/y" not in by_key(await poll(ar, namespace="", ignore_apps=["team-a/y"]))


async def test_paging(ar):
    ar.page = 1
    assert (await poll(ar)).facts["app_count"] == 3
    assert ar.violations == []


async def test_errors(ar):
    with pytest.raises(AuthError):
        await poll(ar, secrets={"token": "wrong"})
    ar.status = 403
    with pytest.raises(AuthError):
        await poll(ar)
    ar.status = 404
    with pytest.raises(ValueError, match="Argo CD"):
        await poll(ar)
    ar.status = 500
    with pytest.raises(ConnectionError):
        await poll(ar)
    ar.status = 0
    ar.raw = "<html>"
    with pytest.raises(ValueError):
        await poll(ar)
    ar.raw = '{"items": 5}'
    with pytest.raises(ValueError):
        await poll(ar)
    f = FakeArgocd()
    url = await f.start()
    await f.stop()
    plugin = ArgocdPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": url}, {"token": TOKEN})
    try:
        with pytest.raises(Exception):
            await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_secret_does_not_leak(ar, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(ar)
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text
    ar.status = 403
    with pytest.raises(AuthError) as e:
        await poll(ar)
    assert TOKEN not in str(e.value)


async def test_test_and_readonly(ar):
    plugin = ArgocdPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": ar.url}, {"token": TOKEN})
    try:
        assert await plugin.test(h.ctx) == "connected; 3 applications"
    finally:
        await h.sessions.close()
    assert {m for m, _ in ar.requests} == {"GET"} and ar.violations == []


async def test_golden_frames(ar):
    ar.apps = [app("web"), app("db", "Degraded", project="data", message="crashloop"),
               app("cache", "Progressing", "OutOfSync"), app("jobs", "Healthy", "OutOfSync", "Failed", message="hook")]
    snap = await poll(ar, grace=0)
    view = view_of(snap, NOW)
    check_golden("argocd_summary", SummaryWidget(), view)
    check_golden("argocd_apps", AppsWidget(), view)
    check_golden("argocd_problems", ProblemsWidget(), view)
    empty = view_of(type(snap)(items=(), facts={"apps": [], "app_count": 0}), NOW)
    check_golden("argocd_empty", AppsWidget(), empty)
