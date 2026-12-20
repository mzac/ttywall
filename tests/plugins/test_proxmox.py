"""proxmox plugin against the fake Proxmox VE API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.proxmox import FakeProxmox, NOW, guest, storage, task
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.proxmox import ProxmoxPlugin

SECRET = "synthetic-pve-secret-0001"


@pytest.fixture
async def pve():
    f = FakeProxmox()
    await f.start()
    yield f
    await f.stop()


async def poll(pve: FakeProxmox, secret: str | None = SECRET, **config):
    h = Harness(ProxmoxPlugin(), {"url": pve.url, "token_id": pve.token, **config}, {"token_secret": secret} if secret else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(ProxmoxPlugin.config_schema)
    validate_options(ProxmoxPlugin, {"id": "p", "type": "proxmox", "url": "https://pve1.example.net:8006",
                                     "token_id": "ttywall@pve!wall", "token_secret_env": "PVE", "fingerprint": "ab" * 32})
    for bad in ({"id": "p", "type": "proxmox", "url": "https://x"},
                {"id": "p", "type": "proxmox", "url": "https://x", "token_id": "nope"},
                {"id": "p", "type": "proxmox", "url": "https://x", "token_id": "a@b!c", "token_secret": "clear"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ProxmoxPlugin, bad)
    assert set(ProxmoxPlugin.secrets) == {"token_secret"}


async def test_healthy_facts_and_no_problem(pve):
    snap = await poll(pve)
    assert all(i.severity is Severity.OK for i in snap.items)
    f = snap.facts
    assert (f["quorate"], f["nodes_online"], f["nodes_total"], f["guests_running"], f["guests_total"],
            f["vms_running"], f["cts_running"]) == (True, 2, 2, 3, 3, 2, 1)  # the template is not a guest
    k = by_key(snap)
    assert k["storage/san"].detail == "50% used" and "storage/node1/san" not in k  # shared storage once
    assert {s["name"] for s in f["storage"]} == {"node1/local", "node2/local", "san"}
    assert k["backup/node1"].labels["backup_last_ok"] == str(NOW - 80000 + 600) and k["backup/node1"].labels["backup"] == "node1 vzdump"


async def test_node_offline_memory_and_quorum(pve):
    pve.cluster_status[0]["quorate"] = 0
    pve.resources[1].update(status="offline", cpu=None, mem=None, uptime=0)
    pve.resources[0]["mem"] = 31 << 30
    k = by_key(await poll(pve))
    assert k["cluster"].severity is Severity.CRIT and "read-only" in k["cluster"].detail
    assert k["node/node2"].severity is Severity.CRIT and k["node/node1"].severity is Severity.WARN
    pve.cluster_status[0]["quorate"] = 1
    pve.resources[1].update(status="online", cpu=0.1, mem=1 << 30)
    pve.resources[0]["mem"] = 1 << 30
    assert all(i.severity is Severity.OK for i in (await poll(pve)).items)  # cleared


async def test_standalone_node_has_no_quorum_item(pve):
    pve.cluster_status = pve.cluster_status[1:2]
    snap = await poll(pve)
    assert "cluster" not in by_key(snap) and snap.facts["quorate"] is None


async def test_guest_expected_running(pve):
    pve.resources[3] = guest(101, "db", "stopped", node="node2")
    pve.resources.append(guest(102, "scratch", "stopped"))
    k = by_key(await poll(pve, expected_running=["db", "20*"]))
    assert k["guest/101"].severity is Severity.CRIT and "expected running" in k["guest/101"].detail
    assert "guest/102" not in k  # stopped and not expected: fine
    pve.ha.append({"id": "service:vm:102", "type": "service", "sid": "vm:102", "state": "stopped", "request_state": "started"})
    k = by_key(await poll(pve))
    assert k["guest/102"].severity is Severity.WARN  # HA wants it started
    assert "guest/101" not in k
    assert "guest/102" not in by_key(await poll(pve, ignore=["scratch"]))


async def test_storage_thresholds_and_unavailable(pve):
    pve.resources[6] = storage("local", "node1", 90 << 30)
    pve.resources[7] = storage("local", "node2", 97 << 30)
    pve.resources[8] = storage("san", "node1", 1 << 30, shared=1, status="unknown")
    k = by_key(await poll(pve))
    assert k["storage/node1/local"].severity is Severity.WARN and k["storage/node2/local"].severity is Severity.CRIT
    assert k["storage/san"].severity is Severity.CRIT
    k = by_key(await poll(pve, storage_warn=95, storage_crit=99, ignore=["san"]))
    assert k["storage/node1/local"].severity is Severity.OK and "storage/san" not in k


async def test_offline_node_storage_is_not_a_second_problem(pve):
    # an offline node reports its storages "unknown"; the node is the problem, and shared storage is read from another node
    pve.resources[1].update(status="offline", cpu=None, mem=None, uptime=0)
    pve.resources[7] = storage("local", "node2", 0, status="unknown")
    pve.resources[8] = storage("san", "node2", 0, shared=1, status="unknown")  # listed first, from the offline node
    pve.resources[9] = storage("san", "node1", 50 << 30, shared=1)
    k = by_key(await poll(pve))
    assert k["node/node2"].severity is Severity.CRIT
    assert "storage/node2/local" not in k and k["storage/san"].severity is Severity.OK


async def test_storage_widget_uses_the_source_thresholds(pve):
    from ttywall.plugins._common import C_YELLOW
    from ttywall.plugins.proxmox import _store_fg
    snap = await poll(pve, storage_warn=40, storage_crit=99)
    san = next(s for s in snap.facts["storage"] if s["name"] == "san")
    assert san["sev"] == Severity.WARN.value
    assert _store_fg(san) == C_YELLOW


async def test_ha_problems(pve):
    pve.ha.append({"id": "service:ct:200", "type": "service", "sid": "ct:200", "state": "error", "request_state": "started", "node": "node1"})
    pve.ha.append({"id": "lrm:node2", "type": "lrm", "node": "node2", "status": "node2 (old timestamp - dead?)"})
    k = by_key(await poll(pve))
    assert k["ha/ct:200"].severity is Severity.CRIT and k["ha/lrm/node2"].severity is Severity.WARN
    pve.no_ha = True  # a cluster without HA answers an error: no HA problems, not a failed source
    assert not any(key.startswith("ha/") for key in by_key(await poll(pve)))


async def test_replication_failures(pve):
    pve.replication["node1"] = [{"id": "100-0", "fail_count": 2, "error": "no route to node2"}, {"id": "101-0", "fail_count": 0}]
    k = by_key(await poll(pve))
    assert k["replication/100-0"].severity is Severity.WARN and "no route" in k["replication/100-0"].detail
    assert "replication/101-0" not in k
    pve.requests.clear()
    await poll(pve, replication=False)
    assert not any("replication" in p for _, p in pve.requests)


async def test_backup_failure_and_recovery(pve):
    pve.tasks.append(task("node1", "job errors", NOW - 3000))
    k = by_key(await poll(pve))
    assert k["backup/node1"].severity is Severity.WARN and "job errors" in k["backup/node1"].detail
    assert k["backup/node1"].labels["backup_last_ok"] == str(NOW - 80000 + 600)  # the older good run is still offered
    pve.tasks.append(task("node1", "OK", NOW - 1000))
    assert by_key(await poll(pve))["backup/node1"].severity is Severity.OK
    pve.tasks.append({"type": "vzdump", "node": "node2", "starttime": NOW - 10, "upid": "x"})  # still running
    assert by_key(await poll(pve))["backup/node2"].severity is Severity.OK
    assert not any(k.startswith("backup/") for k in by_key(await poll(pve, backups=False)))


async def test_wrong_token_is_auth_error_without_the_secret(pve, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(pve, secret="wrong-marker-secret-9999")
    assert "wrong-marker-secret-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(pve):
    cfg = {"id": "pv", "type": "proxmox", "url": pve.url, "token_id": pve.token, "token_secret_env": "PVE_TEST_SECRET"}
    async with scheduled(Clock(), cfg, {"PVE_TEST_SECRET": "wrong-marker-secret-9999"}) as store:
        await wait_state(store, "pv", SourceState.AUTH_FAILED)


async def test_unreachable_is_failed(pve):
    url = pve.url
    await pve.stop()
    cfg = {"id": "pv", "type": "proxmox", "url": url, "token_id": pve.token, "token_secret_env": "PVE_TEST_SECRET"}
    async with scheduled(Clock(), cfg, {"PVE_TEST_SECRET": SECRET}) as store:
        await wait_state(store, "pv", SourceState.FAILED)
        assert store.view("pv").status.last_error and not store.view("pv").items


async def test_malformed_answer_raises_nothing_invented(pve):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"data": "x"}', '{"data": [1]}', "null"):
        pve.raw = raw
        with pytest.raises(ValueError):
            await poll(pve)
    pve.raw = None
    pve.resources[0]["cpu"] = "lots"
    with pytest.raises(ValueError):
        await poll(pve)
    pve.resources[0]["cpu"] = 0.1
    pve.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(pve)


async def test_missing_secret_is_a_config_error(pve):
    from ttywall.config import ConfigError
    with pytest.raises(ConfigError):
        await poll(pve, secret=None)


async def test_only_allow_listed_gets_and_secret_never_leaks(pve, caplog):
    caplog.set_level(logging.DEBUG)
    pve.tasks.append(task("node1", "job errors", NOW - 3000))
    snap = await poll(pve)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert SECRET not in blob
    assert pve.violations == [] and {m for m, _ in pve.requests} == {"GET"}
    assert {p for _, p in pve.requests} >= {"/api2/json/cluster/status", "/api2/json/nodes/node1/replication"}


async def test_path_outside_the_allow_list_is_refused(pve):
    h = Harness(ProxmoxPlugin(), {"url": pve.url, "token_id": pve.token}, {"token_secret": SECRET})
    try:
        for bad in ("/nodes/node1/qemu/100/status/stop", "/access/ticket", "/nodes/../x/replication", "/cluster/status/x"):
            with pytest.raises(ValueError, match="allow-list"):
                await h.plugin._get(h.ctx, bad)
    finally:
        await h.sessions.close()
    assert pve.requests == []


async def test_pinned_fingerprint_over_tls(tmp_path):
    import hashlib
    import ssl
    from tests.plugins.fakes.base import self_signed
    ctx, cert = self_signed(tmp_path)
    f = FakeProxmox()
    await f.start(ssl_context=ctx)
    try:
        der = ssl.PEM_cert_to_DER_cert(cert.read_text())
        fp = hashlib.sha256(der).hexdigest()
        cfg = {"id": "pv", "type": "proxmox", "url": f.url, "token_id": f.token, "token_secret_env": "PVE_TEST_SECRET"}
        async with scheduled(Clock(), {**cfg, "fingerprint": fp}, {"PVE_TEST_SECRET": SECRET}) as store:
            await wait_state(store, "pv", SourceState.FRESH)
        async with scheduled(Clock(), {**cfg, "fingerprint": "00" * 32}, {"PVE_TEST_SECRET": SECRET}) as store:
            await wait_state(store, "pv", SourceState.FAILED)
    finally:
        await f.stop()


async def test_test_method(pve):
    h = Harness(ProxmoxPlugin(), {"url": pve.url, "token_id": pve.token}, {"token_secret": SECRET})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Proxmox VE 8.2.4"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(pve):
    pve.resources[3] = guest(101, "db", "stopped", node="node2")
    pve.resources[1].update(status="offline", cpu=None, mem=None, uptime=0)
    pve.resources[0].update(cpu=0.93, mem=30 << 30)
    pve.resources[6] = storage("local", "node1", 91 << 30)
    view = view_of(await poll(pve, expected_running=["db"]), now=NOW)
    for name in ("summary", "nodes", "guests", "storage", "problems"):
        check_golden(f"proxmox_{name}", ProxmoxPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(pve):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(pve)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in ProxmoxPlugin.widgets.values():
            for opts in ({}, {"all": True, "max": 2}):
                for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                    render(w(opts), view, *size, LINUX)


async def test_onboot_guest_not_running_cached_and_limited(pve):
    pve.resources += [guest(102, "scratch", "stopped"), guest(103, "boots", "stopped", node="node2")]
    pve.onboot = {103: 1, 102: 0}
    h = Harness(ProxmoxPlugin(), {"url": pve.url, "token_id": pve.token}, {"token_secret": SECRET})
    try:
        k = by_key(await h.plugin.poll(h.ctx))
        assert k["guest/103"].severity is Severity.WARN and "start at boot" in k["guest/103"].detail
        assert "guest/102" not in k
        assert sorted(pve.config_requests) == ["/nodes/node1/qemu/102/config", "/nodes/node2/qemu/103/config"]
        await h.plugin.poll(h.ctx)
        assert len(pve.config_requests) == 2  # cached; running guests are never asked
        assert not any("/100/" in p or "/200/" in p for p in pve.config_requests)
    finally:
        await h.sessions.close()
    assert "guest/103" not in by_key(await poll(pve, ignore=["boots"]))
    assert "guest/103" not in by_key(await poll(pve, onboot=False))


async def test_onboot_requests_per_poll_are_limited(pve):
    pve.resources += [guest(300 + i, f"g{i}", "stopped") for i in range(8)]
    pve.config_requests.clear()
    await poll(pve)
    assert len(pve.config_requests) == 5


async def test_failed_tasks_in_24h(pve):
    import time
    now = int(time.time())
    pve.tasks += [{"upid": "u1", "type": "qmstart", "node": "node1", "starttime": now - 100, "endtime": now - 90, "status": "command failed"},
                  {"upid": "u2", "type": "qmstart", "node": "node1", "starttime": now - 50, "endtime": now - 40, "status": "OK"},
                  {"upid": "u3", "type": "vzcreate", "node": "node2", "starttime": now - 200000, "endtime": now - 199000, "status": "error"},
                  {"upid": "u4", "type": "qmigrate", "node": "node2", "starttime": now - 10, "status": "running"}]
    k = by_key(await poll(pve))
    assert k["tasks/node1"].severity is Severity.WARN and "1 failed" in k["tasks/node1"].detail and "qmstart" in k["tasks/node1"].detail
    assert "tasks/node2" not in k  # too old, and a running task is not a failure
    assert "tasks/node1" not in by_key(await poll(pve, failed_tasks=False))
    assert "tasks/node1" not in by_key(await poll(pve, ignore=["node1"]))


async def test_pending_kernel_reboot(pve):
    pve.apt = {"node1": [{"Package": "proxmox-kernel-6.8.12-4-pve-signed", "OldVersion": "6.8.12-4", "RunningKernel": "6.8.12-4-pve"},
                         {"Package": "proxmox-kernel-6.8.12-5-pve-signed", "OldVersion": "6.8.12-5"}],
               "node2": [{"Package": "proxmox-kernel-6.8.12-4-pve-signed", "OldVersion": "6.8.12-4", "RunningKernel": "6.8.12-4-pve"}]}
    k = by_key(await poll(pve))
    assert not any(x.startswith("reboot/") for x in k)  # off by default
    k = by_key(await poll(pve, pending_reboot=True))
    assert k["reboot/node1"].severity is Severity.INFO and "6.8.12-5-pve" in k["reboot/node1"].detail
    assert "reboot/node2" not in k
    pve.apt = {}  # 403 on every node: no information, no error
    assert not any(x.startswith("reboot/") for x in by_key(await poll(pve, pending_reboot=True)))


async def test_onboot_expired_answers_over_budget_are_kept(pve):
    pve.resources += [guest(400 + i, f"b{i}", "stopped") for i in range(7)]
    pve.onboot = {400 + i: 1 for i in range(7)}
    h = Harness(ProxmoxPlugin(), {"url": pve.url, "token_id": pve.token}, {"token_secret": SECRET})
    try:
        await h.plugin.poll(h.ctx)
        k = by_key(await h.plugin.poll(h.ctx))  # second poll asks for the last two
        assert all(f"guest/{400 + i}" in k for i in range(7))
        cache = h.plugin.__dict__["_onboot_cache"]
        for v in list(cache):
            cache[v] = (cache[v][0] - 10_000, cache[v][1])  # all expired at once: only 5 are asked again
        before = len(pve.config_requests)
        k = by_key(await h.plugin.poll(h.ctx))
        assert len(pve.config_requests) - before == 5
        assert all(f"guest/{400 + i}" in k for i in range(7))  # the other two keep their old answer
    finally:
        await h.sessions.close()
