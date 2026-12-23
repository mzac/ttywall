"""azure_devops plugin against the fake Azure DevOps API (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.azure_devops import TOKEN, FakeAzureDevOps, build, work_item
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.azure_devops import AzureDevOpsPlugin, check_wiql, parse_builds
from ttywall.plugins.base import validate_options

NOW = 1_800_000_000.0
Q = "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND [System.State] <> 'Closed'"
QUEUES = [f"net | title=Network warn=3 | {Q}"]
BUILDS = ["7 main", "8"]


def plugin() -> AzureDevOpsPlugin:
    p = AzureDevOpsPlugin()
    p.now = lambda: NOW
    return p


def harness(fake, p, secrets=None, **config) -> Harness:
    return Harness(p, {"url": fake.url, "project": "Net", "queues": QUEUES, **config},
                   {"token": TOKEN} if secrets is None else secrets, interval=60.0)


async def poll(fake, p=None, secrets=None, **config):
    p = p or plugin()
    h = harness(fake, p, secrets, **config)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def az():
    f = FakeAzureDevOps()
    f.items = [
        work_item(101, "Core outage Customer-X", NOW - 7200, 1),
        work_item(102, "Slow link", NOW - 3 * 86400, 2, "Doing", "Dev One"),
        work_item(103, "Typo", NOW - 100, 4),
        work_item(104, "Other project", NOW - 100, project="App"),
    ]
    f.builds = [build(7, "net-ci", "succeeded", NOW - 900), build(7, "net-ci", "failed", NOW - 100, "topic"),
                build(8, "deploy", "failed", NOW - 600)]
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(AzureDevOpsPlugin.config_schema)
    ok = {"id": "a", "type": "azure_devops", "url": "https://dev.azure.com/example-org", "project": "Net",
          "queues": QUEUES, "builds": ["7", "Other Project/8 release/1.0"]}
    validate_options(AzureDevOpsPlugin, ok)
    validate_options(AzureDevOpsPlugin, {**ok, "queues": []})
    for bad in ({**ok, "queues": [], "builds": []}, {**ok, "queues": ["a | | DELETE FROM WorkItems"]},
                {**ok, "queues": ["a | kind=pr | " + Q]}, {**ok, "queues": [f"a | project=a/b | {Q}"]},
                {**ok, "project": "../x"}, {**ok, "project": ".."}, {**ok, "builds": ["name main"]},
                {**ok, "builds": ["7", "7"]}, {**ok, "priority_map": ["x = p9"]}, {**ok, "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AzureDevOpsPlugin, bad)
    check_wiql("  select [System.Id] from WorkItems where [System.Title] contains 'from workitemlinks'")
    for bad in ("SECRETX", "SELECT [System.Id] FROM WorkItemLinks", "SELECT 'from workitems'",
                "UPDATE x; SELECT [System.Id] FROM WorkItems"):
        with pytest.raises(ValueError) as e:
            check_wiql(bad)
        assert "SECRETX" not in str(e.value)
    assert parse_builds(["My Project/007"], "Net") == [{"project": "My Project", "id": "7", "branch": ""}]
    # a branch that ends in /number is a branch, not a project
    assert parse_builds(["12 release/5", "Web Shop/12 release/5"], "Net") == [
        {"project": "Net", "id": "12", "branch": "release/5"},
        {"project": "Web Shop", "id": "12", "branch": "release/5"}]


async def test_work_items_severity_ack_and_privacy(az):
    snap = await poll(az)
    k = by_key(snap)
    p1 = k["ticket/#101"]
    assert p1.severity is Severity.CRIT and not p1.upstream_ack and p1.title == "#101"
    p2 = k["ticket/#102"]
    assert p2.severity is Severity.WARN and p2.upstream_ack and p2.labels["state"] == "in_progress"
    assert "ticket/#104" not in k
    assert k["queue/net"].severity is Severity.WARN and k["queue/net"].detail == "3 open, 1 P1, 2 unassigned"
    everything = repr(snap)
    assert not any(x in everything for x in ("outage", "Dev One", "SECRET", "secret.person"))
    path = az.requests[-1][1]
    assert "workitems" in path and "System.Title" not in path and "Description" not in path
    assert az.wiql == [Q]


async def test_titles_assignee_counts_severity_field(az):
    snap = await poll(az, show="titles", show_assignee=True)
    p2 = by_key(snap)["ticket/#102"]
    assert p2.title == "#102 Slow link" and p2.labels["assignee"] == "Dev One"
    assert "System.Title" in az.requests[-1][1] and "secret.person" not in repr(snap)
    del az.requests[:]
    snap = await poll(az, queues=[f"a | count_only=yes project=App | {Q}"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"] and snap.facts["a_open"] == 1
    assert [m for m, _ in az.requests] == ["POST"] and "/App/_apis/wit/wiql" in az.requests[0][1]
    az.items[2]["fields"]["Microsoft.VSTS.Common.Severity"] = "1 - Critical"
    snap = await poll(az, priority_field="Microsoft.VSTS.Common.Severity", api_version="6.0")
    assert by_key(snap)["ticket/#103"].severity is Severity.CRIT
    assert by_key(snap)["ticket/#101"].labels["priority"] == "none" and "api-version=6.0" in az.requests[-1][1]


async def test_batches_of_200_and_deleted_items(az):
    az.items = [work_item(n, "x", NOW - 60, 3) for n in range(1, 451)]
    az.items[0]["gone"] = True
    snap = await poll(az, queues=[f"a | max=2 | {Q}"])
    assert [m for m, _ in az.requests] == ["POST", "GET", "GET", "GET"]
    assert snap.facts["a_open"] == 449 and snap.facts["a_more"] == 447


async def test_builds(az):
    k = by_key(await poll(az, queues=[], builds=BUILDS))
    ok = k["run/Net/7@main"]
    assert ok.severity is Severity.OK and ok.labels["result"] == "success" and ok.labels["workflow"] == "net-ci"
    bad = k["run/Net/8@*"]
    assert bad.severity is Severity.WARN and bad.labels["branch"] == "main" and bad.since == NOW - 600
    assert by_key(await poll(az, queues=[], builds=["7"]))["run/Net/7@*"].labels["result"] == "failure"
    az.builds = [build(7, "net-ci", "partiallySucceeded", NOW), build(8, "deploy", "canceled", NOW)]
    snap = await poll(az, queues=[], builds=[*BUILDS, "9", "Gone/1"], severity={"ci_partial": "crit"})
    k = by_key(snap)
    assert k["run/Net/7@main"].severity is Severity.CRIT and k["run/Net/8@*"].severity is Severity.INFO
    assert k["run/Net/9@*"].detail == "no finished build" and snap.facts["runs_failed"] == 0
    assert "SECRET-REQUESTER" not in repr(snap)


async def test_refused_queues_fail_alone(az):
    snap = await poll(az, queues=[f"a | | {Q} AND bogus", f"b | project=Nowhere | {Q}", QUEUES[0]])
    k = by_key(snap)
    assert k["queue/a"].severity is Severity.UNKNOWN and "HTTP 400" in k["queue/a"].detail
    assert "bogus" not in k["queue/a"].detail and "HTTP 404" in k["queue/b"].detail
    assert "queue/net" in k and snap.facts["queues_failed"] == 2


async def test_failures(az):
    for status in (401, 203, 302):
        az.bad_token_status = status
        with pytest.raises(AuthError) as e:
            await poll(az, secrets={"token": "WRONGWRONGWRONG"})
        assert "WRONGWRONG" not in str(e.value)
    for raw in ("<html>", "[1]", '{"workItems": [{}]}'):
        az.raw = raw
        with pytest.raises(ValueError):
            await poll(az)
    az.raw = '{"workItems": [{"id": 101}], "value": [{"id": 101}]}'
    with pytest.raises(ValueError, match="work items"):
        await poll(az)
    az.raw = None
    await az.stop()
    with pytest.raises(Exception):
        await poll(az)
    az.url = ""
    await az.start()


async def test_rate_limit_grace(az):
    p = plugin()
    h = harness(az, p)
    try:
        good = await p.poll(h.ctx)
        az.limited = True
        kept = await p.poll(h.ctx)
        assert {i.key for i in kept.items} == {i.key for i in good.items} and kept.facts["rate_limited"] == 1
        p.now = lambda: NOW + 4 * 60
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_retry_after_on_a_good_answer_skips_the_next_poll(az):
    az.slow = "3600"
    p = plugin()
    h = harness(az, p)
    try:
        await p.poll(h.ctx)
        sent = len(az.requests)
        p.now = lambda: NOW + 60
        assert (await p.poll(h.ctx)).facts["rate_limited"] == 1 and len(az.requests) == sent
        p.now = lambda: NOW + 120
        assert "rate_limited" not in (await p.poll(h.ctx)).facts and len(az.requests) > sent
    finally:
        await h.sessions.close()


async def test_read_only_test_button_and_secret_leak(az, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(az, builds=BUILDS)
    p = plugin()
    h = harness(az, p, builds=BUILDS)
    try:
        assert "1 queue(s) and 2 build" in await p.test(h.ctx)
        for method, path in (("POST", "/_apis/wit/workitems"), ("PATCH", "/_apis/wit/workitems"),
                             ("POST", "/Net/_apis/wit/workitems/$Bug"), ("POST", "/Net/_apis/build/builds"),
                             ("GET", "/_apis/wit/workitems/101"), ("GET", "/Net/_apis/wit/wiql")):
            with pytest.raises(RuntimeError):
                await p._request(h.ctx, method, path, {})
    finally:
        await h.sessions.close()
    assert az.violations == [] and {m for m, _ in az.requests} == {"GET", "POST"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text
    h = harness(az, p, queues=[f"a | | {Q} AND bogus"])
    try:
        with pytest.raises(ValueError, match="a: .*HTTP 400"):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_problem_appears_and_clears(az):
    first = az.items.pop(0)  # the only p1
    p = plugin()
    assert "ticket/#101" not in by_key(await poll(az, p=p))
    az.items.insert(0, first)
    assert by_key(await poll(az, p=p))["ticket/#101"].severity is Severity.CRIT
    az.items.pop(0)
    assert "ticket/#101" not in by_key(await poll(az, p=p))


async def test_golden_frames(az):
    view = view_of(await poll(az, show="titles", show_assignee=True, builds=BUILDS), now=NOW)
    check_golden("azure_devops_tickets", T.TicketsWidget({}), view)
    check_golden("azure_devops_queues", T.QueuesWidget({}), view)
    check_golden("azure_devops_tiles", T.TilesWidget({}), view)
    check_golden("azure_devops_runs", T.RunsWidget({}), view)
    check_golden("azure_devops_problems", T.widgets()["problems"]({}), view)
