"""linear plugin against the fake Linear GraphQL API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.linear import KEY, FakeLinear, issue
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins import linear as L

NOW = 1_800_000_000.0
QUEUES = ["net | title=Network warn=3 | team=NET"]


def at(offset: float) -> str:
    return datetime.fromtimestamp(NOW + offset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def plugin() -> L.LinearPlugin:
    p = L.LinearPlugin()
    p.now = lambda: NOW
    return p


async def poll(fake, p=None, secrets=None, **config):
    p = p or plugin()
    h = Harness(p, {"url": fake.url, "queues": QUEUES, **config}, {"api_key": KEY} if secrets is None else secrets,
                interval=60.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def ln():
    f = FakeLinear()
    f.items = [
        issue("NET-1", "Core outage Customer-X", at(-7200), 1),
        issue("NET-2", "Slow link", at(-3 * 86400), 2, "started", "dev-one"),
        issue("NET-3", "Typo", at(-100), 4, sla=at(600)),
        issue("NET-4", "Late", at(-200), 0, sla=at(-60), assignee="dev-two"),
        issue("NET-5", "Done", at(-200), 1, "completed"),
        issue("APP-6", "Other team", at(-100)),
    ]
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(L.LinearPlugin.config_schema)
    ok = {"id": "l", "type": "linear", "queues": QUEUES}
    validate_options(L.LinearPlugin, ok)
    for bad in ({**ok, "queues": []}, {**ok, "queues": ["a | | team=NÉT"]}, {**ok, "queues": ["a | | project=NET,"]},
                {**ok, "queues": ["a | | label=\"x"]}, {**ok, "queues": ["a | | state=completed"]},
                {**ok, "queues": ["a | | priority=0"]}, {**ok, "queues": ["a | | team<=2"]},
                {**ok, "queues": ["a | | team=A team=B"]}, {**ok, "queues": ["a | | bogus=1"]},
                {**ok, "queues": ["a | | mutation{}"]}, {**ok, "queues": ["a | kind=pr | team=NET"]},
                {**ok, "sla_warn_before": "soon"}, {**ok, "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(L.LinearPlugin, bad)
    with pytest.raises(ValueError, match="line 1") as e:
        L.LinearPlugin._parse_queues(["a | | SECRET-QUERY"])
    assert "SECRET-QUERY" not in str(e.value)


def test_filter():
    assert L.parse_filter('team=net,app priority<=2 state=started label="needs triage",prod assignee=none '
                          'project="Core nétwork"') == {
        "state": {"type": {"in": ["started"]}}, "team": {"key": {"in": ["NET", "APP"]}},
        "priority": {"lte": 2, "gte": 1}, "labels": {"some": {"name": {"in": ["needs triage", "prod"]}}},
        "assignee": {"null": True}, "project": {"name": {"in": ["Core nétwork"]}}}
    assert L.parse_filter("priority=1")["state"]["type"]["in"] == list(L.STATE_TYPES)


async def test_issues_severity_sla_ack_and_privacy(ln):
    snap = await poll(ln)
    k = by_key(snap)
    assert k["ticket/NET-1"].severity is Severity.CRIT and not k["ticket/NET-1"].upstream_ack
    p2 = k["ticket/NET-2"]
    assert p2.severity is Severity.WARN and p2.upstream_ack and p2.labels["state"] == "in_progress"
    assert k["ticket/NET-3"].labels["sla"] == "risk" and k["ticket/NET-3"].severity is Severity.WARN
    late = k["ticket/NET-4"]
    assert late.severity is Severity.CRIT and late.labels["sla"] == "breached" and not late.upstream_ack
    assert "ticket/NET-5" not in k and "ticket/APP-6" not in k
    assert k["queue/net"].detail == "4 open, 1 P1, 2 unassigned"
    assert not any(x in repr(snap) for x in ("outage", "dev-one"))
    sent = ln.sent[-1]["query"]
    assert " title" not in sent and "displayName" not in sent and "description" not in sent


async def test_titles_assignee_counts_and_max(ln):
    snap = await poll(ln, show="titles", show_assignee=True)
    p2 = by_key(snap)["ticket/NET-2"]
    assert p2.title == "NET-2 Slow link" and p2.labels["assignee"] == "dev-one"
    snap = await poll(ln, queues=["a | count_only=yes | team=NET"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"] and snap.facts["a_open"] == 4
    assert ln.sent[-1]["query"] == L.COUNT_DOCUMENT
    snap = await poll(ln, queues=["a | max=1 | team=NET"])
    assert [i.key for i in snap.items] == ["ticket/NET-1", "queue/a"] and snap.facts["a_more"] == 3


async def test_only_the_constant_queries_are_ever_sent(ln, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(ln, queues=['a | | label="mutation { issueDelete }"', QUEUES[0]], show="titles")
    await poll(ln, queues=["b | count_only=yes | team=NET"])
    p = plugin()
    h = Harness(p, {"url": ln.url, "queues": QUEUES}, {"api_key": KEY})
    try:
        assert "1 queue(s)" in await p.test(h.ctx)
        for doc in ('mutation { issueDelete(id: "x") { success } }', "query { viewer { email } }",
                    L.COUNT_DOCUMENT + " mutation { x }"):
            with pytest.raises(RuntimeError):
                await p._query(h.ctx, doc, {})
    finally:
        await h.sessions.close()
    assert ln.violations == [] and {s["query"] for s in ln.sent} <= L.ALLOWED_DOCUMENTS
    assert all(d.startswith("query ") and "mutation" not in d for d in L.ALLOWED_DOCUMENTS)
    assert {(m, path) for m, path in ln.requests} == {("POST", "/graphql")}
    assert KEY not in repr(snap) and KEY not in caplog.text  # secret leak


async def test_refused_query_and_failures(ln):
    ln.error = "INVALID_INPUT"
    snap = await poll(ln)
    assert snap.items[0].severity is Severity.UNKNOWN and "INVALID_INPUT" in snap.items[0].detail
    p = plugin()
    h = Harness(p, {"url": ln.url, "queues": QUEUES}, {"api_key": KEY})
    try:
        with pytest.raises(ValueError, match="net: Linear refused"):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()
    ln.error = None
    for raw in ('{"errors": "no"}', '{"errors": [{"extensions": ["x"]}]}', '{"errors": [1]}'):
        ln.raw = raw
        assert (await poll(ln)).items[0].severity is Severity.UNKNOWN
    ln.raw = None
    with pytest.raises(AuthError) as e:
        await poll(ln, secrets={"api_key": "lin_api_WRONGWRONG"})
    assert "WRONGWRONG" not in str(e.value)
    for raw in ("<html>", '{"data": null}', '{"data": {"issues": {"nodes": [1]}}}',
                '{"data": {"issues": {"nodes": [{}]}}}'):
        ln.raw = raw
        with pytest.raises(ValueError):
            await poll(ln)
    await ln.stop()
    with pytest.raises(Exception):
        await poll(ln)
    await ln.start()


async def test_rate_limit_grace(ln):
    p = plugin()
    h = Harness(p, {"url": ln.url, "queues": QUEUES}, {"api_key": KEY}, interval=60.0)
    try:
        good = await p.poll(h.ctx)
        ln.limited = True
        kept = await p.poll(h.ctx)
        assert {i.key for i in kept.items} == {i.key for i in good.items} and kept.facts["rate_limited"] == 1
        n = len(ln.requests)
        await p.poll(h.ctx)
        assert len(ln.requests) == n
        p.now = lambda: NOW + 4 * 60
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_golden_frames(ln):
    view = view_of(await poll(ln, show="titles", show_assignee=True), now=NOW)
    check_golden("linear_tickets", T.TicketsWidget({}), view)
    check_golden("linear_queues", T.QueuesWidget({}), view)
    check_golden("linear_tiles", T.TilesWidget({}), view)
    check_golden("linear_problems", T.widgets()["problems"]({}), view)


async def test_problem_appears_and_clears(ln):
    first = ln.items.pop(0)  # the only p1 issue
    p = plugin()
    assert "ticket/NET-1" not in by_key(await poll(ln, p=p))
    ln.items.insert(0, first)
    assert by_key(await poll(ln, p=p))["ticket/NET-1"].severity is Severity.CRIT
    ln.items.pop(0)
    assert "ticket/NET-1" not in by_key(await poll(ln, p=p))
