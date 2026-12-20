"""pbs plugin against the fake Proxmox Backup Server API (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.pbs import GB, TOKEN_ID, TOKEN_SECRET, FakePbs
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.pbs import PbsPlugin
from ttywall.render.term import LINUX

NOW = 1_800_000_000.0
SEC = {"token_secret": TOKEN_SECRET}
H = 3600


async def poll(fake, secrets=None, **config):
    plugin = PbsPlugin(now=lambda: NOW)
    h = Harness(plugin, {"url": fake.url, "token_id": TOKEN_ID, **config}, SEC if secrets is None else secrets)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def pbs():
    f = FakePbs(NOW)
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(PbsPlugin.config_schema)
    ok = {"id": "a", "type": "pbs", "url": "https://pbs.example.com:8007", "token_id": "wall@pbs!ttywall"}
    validate_options(PbsPlugin, ok)
    for bad in ({"id": "a", "type": "pbs", "url": "https://x"}, {**ok, "token_id": "no-bang"}, {**ok, "bogus": 1},
                {**ok, "severity": {"backup_late": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PbsPlugin, bad)
    assert PbsPlugin.check_config({"warn_usage": 90, "crit_usage": 80}) is not None
    assert PbsPlugin.check_config({}) is None
    assert set(PbsPlugin.secrets) == {"token_secret"}


async def test_healthy(pbs):
    snap = await poll(pbs)
    assert all(i.severity is Severity.OK for i in snap.items)
    k = by_key(snap)
    assert set(k) == {"datastore/main", "datastore/offsite", "backup/main/vm/100", "backup/main/ct/200",
                      "backup/main/host/node1", "backup/offsite/vm/100"}
    assert k["datastore/main"].detail.startswith("50% used")
    it = k["backup/main/vm/100"]  # the core backups widget convention
    assert it.labels["backup"] == "main/vm/100" and it.labels["backup_last_ok"] == f"{NOW - 3 * H:.0f}"
    assert snap.facts["failed_task_count"] == 0 and snap.facts["backups_never"] == 0
    assert snap.facts["oldest_backup"] == NOW - 20 * H


async def test_datastore_levels_and_filter(pbs):
    pbs.usage[0]["used"] = 860 * GB
    pbs.usage[1]["used"] = 1960 * GB
    pbs.usage[1]["estimated-full-date"] = 1_805_000_000
    k = by_key(await poll(pbs))
    assert k["datastore/main"].severity is Severity.WARN and k["datastore/offsite"].severity is Severity.CRIT
    assert "full about 2027-" in k["datastore/offsite"].detail
    assert set(by_key(await poll(pbs, datastores=["main"]))) >= {"datastore/main"}
    assert "datastore/offsite" not in by_key(await poll(pbs, datastores=["main"]))
    k = by_key(await poll(pbs, warn_usage=95, crit_usage=99))
    assert k["datastore/main"].severity is Severity.OK and k["datastore/offsite"].severity is Severity.WARN


async def test_backup_groups_are_jobs_the_core_judges(pbs):
    """The plugin publishes every group as an ok job item; the store raises the late problem (problems.backups)."""
    from ttywall.core.state import Store

    pbs.groups["main"][2]["last-backup"] = NOW - 27 * H
    snap = await poll(pbs)
    it = by_key(snap)["backup/main/host/node1"]
    assert it.severity is Severity.OK and "backup_judged" not in it.labels
    store = Store(clock=lambda: NOW)
    store.register_source("pbs1", 600, widgets={})
    store.publish("pbs1", snap)
    late = {p.item_key: p for p in store.problems()}
    assert late["backup/main/host/node1"].severity is Severity.WARN and "late" in late["backup/main/host/node1"].detail
    pbs.groups["main"][2].pop("last-backup")
    snap = await poll(pbs)
    it = by_key(snap)["backup/main/host/node1"]
    assert it.labels["backup_last_ok"] == "" and it.detail == "no backup yet" and snap.facts["backups_never"] == 1
    store.publish("pbs1", snap)
    assert {p.item_key: p for p in store.problems()}["backup/main/host/node1"].severity is Severity.CRIT
    assert "backup/main/host/node1" not in by_key(await poll(pbs, ignore_groups=["*/host/*"]))
    pbs.groups["main"][2]["last-backup"] = NOW - 1 * H  # a new backup clears it
    store.publish("pbs1", await poll(pbs))
    assert "backup/main/host/node1" not in {p.item_key for p in store.problems()}


async def test_namespaces_and_servers_without_them(pbs):
    pbs.ns_groups = {("main", "lab"): [{"backup-type": "vm", "backup-id": "300", "last-backup": NOW - 30 * H}],
                     ("main", "lab/deep"): [{"backup-type": "ct", "backup-id": "301", "last-backup": NOW - H}]}
    k = by_key(await poll(pbs))
    assert k["backup/main/lab/vm/300"].labels["backup_last_ok"] == f"{NOW - 30 * H:.0f}"
    assert k["backup/main/lab/vm/300"].labels["backup"] == "main/lab/vm/300"
    assert "backup/main/lab/deep/ct/301" in k
    assert "backup/main/vm/100" in k  # the root namespace stays
    assert "backup/main/lab/vm/300" not in by_key(await poll(pbs, ignore_groups=["main/lab/*"]))
    pbs.ns_groups = None  # an older server: the namespace list answers 404, only the root is read
    k = by_key(await poll(pbs))
    assert "backup/main/vm/100" in k and not any("/lab/" in x for x in k)
    assert pbs.violations == []


async def test_unavailable_datastore_is_a_problem_not_a_failure(pbs):
    pbs.usage[1] = {"store": "offsite", "error": "datastore is in maintenance mode: offline"}
    pbs.hidden.add("offsite")  # its groups would fail: they are not read
    snap = await poll(pbs)
    k = by_key(snap)
    assert k["datastore/offsite"].severity is Severity.CRIT and "maintenance" in k["datastore/offsite"].detail
    assert "backup/main/vm/100" in k and snap.facts["datastores_unavailable"] == 1
    assert by_key(await poll(pbs, severity={"datastore_unavailable": "warn"}))["datastore/offsite"].severity \
        is Severity.WARN
    for wn in ("summary", "datastores"):
        render(PbsPlugin.widgets[wn]({}), view_of(snap, now=NOW), 40, 8, LINUX)


async def test_task_failures_clear_when_the_job_runs_well(pbs):
    pbs.tasks.append({"upid": "u5", "worker_type": "verificationjob", "worker_id": "main:daily",
                      "starttime": NOW - 1 * H, "endtime": NOW - H + 5, "status": "verification failed - 2 errors"})
    pbs.tasks.append({"upid": "u6", "worker_type": "garbage_collection", "worker_id": "main",
                      "starttime": NOW - 2 * H, "endtime": NOW - 2 * H + 5, "status": "ERROR: gc failed"})
    pbs.tasks.append({"upid": "u7", "worker_type": "prunejob", "worker_id": "main:vm/100",
                      "starttime": NOW - 2 * H, "endtime": NOW - 2 * H + 5, "status": "WARNINGS: 1"})
    pbs.tasks.append({"upid": "u8", "worker_type": "syncjob", "worker_id": "offsite", "starttime": NOW - H})  # running
    snap = await poll(pbs)
    k = by_key(snap)
    assert k["task/verificationjob/main:daily"].severity is Severity.CRIT
    assert k["task/garbage_collection/main"].severity is Severity.WARN
    assert "gc failed" in k["task/garbage_collection/main"].detail
    assert not any(x.startswith("task/prunejob") or x.startswith("task/syncjob") or x.startswith("task/reader")
                   for x in k)
    assert snap.facts["failed_task_count"] == 2
    pbs.tasks.append({"upid": "u9", "worker_type": "verificationjob", "worker_id": "main:daily",
                      "starttime": NOW - 30 * 60, "endtime": NOW - 25 * 60, "status": "OK"})
    assert "task/verificationjob/main:daily" not in by_key(await poll(pbs))
    k = by_key(await poll(pbs, task_window_hours=1, severity={"task_failed": "crit"}))
    assert "task/garbage_collection/main" not in k  # older than the window
    k = by_key(await poll(pbs, severity={"task_failed": "crit"}))
    assert k["task/garbage_collection/main"].severity is Severity.CRIT


async def test_wrong_token_malformed_unreachable_and_read_only(pbs, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(pbs, secrets={"token_secret": "wrong-marker-secret-9999"})
    assert "wrong-marker-secret-9999" not in str(e.value) + caplog.text
    for raw in ("<html>x</html>", "[]", '{"data": 3}', '{"data": [{"store": "main", "total": "x", "used": 1}]}'):
        pbs.raw = raw
        with pytest.raises(ValueError):
            await poll(pbs)
    pbs.raw, pbs.status_override = None, 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(pbs)
    pbs.status_override = None
    pbs.hidden.add("main")
    with pytest.raises(ConnectionError, match="404"):
        await poll(pbs)
    with pytest.raises(Exception):  # the secret is required
        await poll(pbs, secrets={})
    with pytest.raises(ValueError, match="token_id"):
        await poll(pbs, token_id="bad")
    assert pbs.violations == [] and {m for m, _ in pbs.requests} == {"GET"}
    dead = FakePbs()
    url = await dead.start()
    await dead.stop()
    plugin = PbsPlugin()
    h = Harness(plugin, {"url": url, "token_id": TOKEN_ID}, SEC)
    try:
        with pytest.raises(Exception):
            await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_test_button(pbs):
    plugin = PbsPlugin()
    h = Harness(plugin, {"url": pbs.url, "token_id": TOKEN_ID}, SEC)
    try:
        assert await plugin.test(h.ctx) == "connected; 2 datastores"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(pbs):
    pbs.usage[0]["used"] = 880 * GB
    pbs.groups["main"][2]["last-backup"] = NOW - 30 * H
    pbs.groups["offsite"][0]["last-backup"] = NOW - 70 * H
    pbs.tasks.append({"upid": "u6", "worker_type": "garbage_collection", "worker_id": "main",
                      "starttime": NOW - 2 * H, "endtime": NOW - 2 * H + 5, "status": "ERROR: gc failed"})
    view = view_of(await poll(pbs), now=NOW)
    for wn in ("summary", "datastores", "problems"):
        check_golden(f"pbs_{wn}", PbsPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(pbs):
    snap = await poll(pbs)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in PbsPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
