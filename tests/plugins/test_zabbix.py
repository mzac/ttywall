"""zabbix plugin against the fake Zabbix JSON-RPC API (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.zabbix import FakeZabbix
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.zabbix import ALLOWED_METHODS, ZabbixPlugin
from ttywall.render.term import LINUX

TOKEN = "synthetic-zbx-token-0001"
CLOCK = 1797500000
NOW = CLOCK + 3600.0


@pytest.fixture
async def zbx():
    f = FakeZabbix(TOKEN)
    await f.start()
    yield f
    await f.stop()


async def poll(zbx: FakeZabbix, secrets=None, **config):
    h = Harness(ZabbixPlugin(now=lambda: NOW), {"url": zbx.url, **config},
                {"token": TOKEN} if secrets is None else secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(ZabbixPlugin.config_schema)
    validate_options(ZabbixPlugin, {"id": "z", "type": "zabbix", "url": "https://zabbix.example.com",
                                    "token_file": "/run/secrets/zbx", "host_groups": ["Servers/*"],
                                    "min_severity": "average", "severity": {"high": "warn"}})
    for bad in ({"id": "z", "type": "zabbix"}, {"id": "z", "type": "zabbix", "url": "https://x", "token": "clear"},
                {"id": "z", "type": "zabbix", "url": "https://x", "min_severity": "loud"},
                {"id": "z", "type": "zabbix", "url": "https://x", "severity": {"high": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ZabbixPlugin, bad)
    assert ZabbixPlugin.api == 1 and set(ZabbixPlugin.secrets) == {"token", "password"}


def test_allow_list_has_no_write_method():
    assert not [m for m in ALLOWED_METHODS if m.endswith((".acknowledge", ".update", ".delete", ".create", ".logout"))]
    assert {m for m in ALLOWED_METHODS if m != "user.login"} <= {"apiinfo.version", "problem.get", "trigger.get",
                                                                  "host.get", "hostgroup.get",
                                                                  "maintenance.get"}


async def test_write_method_is_refused_before_any_request(zbx):
    h = Harness(ZabbixPlugin(), {"url": zbx.url}, {"token": TOKEN})
    try:
        for m in ("event.acknowledge", "host.update", "user.logout", "problem.acknowledge"):
            with pytest.raises(ValueError, match="not allowed"):
                await h.plugin._rpc(h.ctx, m, {})
    finally:
        await h.sessions.close()
    assert zbx.requests == []


async def test_healthy(zbx):
    snap = await poll(zbx)
    assert snap.items == () and snap.facts["problems"] == 0
    assert snap.facts["hosts"] == 4 and snap.facts["hosts_unavailable"] == 0
    assert zbx.violations == [] and set(zbx.methods) <= {"problem.get", "host.get", "trigger.get", "hostgroup.get"}


async def test_problem_appears_and_clears_with_mapped_severity(zbx):
    ids = {n: zbx.problem("5001", f"level {n}", n) for n in range(6)}
    k = by_key(await poll(zbx))
    want = ["info", "info", "warn", "warn", "crit", "crit"]
    for n, w in enumerate(want):
        i = k[f"problem/{ids[n]}"]
        assert i.severity is Severity.parse(w) and i.title == f"node1: level {n}" and not i.upstream_ack
    assert k[f"problem/{ids[5]}"].since == CLOCK
    zbx.resolve(ids[5])
    snap = await poll(zbx)
    assert f"problem/{ids[5]}" not in by_key(snap) and snap.facts["problems"] == 5
    k = by_key(await poll(zbx, severity={"high": "warn", "average": "crit"}))
    assert k[f"problem/{ids[4]}"].severity is Severity.WARN and k[f"problem/{ids[3]}"].severity is Severity.CRIT


async def test_acknowledged_is_upstream_ack(zbx):
    a = zbx.problem("5001", "Disk full", 4, acked=True)
    snap = await poll(zbx)
    assert by_key(snap)[f"problem/{a}"].upstream_ack is True and snap.facts["problems_acked"] == 1


async def test_suppressed_modes(zbx):
    s = zbx.problem("5002", "Link flapping", 3, suppressed=True)
    n = zbx.problem("5001", "Load", 3)
    k = by_key(await poll(zbx))  # default: shown as acknowledged
    assert k[f"problem/{s}"].upstream_ack is True and k[f"problem/{s}"].labels["suppressed"] == "yes"
    assert k[f"problem/{n}"].upstream_ack is False
    assert by_key(await poll(zbx, suppressed="show"))[f"problem/{s}"].upstream_ack is False
    k = by_key(await poll(zbx, suppressed="hide"))
    assert f"problem/{s}" not in k and f"problem/{n}" in k


async def test_filters_minimum_severity_groups_and_tags(zbx):
    low = zbx.problem("5001", "Info", 1)
    web = zbx.problem("5002", "Switch", 4, tags=[{"tag": "team", "value": "net"}])
    lab = zbx.problem("5003", "Lab box", 4, tags=[{"tag": "team", "value": "lab"}])
    k = by_key(await poll(zbx, min_severity="average"))
    assert f"problem/{low}" not in k and f"problem/{web}" in k
    k = by_key(await poll(zbx, host_groups=["Network", "Servers/*"]))
    assert f"problem/{lab}" not in k and f"problem/{web}" in k and f"problem/{low}" in k
    snap = await poll(zbx, host_groups=["network"])
    assert set(by_key(snap)) == {f"problem/{web}"} and snap.facts["hosts"] == 2  # hosts follow the groups
    assert set(by_key(await poll(zbx, tags=["team=lab"]))) == {f"problem/{lab}"}
    assert set(by_key(await poll(zbx, tags=["team~ne"]))) == {f"problem/{web}"}
    assert set(by_key(await poll(zbx, tags=["team"]))) == {f"problem/{web}", f"problem/{lab}"}
    with pytest.raises(ValueError, match="host group"):
        await poll(zbx, host_groups=["Nonexistent*"])


async def test_unavailable_host_appears_and_clears(zbx):
    zbx.host("10002")["interfaces"][0]["available"] = "2"
    snap = await poll(zbx)
    k = by_key(snap)
    assert k["host/10002"].severity is Severity.WARN and snap.facts["hosts_unavailable"] == 1
    zbx.host("10002")["maintenance_status"] = "1"
    snap = await poll(zbx)
    assert by_key(snap)["host/10002"].upstream_ack is True and snap.facts["hosts_maintenance"] == 1
    zbx.host("10002")["interfaces"][0]["available"] = "1"
    assert "host/10002" not in by_key(await poll(zbx))
    snap = await poll(zbx, hosts=False)
    assert "hosts" not in snap.facts
    assert zbx.params["host.get"]["selectInterfaces"] == ["type", "available"]


async def test_unavailable_detail_names_the_interface_and_active_checks(zbx):
    zbx.host("10002")["interfaces"][0]["available"] = "2"
    zbx.host("10001")["active_available"] = "2"
    k = by_key(await poll(zbx))
    assert k["host/10002"].detail == "SNMP unavailable" and k["host/10001"].detail == "active agent unavailable"


async def test_limit_reached_is_a_fact(zbx):
    for n in range(3):
        zbx.problem("5001", f"p{n}", 4)
    assert (await poll(zbx, limit=3)).facts["problems_truncated"] is True
    assert (await poll(zbx, limit=4)).facts["problems_truncated"] is False


async def test_untrusted_text_stays_text(zbx):
    p = zbx.problem("5001", "\x1b[31mred\x07 " + "x" * 300, 4)
    i = by_key(await poll(zbx))[f"problem/{p}"]
    assert len(i.detail) <= 80  # control characters never reach the grid (the renderer drops them)


async def test_wrong_token_is_an_auth_error_without_the_secret(zbx, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(zbx, secrets={"token": "wrong-marker-token-9999"})
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text


async def test_http_401_is_an_auth_error(zbx):
    zbx.status_override = 401
    with pytest.raises(AuthError, match="401"):
        await poll(zbx)


async def test_user_login_fallback_and_relogin(zbx):
    secrets = {"password": zbx.password}
    h = Harness(ZabbixPlugin(now=lambda: NOW), {"url": zbx.url, "username": "viewer"}, secrets)
    try:
        await h.plugin.poll(h.ctx)
        await h.plugin.poll(h.ctx)
        assert zbx.methods.count("user.login") == 1  # the session is reused
        zbx.session = "synthetic-zbx-session-0002"  # the server ended the old session
        await h.plugin.poll(h.ctx)  # logs in again and repeats the request within the same poll
        assert zbx.methods.count("user.login") == 2
        zbx.password = "changed-meanwhile"
        zbx.session = "synthetic-zbx-session-0003"
        with pytest.raises(AuthError):  # one new login, refused: auth failed, no loop
            await h.plugin.poll(h.ctx)
        assert zbx.methods.count("user.login") == 3
    finally:
        await h.sessions.close()
    bad = Harness(ZabbixPlugin(now=lambda: NOW), {"url": zbx.url, "username": "viewer"}, {"password": "wrong-pw-marker"})
    try:
        with pytest.raises(AuthError):
            await bad.plugin.poll(bad.ctx)
    finally:
        await bad.sessions.close()


async def test_scheduler_shows_auth_failed(zbx, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "zbx", "type": "zabbix", "url": zbx.url, "token_env": "ZBX_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"ZBX_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "zbx", SourceState.AUTH_FAILED)
        st = store.view("zbx").status
    assert "wrong-marker-token-9999" not in (st.last_error or "") + caplog.text


async def test_unreachable_is_failed(zbx):
    url = zbx.url
    await zbx.stop()
    cfg = {"id": "zbx", "type": "zabbix", "url": url, "token_env": "ZBX_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"ZBX_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "zbx", SourceState.FAILED)
        assert not store.view("zbx").items


async def test_malformed_answer_raises_nothing_invented(zbx):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"jsonrpc": "2.0", "id": 1, "result": "x"}',
                '{"error": {"code": -32500, "message": "Application error.", "data": "boom"}}'):
        zbx.raw = raw
        with pytest.raises(ValueError):
            await poll(zbx)
    for raw in ('{"jsonrpc": "2.0", "id": 1, "result": [{"name": "no ids"}]}',
                '{"jsonrpc": "2.0", "id": 1, "result": [{"objectid": "5001"}]}'):  # problems without keys
        zbx.raw = raw
        with pytest.raises(ValueError):
            await poll(zbx)


async def test_http_error_is_a_connection_failure(zbx):
    zbx.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(zbx)


async def test_only_reads_and_secret_never_leaks(zbx, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-zbx-4242"
    zbx.token = marker
    zbx.problem("5001", "Disk full", 4)
    snap = await poll(zbx, secrets={"token": marker})
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob and zbx.violations == []
    assert set(zbx.methods) <= ALLOWED_METHODS
    assert not any(m.endswith((".acknowledge", ".update", ".delete")) for m in zbx.methods)


async def test_test_method(zbx):
    h = Harness(ZabbixPlugin(), {"url": zbx.url}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Zabbix 7.0.0-synthetic"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def _problem_view(zbx):
    zbx.problem("5001", "Disk space is low on /var", 4, clock=CLOCK + 600)
    zbx.problem("5002", "Interface Gi1/0/1: link down", 5, clock=CLOCK + 1200)
    zbx.problem("5001", "High CPU load", 2, acked=True, clock=CLOCK)
    zbx.problem("5003", "Fan failure", 3, suppressed=True)
    zbx.host("10002")["interfaces"][0]["available"] = "2"
    return view_of(await poll(zbx), now=NOW)


async def test_widget_golden_frames(zbx):
    view = await _problem_view(zbx)
    for name in ("problems", "hosts"):
        check_golden(f"zabbix_{name}", ZabbixPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(zbx):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(zbx), now=NOW)
    busy = await _problem_view(zbx)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy, busy):
        for w in ZabbixPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_maintenance_details(zbx):
    zbx.host("10002").update(maintenance_status="1", maintenanceid="77", active_available="2")
    zbx.maintenances = [{"maintenanceid": "77", "name": "Patch night", "active_till": str(int(NOW) + 7200)}]
    snap = await poll(zbx)  # off by default: no extra request, no names
    assert "maintenance.get" not in zbx.methods and "maintenances" not in snap.facts
    snap = await poll(zbx, maintenance_details=True)
    assert snap.facts["maintenances"] == [{"name": "Patch night", "hosts": 1, "until": int(NOW) + 7200}]
    item = by_key(snap)["host/10002"]
    assert item.detail.endswith("(maintenance: Patch night)") and item.labels["maintenance"] == "Patch night"
    text = render(ZabbixPlugin.widgets["hosts"]({}), view_of(snap, now=NOW), 80, 16, LINUX)
    assert "Patch night" in text and "ends in 2h" in text and "none" in text
    zbx.no_maintenance_right = True  # a role without the method: the names are left out, the source stays up
    snap = await poll(zbx, maintenance_details=True)
    assert "maintenances" not in snap.facts and snap.facts["hosts_maintenance"] == 1
    assert zbx.violations == []


async def test_refused_maintenance_get_keeps_the_login_and_waits(zbx):
    zbx.host("10002").update(maintenance_status="1", maintenanceid="77")
    zbx.no_maintenance_right = True
    h = Harness(ZabbixPlugin(now=lambda: NOW), {"url": zbx.url, "username": "viewer", "maintenance_details": True},
                {"password": zbx.password})
    try:
        for _ in range(3):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert zbx.methods.count("user.login") == 1 and zbx.methods.count("maintenance.get") == 1
