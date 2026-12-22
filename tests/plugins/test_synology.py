"""synology plugin against the fake DSM Web API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.synology import FakeDsm, disk, volume
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.synology import SynologyPlugin

PW = "synthetic-dsm-pw-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def dsm():
    f = FakeDsm()
    await f.start()
    yield f
    await f.stop()


def make(dsm: FakeDsm, password: str | None = PW, **config):
    return Harness(SynologyPlugin(), {"url": dsm.url, "username": dsm.user, **config},
                   {"password": password} if password else {})


async def poll(dsm: FakeDsm, password: str | None = PW, **config):
    h = make(dsm, password, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def plugin_log(caplog) -> str:
    """What the plugin side logged: the fake server's access log (aiohttp.access) is the NAS side and sees the
    login query by nature (DSM's login is a GET)."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(SynologyPlugin.config_schema)
    validate_options(SynologyPlugin, {"id": "n", "type": "synology", "url": "https://nas1.example.net:5001",
                                      "username": "ttywall", "password_env": "N", "verify": False})
    for bad in ({"id": "n", "type": "synology", "url": "https://x"},
                {"id": "n", "type": "synology", "url": "https://x", "username": "u", "password": "clear"},
                {"id": "n", "type": "synology", "url": "https://x", "username": "u", "severity": {"update": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SynologyPlugin, bad)
    assert SynologyPlugin.api == 1 and set(SynologyPlugin.secrets) == {"password"}


async def test_healthy_facts_and_everything_ok(dsm):
    snap = await poll(dsm)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert set(by_key(snap)) == {"temp", "volume/volume_1", "pool/reuse_1", "disk/sata1", "disk/sata2", "cpu",
                                 "backup/1"}
    f = snap.facts
    assert (f["model"], f["volumes_ok"], f["disks_ok"], f["disks_bad"], f["temperature"], f["cpu"], f["mem"]) == (
        "DS923+", 1, 2, 0, 45.0, 8.0, 38.0)
    assert f["uptime"] == 1008 * 3600 + 3 * 60 + 5 and f["update_available"] is False and f["volume_used"] == 25.0
    assert dsm.sessions_open == 0  # logged out again


async def test_volume_problems_appear_and_clear(dsm):
    dsm.storage["volumes"] = [volume(1, "degraded"), volume(2, "crashed"), volume(3, total=100, used=90),
                              volume(4, total=100, used=97)]
    k = by_key(await poll(dsm))
    assert k["volume/volume_1"].severity is Severity.WARN
    assert k["volume/volume_2"].severity is Severity.CRIT
    assert k["volume/volume_3"].severity is Severity.WARN and "90% used" in k["volume/volume_3"].detail
    assert k["volume/volume_4"].severity is Severity.CRIT and "nearly full" in k["volume/volume_4"].detail
    k = by_key(await poll(dsm, severity={"volume_degraded": "crit"}, volume_warn=95, volume_crit=99))
    assert k["volume/volume_1"].severity is Severity.CRIT and k["volume/volume_3"].severity is Severity.OK
    dsm.storage["volumes"] = [volume(1)]
    dsm.storage["storagePools"][0]["status"] = "degraded"
    assert by_key(await poll(dsm))["pool/reuse_1"].severity is Severity.WARN
    dsm.storage["storagePools"][0]["status"] = "normal"
    assert all(i.severity is Severity.OK for i in (await poll(dsm)).items)


async def test_disk_smart_and_temperature(dsm):
    dsm.storage["disks"] = [disk(1, smart="warning"), disk(2, status="critical"), disk(3, temp=58),
                            disk(4, temp=70), disk(5, exceed_bad_sector_thr=True), disk(6, smart="failing")]
    snap = await poll(dsm)
    k = by_key(snap)
    assert k["disk/sata1"].severity is Severity.WARN and "SMART warning" in k["disk/sata1"].detail
    assert k["disk/sata2"].severity is Severity.CRIT
    assert k["disk/sata3"].severity is Severity.WARN and k["disk/sata4"].severity is Severity.CRIT
    assert k["disk/sata5"].severity is Severity.WARN and "bad sectors" in k["disk/sata5"].detail
    assert k["disk/sata6"].severity is Severity.CRIT
    assert snap.facts["disks_bad"] == 6 and snap.facts["disk_temp"] == 70.0
    k = by_key(await poll(dsm, disk_temp_warn=80, disk_temp_crit=90, severity={"disk_failing": "warn"}))
    assert k["disk/sata4"].severity is Severity.OK and k["disk/sata2"].severity is Severity.WARN
    dsm.storage["disks"] = [disk(1)]
    assert all(i.severity is Severity.OK for i in (await poll(dsm)).items)


async def test_system_temperature_cpu_and_update(dsm):
    dsm.system.update(sys_temp=90)
    dsm.usage = {"cpu": {"user_load": 80, "system_load": 15, "other_load": 2}, "memory": {"real_usage": 50}}
    dsm.upgrade = {"update": {"available": True, "version": "DSM 7.2.2-72806"}}
    k = by_key(await poll(dsm))
    assert k["temp"].severity is Severity.CRIT and k["cpu"].severity is Severity.WARN
    assert k["update"].severity is Severity.INFO and "7.2.2" in k["update"].detail
    assert by_key(await poll(dsm, severity={"update": "warn"}))["update"].severity is Severity.WARN
    dsm.system.update(sys_temp=40, temperature_warn=True)  # DSM's own flag
    assert by_key(await poll(dsm))["temp"].severity is Severity.WARN


async def test_optional_requests_and_missing_apis(dsm):
    dsm.fail_apis = {"SYNO.Core.Upgrade.Server": 102, "SYNO.Core.System.Utilization": 105, "SYNO.Backup.Task": 102}
    snap = await poll(dsm)
    assert snap.facts["update_available"] is None and snap.facts["cpu"] is None and "cpu" not in by_key(snap)
    assert snap.facts["backups_ok"] is None and not any(k.startswith("backup/") for k in by_key(snap))
    dsm.fail_apis = {}
    dsm.requests.clear()
    await poll(dsm, updates=False, usage=False, backups=False)
    assert not any("Upgrade" in p or "Utilization" in p or "Backup" in p for _, p in dsm.requests)


async def test_update_check_runs_at_most_every_six_hours(dsm, monkeypatch):
    import ttywall.plugins.synology as mod

    now = [1000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: now[0])
    h = make(dsm)
    try:
        dsm.upgrade = {"update": {"available": True, "version": "DSM 7.2.2"}}
        assert "update" in by_key(await h.plugin.poll(h.ctx))
        dsm.requests.clear()
        dsm.upgrade = {"update": {"available": False}}
        now[0] += 3600
        assert "update" in by_key(await h.plugin.poll(h.ctx))  # the kept answer
        assert not any("Upgrade" in p for _, p in dsm.requests)
        now[0] += mod.UPDATE_EVERY
        assert "update" not in by_key(await h.plugin.poll(h.ctx))
        assert any("Upgrade" in p for _, p in dsm.requests)
    finally:
        await h.sessions.close()


async def test_hyper_backup_results(dsm):
    dsm.backups = {"task_list": [
        {"task_id": 1, "name": "Offsite copy", "last_bkp_result": "done"},
        {"task_id": 2, "name": "Photos to USB", "last_bkp_result": "failed", "last_bkp_time": "2027/01/14 03:00"},
        {"task_id": 3, "name": "Cloud", "last_bkp_result": "partial"},
        {"task_id": 4, "name": "Docs", "last_bkp_result": "cancel"},
        {"task_id": 5, "name": "New", "last_bkp_result": "none"},
        {"task_id": 6, "name": "Running", "last_bkp_result": "backingup"}]}
    snap = await poll(dsm)
    k = by_key(snap)
    assert k["backup/1"].severity is Severity.OK and k["backup/5"].severity is Severity.OK
    assert k["backup/6"].severity is Severity.OK and k["backup/4"].severity is Severity.INFO
    assert k["backup/2"].severity is Severity.WARN and "failed at 2027/01/14 03:00" in k["backup/2"].detail
    assert k["backup/3"].severity is Severity.WARN
    assert (snap.facts["backups_ok"], snap.facts["backups_failed"]) == (4, 2)
    assert by_key(await poll(dsm, severity={"backup_failed": "crit"}))["backup/2"].severity is Severity.CRIT
    dsm.backups = {"task_list": [{"name": "no id"}]}
    with pytest.raises(ValueError):
        await poll(dsm)


async def test_wrong_password_and_two_step_are_auth_errors_without_the_secret(dsm, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(dsm, password="wrong-marker-pw-9999")
    assert "wrong-marker-pw-9999" not in str(e.value) + plugin_log(caplog) and "400" in str(e.value)
    dsm.login_error = 403
    with pytest.raises(AuthError, match="2-step"):
        await poll(dsm)
    dsm.login_error = 407  # blocked address: not a credentials problem
    with pytest.raises(ConnectionError):
        await poll(dsm)


async def test_no_permission_for_storage_is_auth_error_and_logs_out(dsm):
    dsm.fail_apis = {"SYNO.Storage.CGI.Storage": 105}
    with pytest.raises(AuthError, match="administrators"):
        await poll(dsm)
    assert dsm.sessions_open == 0


async def test_scheduler_shows_auth_failed(dsm, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "n1", "type": "synology", "url": dsm.url, "username": dsm.user, "password_env": "DSM_TEST_PW"}
    async with scheduled(Clock(), cfg, {"DSM_TEST_PW": "wrong-marker-pw-9999"}) as store:
        await wait_state(store, "n1", SourceState.AUTH_FAILED)
        assert "wrong-marker-pw-9999" not in (store.view("n1").status.last_error or "") + plugin_log(caplog)


async def test_unreachable_is_failed(dsm):
    url = dsm.url
    await dsm.stop()
    cfg = {"id": "n1", "type": "synology", "url": url, "username": "u", "password_env": "DSM_TEST_PW"}
    async with scheduled(Clock(), cfg, {"DSM_TEST_PW": PW}) as store:
        await wait_state(store, "n1", SourceState.FAILED)
        assert store.view("n1").status.last_error and not store.view("n1").items


async def test_malformed_answer_raises_nothing_invented(dsm):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", "null"):
        dsm.raw = raw
        with pytest.raises(ValueError):
            await poll(dsm)
    dsm.raw = None
    for patch in ({"storage": []}, {"storage": {"disks": "x"}}, {"storage": {"volumes": [{"status": "normal"}]}},
                  {"system": None}, {"storage": {"disks": [{"id": "a", "temp": "hot"}]}},
                  {"system": {"up_time": "a:b:c"}}):
        good = {"storage": dsm.storage, "system": dsm.system}
        for k, v in patch.items():
            setattr(dsm, k, v)
        with pytest.raises(ValueError):
            await poll(dsm)
        for k, v in good.items():
            setattr(dsm, k, v)
    dsm.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(dsm)


async def test_only_reads_and_secret_never_leaks(dsm, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-dsm-4242"
    dsm.password = marker
    dsm.storage["disks"] = [disk(1, status="critical")]
    snap = await poll(dsm, password=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + plugin_log(caplog)
    assert marker not in blob
    assert dsm.violations == [] and {m for m, _ in dsm.requests} == {"GET"}
    apis = [p.split("api=")[1].split("&")[0] for _, p in dsm.requests]
    assert apis == ["SYNO.API.Auth", "SYNO.Storage.CGI.Storage", "SYNO.Core.System", "SYNO.Core.System.Utilization",
                    "SYNO.Core.Upgrade.Server", "SYNO.Backup.Task", "SYNO.API.Auth"]
    assert [p.split("method=")[1].split("&")[0] for _, p in dsm.requests if "SYNO.API.Auth" in p] == ["login", "logout"]


async def test_tls_with_ca_file_and_verify_off(dsm, tmp_path):
    from tests.plugins.fakes.base import self_signed

    ctx, cert = self_signed(tmp_path)
    await dsm.stop()
    url = await dsm.start(ssl_context=ctx)
    for extra in ({"ca_file": str(cert)}, {"verify": False}):
        h = Harness(SynologyPlugin(), {"url": url, "username": dsm.user, **extra}, {"password": PW})
        try:
            assert (await h.plugin.poll(h.ctx)).facts["model"] == "DS923+"
        finally:
            await h.sessions.close()


async def test_test_method(dsm):
    h = make(dsm)
    try:
        assert await h.plugin.test(h.ctx) == "connected; DS923+, DSM 7.2.1-69057"
    finally:
        await h.sessions.close()
    assert dsm.sessions_open == 0


async def test_widget_golden_frames(dsm):
    dsm.storage = {"disks": [disk(1, model="WD40EFPX"), disk(2, smart="warning", temp=58, model="ST4000VN006"),
                             disk(3, status="critical", model="WD40EFPX")],
                   "volumes": [volume(1, total=8_000_000_000_000, used=7_000_000_000_000), volume(2, "degraded")],
                   "storagePools": [{"id": "reuse_1", "status": "degraded", "desc": "Storage Pool 1"}]}
    dsm.upgrade = {"update": {"available": True, "version": "DSM 7.2.2"}}
    snap = await poll(dsm)
    view = view_of(snap, now=NOW)
    for name in ("health", "volumes", "disks", "problems"):
        check_golden(f"synology_{name}", SynologyPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(dsm):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(dsm)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in SynologyPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_redirect_loop_does_not_leak_the_login(dsm):
    dsm.redirect = True  # the target carries a synthetic password and session id
    with pytest.raises(ConnectionError, match="TooManyRedirects") as e:
        await poll(dsm)
    assert "synthetic-marker" not in str(e.value) and PW not in str(e.value)
