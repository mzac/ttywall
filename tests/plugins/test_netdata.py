"""netdata plugin against the fake Netdata API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.netdata import FakeNetdata, alarm
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.netdata import NetdataPlugin

TOKEN = "synthetic-netdata-token-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def nd():
    f = FakeNetdata()
    await f.start()
    yield f
    await f.stop()


async def poll(nd: FakeNetdata, token: str | None = None, **config):
    h = Harness(NetdataPlugin(), {"url": nd.url, **config}, {"token": token} if token else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(NetdataPlugin.config_schema)
    validate_options(NetdataPlugin, {"id": "n", "type": "netdata", "url": "http://node1.example.net:19999",
                                     "hosts": ["node1"], "token_env": "ND", "interval": 30})
    for bad in ({"id": "n", "type": "netdata"}, {"id": "n", "type": "netdata", "url": "http://x", "token": "clear"},
                {"id": "n", "type": "netdata", "url": "http://x", "severity": {"critical": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(NetdataPlugin, bad)
    assert NetdataPlugin.api == 1 and set(NetdataPlugin.secrets) == {"token"}


async def test_healthy_and_alarm_appears_and_clears(nd):
    snap = await poll(nd)
    assert [i.key for i in snap.items] == ["host/node1"] and snap.items[0].severity is Severity.OK
    nd.hosts["node1"]["system.cpu.10min_cpu_usage"] = alarm("10min_cpu_usage", "system.cpu", "CRITICAL", info="CPU")
    nd.hosts["node1"]["disk_space._"] = alarm("disk_space_usage", "disk_space._", "WARNING", 85.2, "%")
    nd.hosts["node1"]["x.y"] = alarm("clear_one", "x.y", "CLEAR")
    nd.hosts["node1"]["u.v"] = alarm("not_ready", "u.v", "UNINITIALIZED")
    snap = await poll(nd)
    k = by_key(snap)
    assert k["alarm/node1/system.cpu.10min_cpu_usage"].severity is Severity.CRIT
    assert k["alarm/node1/disk_space._"].severity is Severity.WARN and "85.2 %" in k["alarm/node1/disk_space._"].detail
    assert len(snap.items) == 3 and snap.facts["crit"] == 1 and snap.facts["warn"] == 1
    assert k["alarm/node1/disk_space._"].since == 1_799_990_000
    nd.hosts["node1"].clear()
    assert all(i.severity is Severity.OK for i in (await poll(nd)).items)  # cleared


async def test_silenced_is_acknowledged_and_ignore_list_and_severity_map(nd):
    nd.hosts["node1"]["a.b"] = alarm("ram", "a.b", "CRITICAL", silenced=True)
    nd.hosts["node1"]["c.d"] = alarm("Noisy", "c.d", "WARNING")
    snap = await poll(nd, ignore=["noisy"], severity={"critical": "warn"})
    k = by_key(snap)
    assert k["alarm/node1/a.b"].upstream_ack and k["alarm/node1/a.b"].severity is Severity.WARN
    assert "alarm/node1/c.d" not in k and snap.facts["silenced"] == 1


async def test_flags_given_as_strings(nd):
    nd.hosts["node1"]["a.b"] = {**alarm("ram", "a.b", "CRITICAL"), "silenced": "true"}
    nd.hosts["node1"]["c.d"] = {**alarm("disk", "c.d", "WARNING"), "silenced": "false", "disabled": "false"}
    nd.hosts["node1"]["e.f"] = {**alarm("off", "e.f", "WARNING"), "disabled": "true"}
    nd.hosts["node1"]["g.h"] = {**alarm("gone", "g.h", "WARNING"), "active": "false"}
    k = by_key(await poll(nd))
    assert k["alarm/node1/a.b"].upstream_ack and not k["alarm/node1/c.d"].upstream_ack
    assert "alarm/node1/e.f" not in k and "alarm/node1/g.h" not in k


async def test_test_method_without_mirrored_hosts(nd):
    nd.hosts = {}
    h = Harness(NetdataPlugin(), {"url": nd.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Netdata v1.99.0-synthetic on ?"
    finally:
        await h.sessions.close()


async def test_parent_with_child_hosts(nd):
    nd.hosts["node2"] = {"a.b": alarm("ram", "a.b", "WARNING")}
    snap = await poll(nd, hosts=["node1", "node2"])
    assert {"host/node1", "host/node2", "alarm/node2/a.b"} == {i.key for i in snap.items}
    assert [h["host"] for h in snap.facts["hosts"]] == ["node1", "node2"]
    with pytest.raises(ValueError, match="child host"):
        await poll(nd, hosts=["unknown"])
    with pytest.raises(ValueError, match="hostname"):
        await poll(nd, hosts=["../x"])


async def test_bearer_token_and_wrong_token_is_auth_error_without_the_secret(nd, caplog):
    caplog.set_level(logging.DEBUG)
    nd.token = TOKEN
    assert (await poll(nd, token=TOKEN)).facts["host_count"] == 1
    with pytest.raises(AuthError) as e:
        await poll(nd, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(nd, caplog):
    caplog.set_level(logging.DEBUG)
    nd.token = TOKEN
    cfg = {"id": "nd", "type": "netdata", "url": nd.url, "token_env": "ND_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"ND_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "nd", SourceState.AUTH_FAILED)
        assert "wrong-marker-token-9999" not in (store.view("nd").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(nd):
    url = nd.url
    await nd.stop()
    cfg = {"id": "nd", "type": "netdata", "url": url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "nd", SourceState.FAILED)
        assert store.view("nd").status.last_error and not store.view("nd").items


async def test_malformed_answer_raises_nothing_invented(nd):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"alarms": []}', '{"alarms": {"a": 5}}'):
        nd.raw = raw
        with pytest.raises(ValueError):
            await poll(nd)
    nd.raw = None
    nd.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(nd)


async def test_only_reads_and_secret_never_leaks(nd, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-nd-4242"
    nd.token = marker
    nd.hosts["node1"]["a.b"] = alarm("ram", "a.b", "WARNING")
    snap = await poll(nd, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert nd.violations == [] and {m for m, _ in nd.requests} == {"GET"}


async def test_test_method(nd):
    h = Harness(NetdataPlugin(), {"url": nd.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Netdata v1.99.0-synthetic on node1"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(nd):
    nd.hosts["node1"]["system.cpu.cpu"] = alarm("10min_cpu_usage", "system.cpu", "CRITICAL", 97.3, "%", "CPU utilization over 10 min")
    nd.hosts["node1"]["disk_space._"] = alarm("disk_space_usage", "disk_space._", "WARNING", 85.2, "%", "Disk / is filling up", 1_799_999_000)
    nd.hosts["node1"]["mem.ram"] = alarm("ram_in_use", "mem.ram", "WARNING", 91, "%", "RAM", silenced=True)
    nd.hosts["node2"] = {}
    view = view_of(await poll(nd, hosts=["node1", "node2"]), now=NOW)
    for name in ("summary", "alarms", "problems"):
        check_golden(f"netdata_{name}", NetdataPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(nd):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    nd.hosts["node1"]["a.b"] = alarm("ram", "a.b", "WARNING")
    snap = await poll(nd)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in NetdataPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
