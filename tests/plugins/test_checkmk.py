"""checkmk plugin against the fake Checkmk REST API (synthetic data only)."""

from __future__ import annotations

import dataclasses
import json
import logging
import re

import jsonschema
import pytest

from tests.plugins.fakes.checkmk import FakeCheckmk
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.checkmk import CheckmkPlugin, _folder, _folder_filter, _in_folders

SECRET = "synthetic-checkmk-secret-0001"
CORE, NAS, WEB = "core1.example.com", "nas1.example.com", "web1.example.com"


@pytest.fixture
async def cm():
    f = FakeCheckmk()
    await f.start()
    yield f
    await f.stop()


async def poll(cm, secret=SECRET, **config):
    h = Harness(CheckmkPlugin(), {"url": cm.url, "site": "mysite", "username": "ttywall-ro", **config},
                {"automation_secret": secret})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(CheckmkPlugin.config_schema)
    validate_options(CheckmkPlugin, {"id": "c", "type": "checkmk", "url": "https://cmk.example.com", "site": "mysite",
                                     "username": "ttywall-ro", "automation_secret_file": "/run/secrets/cmk"})
    for bad in ({"id": "c", "type": "checkmk", "url": "https://x", "site": "s"},
                {"id": "c", "type": "checkmk", "url": "https://x", "site": "a/b", "username": "u"},
                {"id": "c", "type": "checkmk", "url": "https://x", "site": "s", "username": "u", "automation_secret": "x"},
                {"id": "c", "type": "checkmk", "url": "https://x", "site": "s", "username": "u", "stream": True},
                {"id": "c", "type": "checkmk", "url": "https://x", "site": "s", "username": "u", "host_labels": ["nocolon"]}):
        with pytest.raises(Exception):
            validate_options(CheckmkPlugin, bad)


async def test_healthy_has_no_items_and_counts(cm):
    snap = await poll(cm)
    assert snap.items == () and snap.facts["hosts_up"] == 3 and snap.facts["hosts_down"] == 0
    assert cm.violations == []


async def test_states_map_to_severity_and_clear(cm):
    cm.set(CORE, None, 1, plugin_output="PING CRITICAL - Packet loss = 100%")
    cm.set(NAS, None, 2)
    cm.set(WEB, "Filesystem /volume1", 2, plugin_output="CRIT - 95% used")
    cm.set(WEB, "HTTP", 1, plugin_output="HTTP WARNING: 301")
    cm.set(WEB, "CPU load", 3, plugin_output="no data")
    snap = await poll(cm)
    by = {i.key: i for i in snap.items}
    assert by[f"host/{CORE}"].severity is Severity.CRIT and by[f"host/{NAS}"].severity is Severity.WARN
    assert by[f"service/{WEB}!Filesystem /volume1"].severity is Severity.CRIT
    assert by[f"service/{WEB}!HTTP"].severity is Severity.WARN and by[f"service/{WEB}!CPU load"].severity is Severity.WARN
    assert by[f"host/{CORE}"].detail.startswith("PING CRITICAL") and by[f"host/{CORE}"].since == pytest.approx(by[f"host/{CORE}"].since)
    f = snap.facts
    assert (f["hosts_down"], f["hosts_unreachable"], f["hosts_up"], f["services_critical"], f["services_warning"],
            f["services_unknown"], f["problems_services"]) == (1, 1, 1, 1, 1, 1, 3)
    cm.set(CORE, None, 0)
    cm.set(WEB, "HTTP", 0)
    snap = await poll(cm)
    assert f"host/{CORE}" not in {i.key for i in snap.items} and f"service/{WEB}!HTTP" not in {i.key for i in snap.items}


async def test_services_of_a_down_host_are_hidden(cm):
    cm.set(CORE, None, 1)
    cm.set(CORE, "HTTP", 2)
    cm.set(NAS, None, 1, state_type=0)  # soft: Checkmk is still retrying, its services stay
    cm.set(NAS, "Ping", 1)
    keys = {i.key for i in (await poll(cm)).items}
    assert f"host/{CORE}" in keys and f"service/{CORE}!HTTP" not in keys
    assert f"service/{NAS}!Ping" in keys
    cm.set(CORE, None, 0)
    assert f"service/{CORE}!HTTP" in {i.key for i in (await poll(cm)).items}


async def test_acknowledged_and_downtime_are_upstream_ack(cm):
    cm.set(CORE, None, 1, acknowledged=1)
    cm.set(WEB, "HTTP", 2, scheduled_downtime_depth=1)
    cm.set(WEB, "CPU load", 2, host_scheduled_downtime_depth=1)
    cm.set(NAS, "Filesystem /volume1", 2)
    by = {i.key: i for i in (await poll(cm)).items}
    assert by[f"host/{CORE}"].upstream_ack and by[f"service/{WEB}!HTTP"].upstream_ack
    assert by[f"service/{WEB}!CPU load"].upstream_ack and not by[f"service/{NAS}!Filesystem /volume1"].upstream_ack
    assert by[f"host/{CORE}"].severity is Severity.CRIT  # same severity, shown as acknowledged


async def test_soft_state_is_info_and_not_counted(cm):
    cm.set(WEB, "HTTP", 2, state_type=0)
    snap = await poll(cm)
    i = snap.items[0]
    assert i.severity is Severity.INFO and i.detail.startswith("soft ")
    assert snap.facts["soft"] == 1 and snap.facts["services_critical"] == 0 and snap.facts["problems_services"] == 0


async def test_filters_by_labels_and_folders(cm):
    cm.hosts[WEB]["labels"] = {"env": "prod", "cmk/os_family": "linux"}
    cm.hosts[NAS]["labels"] = {"env": "lab"}
    cm.services[(WEB, "HTTP")]["labels"] = {"team": "web"}
    for h in (CORE, NAS, WEB):
        cm.set(h, None, 1, state_type=0)  # soft down: services stay
    cm.set(WEB, "HTTP", 2)
    cm.set(WEB, "CPU load", 2)
    cm.set(NAS, "Filesystem /volume1", 2)
    keys = lambda snap: {i.key for i in snap.items}
    assert keys(await poll(cm, host_labels=["env:prod"])) == {f"host/{WEB}", f"service/{WEB}!HTTP", f"service/{WEB}!CPU load"}
    assert keys(await poll(cm, host_labels=["env:prod", "cmk/os_family:windows"])) == set()
    assert keys(await poll(cm, folders=["/servers"])) == {f"host/{WEB}", f"service/{WEB}!HTTP", f"service/{WEB}!CPU load"}
    assert keys(await poll(cm, folders=["servers/lin"])) == set()  # a folder, not a name prefix
    assert keys(await poll(cm, folders=["network", "storage/"])) == {f"host/{CORE}", f"host/{NAS}", f"service/{NAS}!Filesystem /volume1"}
    assert len(keys(await poll(cm, folders=["/"]))) == 6
    snap = await poll(cm, service_labels=["team:web"])
    assert keys(snap) == {f"host/{CORE}", f"host/{NAS}", f"host/{WEB}", f"service/{WEB}!HTTP"}
    cm.set(CORE, None, 0)
    snap = await poll(cm, folders=["network"])
    assert snap.facts["hosts_up"] == 1 and snap.items == ()
    assert cm.violations == []


def _busy(cm):
    cm.hosts[WEB]["labels"] = {"env": "prod", "note": "it's a b"}
    cm.hosts[NAS]["labels"] = {"env": "lab"}
    cm.hosts[WEB]["groups"] = ["linux", "web"]
    cm.hosts[NAS]["groups"] = ["storage"]
    cm.services[(WEB, "HTTP")]["labels"] = {"team": "web"}
    for h in (CORE, NAS, WEB):
        cm.set(h, None, 1, state_type=0)
    cm.set(WEB, "HTTP", 2)
    cm.set(WEB, "CPU load", 2)
    cm.set(NAS, "Filesystem /volume1", 2)


FILTERS = [{"host_labels": ["env:prod"]}, {"host_labels": ["note:it's a b"]}, {"host_labels": ["gone:"]},
           {"folders": ["/servers"]}, {"folders": ["servers/lin"]}, {"folders": ["network", "storage/"]},
           {"folders": ["/"]}, {"folders": ["serv.rs"]}, {"host_groups": ["web"]}, {"host_groups": ["lin"]},
           {"host_groups": ["storage", "linux"]}, {"service_labels": ["team:web"]},
           {"host_labels": ["env:prod"], "folders": ["servers"], "host_groups": ["linux"], "service_labels": ["team:web"]}]


@pytest.mark.parametrize("config", FILTERS, ids=str)
async def test_filters_in_the_query_give_what_the_check_here_gives(cm, config):
    _busy(cm)
    pushed = await poll(cm, **config)
    asked = list(cm.queries)
    cm.refuse_filters = True  # the same answer with everything sent and filtered here
    local = await poll(cm, **config)
    assert {i.key for i in pushed.items} == {i.key for i in local.items} and pushed.facts == local.facts
    if config != {"folders": ["/"]}:
        assert asked[-1]["op"] == "and"  # not OK, and the filters
    assert cm.violations == []


@pytest.mark.parametrize("folder", ["servers", "servers/linux", "serv.rs", "a+b (x)", "net[1]", "wat"])
def test_folder_filter_matches_the_same_hosts_as_the_check_here(folder):
    pattern = _folder_filter("filename", folder)["right"]
    for where in ("servers", "servers/linux", "servers/linux/web", "servers2", "old/servers", "serv.rs", "a+b (x)",
                  "a+b (x)/c", "aab x", "net[1]", "net1", "network", ""):
        filename = f"/wato/{where}/hosts.mk" if where else "/wato/hosts.mk"
        assert (re.search(pattern, filename) is not None) == _in_folders(_folder(filename), [folder]), filename


async def test_checkmk_sends_only_what_the_filters_let_through(cm):
    _busy(cm)
    snap = await poll(cm, host_groups=["web"])
    assert {i.key for i in snap.items} == {f"host/{WEB}", f"service/{WEB}!HTTP", f"service/{WEB}!CPU load"}
    assert cm.sent == [1, 2]
    assert cm.queries == [{"op": ">=", "left": "groups", "right": "web"},
                          {"op": "and", "expr": [{"op": "!=", "left": "state", "right": "0"},
                                                 {"op": ">=", "left": "host_groups", "right": "web"}]}]
    cm.sent.clear()
    await poll(cm, folders=["servers"], service_labels=["team:web"])
    assert cm.sent == [1, 1]


async def test_a_refused_filter_is_left_out_for_an_hour(cm):
    _busy(cm)
    cm.refuse_filters = True
    now = [1000.0]
    h = Harness(CheckmkPlugin(lambda: now[0]), {"url": cm.url, "site": "mysite", "username": "ttywall-ro",
                                               "host_groups": ["web"]}, {"automation_secret": SECRET})
    try:
        await h.plugin.poll(h.ctx)
        n = len(cm.requests)
        assert n == 3  # hosts: with the filter (refused), then without; services: without at once
        await h.plugin.poll(h.ctx)
        assert len(cm.requests) == n + 2
        now[0] += 3601
        cm.refuse_filters = False
        cm.queries.clear()
        await h.plugin.poll(h.ctx)
        assert cm.queries[0] == {"op": ">=", "left": "groups", "right": "web"}
    finally:
        await h.sessions.close()


async def test_severity_override(cm):
    cm.set(WEB, "HTTP", 1)
    cm.set(CORE, None, 1)
    snap = await poll(cm, severity={"service_warning": "info", "host_down": "warn"})
    by = {i.key: i for i in snap.items}
    assert by[f"service/{WEB}!HTTP"].severity is Severity.INFO and by[f"host/{CORE}"].severity is Severity.WARN


async def test_wrong_secret_is_auth_error(cm):
    with pytest.raises(AuthError, match="401"):
        await poll(cm, secret="wrong")


@pytest.mark.parametrize("status,exc", [(403, AuthError), (500, ConnectionError)])
async def test_http_errors(cm, status, exc):
    cm.status_override = status
    with pytest.raises(exc):
        await poll(cm)


async def test_unreachable():
    h = Harness(CheckmkPlugin(), {"url": "http://127.0.0.1:9", "site": "mysite", "username": "u"}, {"automation_secret": "x"})
    try:
        with pytest.raises(Exception):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


@pytest.mark.parametrize("raw", ["not json", "[]", '{"value": 3}', '{"value": [{"id": "x"}]}',
                                 '{"value": [{"extensions": {"state": "x"}}]}'])
async def test_malformed_answer(cm, raw):
    cm.raw = raw
    with pytest.raises(ValueError):
        await poll(cm)


async def test_only_get_and_secret_never_leaks(cm, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-checkmk-4242"
    cm.secret = marker
    cm.set(WEB, "HTTP", 2)
    snap = await poll(cm, secret=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert cm.violations == [] and {m for m, _ in cm.requests} == {"GET"}
    assert any("/service/collections/all" in p and "query=" in p for _, p in cm.requests)


async def test_test_method(cm):
    h = Harness(CheckmkPlugin(), {"url": cm.url, "site": "mysite", "username": "ttywall-ro"}, {"automation_secret": SECRET})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Checkmk 2.3.0p12, site mysite"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(cm):
    cm.set(CORE, None, 1, plugin_output="PING CRITICAL - Packet loss = 100%")
    cm.set(NAS, "Filesystem /volume1", 2, plugin_output="CRIT - 95% used")
    cm.set(WEB, "HTTP", 1, plugin_output="HTTP WARNING: 301")
    cm.set(WEB, "CPU load", 3, plugin_output="no data")
    cm.set(WEB, "HTTP", 1, acknowledged=1)
    snap = await poll(cm)
    items = tuple(dataclasses.replace(i, since=1796000000 + 3600 * n) for n, i in enumerate(sorted(snap.items, key=lambda i: i.key)))
    view = view_of(Snapshot(items=items, facts=snap.facts), now=1796000000 + 7200)
    for name in ("summary", "alerts", "problems"):
        check_golden(f"checkmk_{name}", CheckmkPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(cm):
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(cm))
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in CheckmkPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_services_of_a_down_host_shown_when_option_off(cm):
    cm.set(CORE, None, 1)
    cm.set(CORE, "HTTP", 2)
    keys = {i.key for i in (await poll(cm, hide_down_host_services=False)).items}
    assert f"host/{CORE}" in keys and f"service/{CORE}!HTTP" in keys
