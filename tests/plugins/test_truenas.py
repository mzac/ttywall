"""truenas plugin against the fake TrueNAS API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.truenas import TIB, FakeTruenas, disk
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.truenas import TruenasPlugin

NOW = 1_800_000_000.0
KEY = "synthetic-truenas-key-0001"
SEC = {"api_key": KEY}


async def poll(fake, secrets=SEC, **config):
    plugin = TruenasPlugin(now=lambda: NOW)
    h = Harness(plugin, {"url": fake.url, **config}, secrets)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def nas():
    f = FakeTruenas()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(TruenasPlugin.config_schema)
    validate_options(TruenasPlugin, {"id": "a", "type": "truenas", "url": "https://nas.example.com"})
    for bad in ({"id": "a", "type": "truenas"},
                {"id": "a", "type": "truenas", "url": "https://x", "severity": {"pool_full": "boom"}},
                {"id": "a", "type": "truenas", "url": "https://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TruenasPlugin, bad)
    assert set(TruenasPlugin.secrets) == {"api_key"}
    assert TruenasPlugin.check_config({"warn_usage": 90, "crit_usage": 80}) is not None


async def test_healthy(nas):
    snap = await poll(nas)
    k = by_key(snap)
    assert k["pool/tank"].severity is Severity.OK and not [i for i in snap.items if i.severity > Severity.OK]
    assert snap.facts["pool_count"] == 1 and snap.facts["alert_count"] == 0 and snap.facts["task_count"] == 2


async def test_alert_levels_and_dismissed(nas):
    nas.alerts = [nas.alert("a1", "CRITICAL", "pool is bad"), nas.alert("a2", "WARNING", "smart"),
                  nas.alert("a3", "NOTICE", "fyi"), nas.alert("a4", "ERROR", "old", dismissed=True)]
    snap = await poll(nas)
    k = by_key(snap)
    assert (k["alert/a1"].severity, k["alert/a2"].severity, k["alert/a3"].severity, k["alert/a4"].severity) == (
        Severity.CRIT, Severity.WARN, Severity.INFO, Severity.CRIT)
    assert k["alert/a4"].upstream_ack and not k["alert/a1"].upstream_ack
    assert snap.facts["alert_count"] == 3 and snap.facts["alert_dismissed"] == 1 and snap.facts["alert_worst"] == "critical"
    assert "alert/a4" not in by_key(await poll(nas, include_dismissed=False))
    k = by_key(await poll(nas, severity={"alert_warning": "crit"}))
    assert k["alert/a2"].severity is Severity.CRIT
    nas.alerts = [{"level": "WEIRD", "formatted": "new level"}, {"level": "INFO", "klass": "K", "formatted": "no id"}]
    k = by_key(await poll(nas))  # an unknown level is a warning, an alert without an id still gets its own key
    assert k["alert/-0"].severity is Severity.WARN and k["alert/K-1"].severity is Severity.INFO
    nas.alerts = []  # a problem clears when TrueNAS drops the alert
    assert not [i for i in (await poll(nas)).items if i.key.startswith("alert/")]


async def test_pool_problems(nas):
    nas.pools[0]["allocated"] = int(8.6 * TIB)
    assert by_key(await poll(nas))["pool/tank"].severity is Severity.WARN
    nas.pools[0]["allocated"] = int(9.7 * TIB)
    assert by_key(await poll(nas))["pool/tank"].severity is Severity.CRIT
    assert by_key(await poll(nas, crit_usage=99))["pool/tank"].severity is Severity.WARN
    nas.pools[0]["allocated"] = 4 * TIB
    nas.pools[0]["status"] = "DEGRADED"
    assert by_key(await poll(nas))["pool/tank"].severity is Severity.CRIT
    nas.pools[0]["status"] = "ONLINE"
    nas.pools[0]["healthy"] = False
    snap = await poll(nas)
    assert by_key(snap)["pool/tank"].severity is Severity.CRIT and by_key(snap)["pool/tank"].detail == "not healthy"
    assert snap.facts["pools_unhealthy"] == 1
    nas.pools[0]["healthy"] = True
    nas.pools[0]["scan"]["errors"] = 3
    k = by_key(await poll(nas))["pool/tank"]
    assert k.severity is Severity.WARN and "scrub found 3 errors" in k.detail
    nas.pools[0]["scan"]["errors"] = 0
    assert by_key(await poll(nas))["pool/tank"].severity is Severity.OK


async def test_disks_and_pool_filter(nas):
    kids = nas.pools[0]["topology"]["data"][0]["children"]
    kids[0] = disk("sda", checksum_errors=2)
    kids[1] = disk("sdb", status="FAULTED")
    k = by_key(await poll(nas))
    assert k["disk/tank/sda"].severity is Severity.WARN and k["disk/tank/sdb"].severity is Severity.CRIT
    assert (await poll(nas)).facts["disks_bad"] == 2
    assert not [i for i in (await poll(nas, pools=["other"])).items]
    kids[0], kids[1] = disk("sda"), disk("sdb")
    nas.pools[0]["topology"]["spare"] = [disk("sdc", status="AVAIL"), disk("sdd", status="INUSE"),
                                         disk("sde", status="FAULTED")]
    k = by_key(await poll(nas))  # a waiting or used spare is fine, a faulted one is not
    assert [key for key in k if key.startswith("disk/")] == ["disk/tank/sde"]


async def test_tasks(nas):
    nas.replication[0]["state"] = {"state": "ERROR", "error": "connection lost", "datetime": {"$date": 1_799_996_400_000}}
    nas.snapshots[0]["state"] = {"state": "ERROR", "error": "no space"}
    snap = await poll(nas)
    k = by_key(snap)
    assert k["task/replication/1"].severity is Severity.WARN and "1h ago" in k["task/replication/1"].detail
    assert k["task/snapshot/3"].severity is Severity.WARN and snap.facts["tasks_failed"] == 2
    assert not [i for i in (await poll(nas, tasks=False)).items if i.key.startswith("task/")]
    nas.replication = None  # an endpoint a version does not have
    assert "task/replication/1" not in by_key(await poll(nas))


async def test_errors_and_read_only(nas, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(nas, {"api_key": "wrong-marker-key-9999"})
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text
    for raw in ("<html>x</html>", "{}"):
        nas.raw = raw
        with pytest.raises(ValueError):
            await poll(nas)
    nas.raw, nas.status_override = None, 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(nas)
    with pytest.raises(Exception):  # the secret is required
        await poll(nas, {})
    assert nas.violations == [] and {m for m, _ in nas.requests} == {"GET"}
    assert KEY not in caplog.text
    plugin = TruenasPlugin()
    h = Harness(plugin, {"url": nas.url}, SEC)
    try:
        with pytest.raises(RuntimeError):
            await plugin._get(h.ctx, "/alert/dismiss")
    finally:
        await h.sessions.close()


async def test_connection_test_and_unreachable(nas):
    plugin = TruenasPlugin()
    h = Harness(plugin, {"url": nas.url}, SEC)
    try:
        assert await plugin.test(h.ctx) == "connected; 1 pool"
    finally:
        await h.sessions.close()
    await nas.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(nas)


async def test_widget_golden_frames(nas):
    nas.alerts = [nas.alert("a1", "CRITICAL", "Pool tank is degraded"), nas.alert("a2", "WARNING", "Disk sdb SMART"),
                  nas.alert("a3", "ERROR", "Old replication error", dismissed=True)]
    nas.pools.append({**nas.pools[0], "name": "scratch", "allocated": int(9 * TIB)})
    nas.pools[0]["status"] = "DEGRADED"
    nas.replication[0]["state"] = {"state": "ERROR", "error": "x"}
    view = view_of(await poll(nas), now=NOW)
    for wn in ("summary", "pools", "alerts", "problems"):
        check_golden(f"truenas_{wn}", TruenasPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(nas):
    from ttywall.render.term import LINUX

    snap = await poll(nas)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in TruenasPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(TruenasPlugin.widgets["alerts"]({"only_active": True, "max": 2}), view, 80, 24, LINUX)
