"""youtrack plugin against the fake YouTrack API (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.youtrack import TOKEN, FakeYouTrack, issue
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.youtrack import YouTrackPlugin, check_query

NOW = 1_800_000_000.0
QUEUES = ["net | title=Network warn=3 | project: NET #Unresolved"]


def plugin() -> YouTrackPlugin:
    p = YouTrackPlugin()
    p.now = lambda: NOW
    return p


async def poll(fake, p=None, secrets=None, **config):
    p = p or plugin()
    h = Harness(p, {"url": fake.url, "queues": QUEUES, **config}, {"token": TOKEN} if secrets is None else secrets,
                interval=60.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def yt():
    f = FakeYouTrack()
    f.items = [
        issue("NET-1", "Core outage Customer-X", NOW - 7200, "Critical"),
        issue("NET-2", "Slow link", NOW - 3 * 86400, "Major", "In Progress", "Dev One"),
        issue("NET-3", "Typo", NOW - 100, "Minor"),
        issue("APP-4", "Other project", NOW - 100),
    ]
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(YouTrackPlugin.config_schema)
    ok = {"id": "y", "type": "youtrack", "url": "https://youtrack.example.com", "queues": QUEUES}
    validate_options(YouTrackPlugin, ok)
    for bad in ({**ok, "queues": []}, {**ok, "queues": ["a | | project: NET"]},
                {**ok, "queues": ["a | kind=pr | #Unresolved"]}, {**ok, "priority_map": ["x = p9"]},
                {**ok, "unassigned_after": "soon"}, {**ok, "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(YouTrackPlugin, bad)
    check_query("project: {Nétwork team}, APP #Unresolved Priority: Critical")
    with pytest.raises(ValueError, match="#Unresolved") as e:
        YouTrackPlugin._parse_queues(["a | | SECRET-QUERY"])
    assert "SECRET-QUERY" not in str(e.value)


async def test_issues_severity_ack_and_privacy(yt):
    snap = await poll(yt)
    k = by_key(snap)
    p1 = k["ticket/NET-1"]
    assert p1.severity is Severity.CRIT and not p1.upstream_ack and p1.title == "NET-1"
    p2 = k["ticket/NET-2"]
    assert p2.severity is Severity.WARN and p2.upstream_ack and p2.labels["state"] == "in_progress"
    assert "ticket/APP-4" not in k
    assert k["queue/net"].severity is Severity.WARN and k["queue/net"].detail == "3 open, 1 P1, 2 unassigned"
    everything = repr(snap)
    assert not any(x in everything for x in ("outage", "Dev One", "SECRET-BODY", "SECRET-CUSTOMER"))
    path = yt.requests[-1][1]
    assert "summary" not in path and "description" not in path and "Customer" not in path


async def test_titles_assignee_counts_and_fields(yt):
    snap = await poll(yt, show="titles", show_assignee=True)
    p2 = by_key(snap)["ticket/NET-2"]
    assert p2.title == "NET-2 Slow link" and p2.labels["assignee"] == "Dev One" and "summary" in yt.requests[-1][1]
    snap = await poll(yt, queues=["a | count_only=yes | #Unresolved"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"] and snap.facts["a_open"] == 4
    assert "summary" not in yt.requests[-1][1] and "customFields" not in yt.requests[-1][1]


async def test_max_lists_the_worst_and_counts_all(yt):
    snap = await poll(yt, queues=["a | max=1 | #Unresolved"])
    assert [i.key for i in snap.items] == ["ticket/NET-1", "queue/a"]
    assert snap.facts["a_open"] == 4 and snap.facts["a_more"] == 3


async def test_issues_beyond_max_still_count(yt):
    """An old unassigned issue below more severe ones is not listed, but ``oldest=`` and the counts see it."""
    yt.items = [issue(f"NET-{n}", "x", NOW - 60, "Critical", assignee="Dev One") for n in (1, 2)]
    yt.items.append(issue("NET-3", "x", NOW - 5 * 86400))
    snap = await poll(yt, queues=["a | max=1 oldest=2d | #Unresolved"])
    k = by_key(snap)
    assert set(k) == {"ticket/NET-1", "queue/a"} and k["queue/a"].severity is Severity.WARN
    assert snap.facts["a_p1"] == 2 and snap.facts["a_unassigned"] == 1 and snap.facts["a_truncated"] == 1


async def test_resolved_issues_are_dropped(yt):
    yt.items[0]["resolved"] = int(NOW * 1000)
    snap = await poll(yt, queues=["a | | #Unresolved or project: NET", "b | count_only=yes | #Unresolved"])
    assert "ticket/NET-1" not in by_key(snap) and snap.facts["b_open"] == 3


async def test_bad_query_fails_only_that_queue(yt):
    snap = await poll(yt, queues=["a | | bogus #Unresolved", QUEUES[0]])
    k = by_key(snap)
    assert k["queue/a"].severity is Severity.UNKNOWN and "HTTP 400" in k["queue/a"].detail
    assert "queue/net" in k and snap.facts["queues_failed"] == 1


async def test_failures(yt):
    with pytest.raises(AuthError) as e:
        await poll(yt, secrets={"token": "perm:WRONGWRONG"})
    assert "WRONGWRONG" not in str(e.value)
    for raw in ("<html>", '{"a": 1}', "[1]", '[{"idReadable": "NET-1"}]'):
        yt.raw = raw
        with pytest.raises(ValueError):
            await poll(yt)
    yt.raw, yt.redirect_to = None, "http://127.0.0.2:9/steal"
    with pytest.raises(ConnectionError, match="302"):
        await poll(yt)
    await yt.stop()
    with pytest.raises(Exception):
        await poll(yt)
    await yt.start()


async def test_rate_limit_grace(yt):
    p = plugin()
    h = Harness(p, {"url": yt.url, "queues": QUEUES}, {"token": TOKEN}, interval=60.0)
    try:
        good = await p.poll(h.ctx)
        yt.limited = True
        kept = await p.poll(h.ctx)
        assert {i.key for i in kept.items} == {i.key for i in good.items} and kept.facts["rate_limited"] == 1
        p.now = lambda: NOW + 4 * 60
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_read_only_test_button_and_secret_leak(yt, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(yt)
    p = plugin()
    h = Harness(p, {"url": yt.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        assert "1 queue(s)" in await p.test(h.ctx)
        for bad in ("/api/issues/NET-1", "/api/issues/NET-1/comments", "/api/commands", "/api/users/me"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, bad, [])
    finally:
        await h.sessions.close()
    assert yt.violations == [] and {m for m, _ in yt.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text
    h = Harness(p, {"url": yt.url, "queues": ["a | | bogus #Unresolved"]}, {"token": TOKEN})
    try:
        with pytest.raises(ValueError, match="a: .*HTTP 400"):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_golden_frames(yt):
    view = view_of(await poll(yt, show="titles", show_assignee=True), now=NOW)
    check_golden("youtrack_tickets", T.TicketsWidget({}), view)
    check_golden("youtrack_queues", T.QueuesWidget({}), view)
    check_golden("youtrack_tiles", T.TilesWidget({}), view)
    check_golden("youtrack_problems", T.widgets()["problems"]({}), view)


async def test_problem_appears_and_clears(yt):
    first = yt.items.pop(0)  # the only p1 issue
    p = plugin()
    assert "ticket/NET-1" not in by_key(await poll(yt, p=p))
    yt.items.insert(0, first)
    assert by_key(await poll(yt, p=p))["ticket/NET-1"].severity is Severity.CRIT
    yt.items.pop(0)
    assert "ticket/NET-1" not in by_key(await poll(yt, p=p))
