"""longhorn plugin against the fake Kubernetes API serving longhorn.io (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.longhorn import GB, TOKEN, FakeLonghorn, backup, node, volume
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.core.state import Store
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins._common import ProblemsWidget
from ttywall.plugins.longhorn import LonghornPlugin, NodesWidget, SummaryWidget, VolumesWidget

NOW = 1_800_000_000.0
H = 3600


async def poll(fake, plugin=None, secrets=None, **config):
    plugin = plugin or LonghornPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def lh():
    f = FakeLonghorn(NOW)
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(LonghornPlugin.config_schema)
    ok = {"id": "a", "type": "longhorn", "api_server": "https://192.0.2.10:6443"}
    validate_options(LonghornPlugin, ok)
    for bad in ({**ok, "bogus": 1}, {**ok, "namespace": "Bad Ns"}, {**ok, "severity": {"volume_faulted": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(LonghornPlugin, bad)
    assert LonghornPlugin.check_config({"warn_usage": 90, "crit_usage": 80}) is not None
    assert LonghornPlugin.check_config({}) is None


async def test_healthy(lh):
    snap = await poll(lh)
    assert all(i.severity is Severity.OK for i in snap.items)
    k = by_key(snap)
    assert {"volume/pvc-aaa", "volume/pvc-bbb", "volume/pvc-ccc", "backup/pvc-aaa", "backup/pvc-bbb"} <= set(k)
    assert k["volume/pvc-aaa"].title == "apps/data"
    assert k["backup/pvc-aaa"].labels["backup"] == "apps/data"
    assert k["backup/pvc-aaa"].labels["backup_last_ok"] == f"{NOW - 5 * H:.0f}"
    assert "backup/pvc-ccc" not in k  # never backed up: not a backup job
    f = snap.facts
    assert f["volume_count"] == 3 and f["volumes_healthy"] == 2 and f["volumes_detached"] == 1
    assert f["node_count"] == 2 and f["disk_pct_max"] == 50.0 and f["oldest_backup"] == NOW - 5 * H
    assert lh.violations == []


async def test_faulted_and_degraded_with_rebuild(lh):
    lh.data["volumes"][0]["status"]["robustness"] = "faulted"
    lh.data["volumes"][1]["status"]["robustness"] = "degraded"
    lh.data["engines"] = [{"spec": {"volumeName": "pvc-bbb"},
                           "status": {"rebuildStatus": {"tcp://192.0.2.5:1": {"progress": 42, "state": "in_progress"}}}}]
    t = [NOW]
    plugin = LonghornPlugin(now=lambda: t[0])
    k = by_key(await poll(lh, plugin))
    assert k["volume/pvc-aaa"].severity is Severity.CRIT
    assert k["volume/pvc-bbb"].severity is Severity.INFO and "rebuilding 42%" in k["volume/pvc-bbb"].detail
    t[0] = NOW + 11 * 60  # degraded longer than 10 minutes
    snap = await poll(lh, plugin)
    assert by_key(snap)["volume/pvc-bbb"].severity is Severity.WARN
    assert snap.facts["volumes_rebuilding"] == 1
    lh.data["volumes"][1]["status"]["robustness"] = "healthy"  # recovers
    assert by_key(await poll(lh, plugin))["volume/pvc-bbb"].severity is Severity.OK
    lh.data["volumes"][1]["status"]["robustness"] = "degraded"  # the clock starts again
    assert by_key(await poll(lh, plugin))["volume/pvc-bbb"].severity is Severity.INFO
    assert (await poll(lh, degraded_after=0)).facts["volumes_degraded"] == 1


async def test_nodes_and_disks(lh):
    lh.data["nodes"] = [node("node1", 86), node("node2", 96), node("node3", 10, schedulable=False),
                        node("node4", 10, ready=False), node("node5", 10)]
    lh.data["nodes"][4]["spec"]["disks"]["disk-1"]["allowScheduling"] = False
    lh.data["nodes"][4]["status"]["diskStatus"]["disk-1"]["conditions"][0]["status"] = "False"
    k = by_key(await poll(lh))
    assert k["disk/node1/disk-1"].severity is Severity.WARN and "86% full" in k["disk/node1/disk-1"].detail
    assert k["disk/node2/disk-1"].severity is Severity.CRIT
    assert k["disk/node3/disk-1"].severity is Severity.WARN and "unschedulable" in k["disk/node3/disk-1"].detail
    assert k["node/node4"].severity is Severity.CRIT
    assert not any("node5" in key for key in k)  # scheduling turned off on purpose
    k = by_key(await poll(lh, warn_usage=90, crit_usage=99, severity={"disk_unschedulable": "info"}))
    assert "disk/node1/disk-1" not in k and k["disk/node2/disk-1"].severity is Severity.WARN


async def test_backups_late_and_failed(lh):
    store = Store(clock=lambda: NOW)
    store.register_source("lh1", 30, widgets={})
    lh.data["backups"][0] = backup("backup-1", "pvc-aaa", "Completed", NOW - 27 * H)
    lh.data["backupvolumes"][0]["status"]["lastBackupAt"] = ""
    snap = await poll(lh)
    store.publish("lh1", snap)
    late = {p.item_key: p for p in store.problems()}
    assert late["backup/pvc-aaa"].severity is Severity.WARN and "late" in late["backup/pvc-aaa"].detail
    lh.data["backups"].append(backup("backup-3", "pvc-bbb", "Error", NOW - H, "s3 timeout"))
    k = by_key(await poll(lh))
    assert k["backup-failed/pvc-bbb"].severity is Severity.WARN and "s3 timeout" in k["backup-failed/pvc-bbb"].detail
    assert k["backup/pvc-bbb"].labels["backup_last_ok"] == f"{NOW - 3 * H:.0f}"
    lh.data["backups"].append(backup("backup-4", "pvc-bbb", "Completed", NOW - 60))  # a new good one clears it
    assert "backup-failed/pvc-bbb" not in by_key(await poll(lh))
    snap = await poll(lh, backups=False)
    assert not any(i.key.startswith("backup") for i in snap.items) and snap.facts["backups_read"] is False
    assert not any("pvc-bbb" in i.key for i in (await poll(lh, ignore_volumes=["apps/db"])).items)
    assert not any("pvc-aaa" in i.key for i in (await poll(lh, ignore_volumes=["pvc-aaa"])).items)


async def test_backups_read_every_five_minutes_and_per_target(lh):
    t = [NOW]
    plugin = LonghornPlugin(now=lambda: t[0])
    await poll(lh, plugin)
    n = sum(1 for _, path in lh.requests if "/backups?" in path)
    lh.data["backups"].append(backup("backup-3", "pvc-bbb", "Error", NOW, "s3 timeout"))
    t[0] = NOW + 60
    assert "backup-failed/pvc-bbb" not in by_key(await poll(lh, plugin))  # cached
    assert sum(1 for _, path in lh.requests if "/backups?" in path) == n
    t[0] = NOW + 301
    assert "backup-failed/pvc-bbb" in by_key(await poll(lh, plugin))
    # Longhorn 1.8+: one backup volume per backup target, named apart from the volume
    lh.data["backups"] = []
    lh.data["backupvolumes"] = [
        {"metadata": {"name": "pvc-aaa-x1"}, "spec": {"volumeName": "pvc-aaa"}, "status": {"lastBackupAt": ""}},
        {"metadata": {"name": "pvc-aaa-x2"}, "spec": {"volumeName": "pvc-aaa"},
         "status": {"lastBackupAt": "2027-01-15T07:00:00Z"}}]
    k = by_key(await poll(lh))
    assert k["backup/pvc-aaa"].labels["backup_last_ok"] == "1799996400"


async def test_paging(lh):
    lh.page = 1
    assert (await poll(lh)).facts["volume_count"] == 3
    assert lh.violations == []


async def test_optional_kinds_missing(lh):
    lh.status = {"engines": 403, "backups": 403}
    snap = await poll(lh)
    assert snap.facts["volume_count"] == 3 and snap.facts["backups_read"] is False


async def test_errors(lh):
    with pytest.raises(AuthError):
        await poll(lh, secrets={"token": "wrong"})
    lh.status = {"volumes": 403}
    with pytest.raises(AuthError):
        await poll(lh)
    lh.status = {"volumes": 404}
    with pytest.raises(ValueError, match="Longhorn"):
        await poll(lh)
    lh.status = {"volumes": 500}
    with pytest.raises(ConnectionError):
        await poll(lh)
    lh.status = {}
    lh.raw = "<html>"
    with pytest.raises(ValueError):
        await poll(lh)
    lh.raw = '{"items": 5}'
    with pytest.raises(ValueError):
        await poll(lh)
    f = FakeLonghorn(NOW)
    url = await f.start()
    await f.stop()
    plugin = LonghornPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": url}, {"token": TOKEN})
    try:
        with pytest.raises(Exception):
            await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_secret_does_not_leak(lh, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(lh)
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text
    lh.status = {"volumes": 403}
    with pytest.raises(AuthError) as e:
        await poll(lh)
    assert TOKEN not in str(e.value)


async def test_test_and_readonly(lh):
    plugin = LonghornPlugin(now=lambda: NOW)
    h = Harness(plugin, {"api_server": lh.url}, {"token": TOKEN})
    try:
        assert await plugin.test(h.ctx) == "connected; 3 volumes, 2 nodes"
    finally:
        await h.sessions.close()
    assert {m for m, _ in lh.requests} == {"GET"} and lh.violations == []


async def test_golden_frames(lh):
    lh.data["volumes"][0]["status"]["robustness"] = "faulted"
    lh.data["volumes"][1]["status"]["robustness"] = "degraded"
    lh.data["nodes"][0] = node("node1", 90)
    lh.data["engines"] = [{"spec": {"volumeName": "pvc-bbb"},
                           "status": {"rebuildStatus": {"a": {"progress": 42, "state": "in_progress"}}}}]
    lh.data["backups"].append(backup("backup-3", "pvc-bbb", "Error", NOW - H, "timeout"))
    snap = await poll(lh)
    view = view_of(snap, NOW)
    check_golden("longhorn_summary", SummaryWidget(), view)
    check_golden("longhorn_volumes", VolumesWidget(), view)
    check_golden("longhorn_nodes", NodesWidget(), view)
    check_golden("longhorn_problems", ProblemsWidget(), view)
    empty = view_of(type(snap)(items=(), facts={"volumes": [], "nodes": [], "volume_count": 0}), NOW)
    check_golden("longhorn_empty", VolumesWidget(), empty)
