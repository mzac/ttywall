"""redmine plugin against the fake Redmine API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.redmine import KEY, FakeRedmine, issue
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.redmine import RedminePlugin, parse_filter

NOW = 1_800_000_000.0
QUEUES = ["bugs | title=Bugs warn=5 | project_id=ops&status_id=open"]


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plugin() -> RedminePlugin:
    p = RedminePlugin()
    p.now = lambda: NOW
    return p


async def poll(p, fake, secrets=None, **config):
    h = Harness(p, {"url": fake.url, **config}, {"api_key": KEY} if secrets is None else secrets, interval=60.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def populate(f: FakeRedmine) -> None:
    f.searches["ops"] = [
        issue(101, "Core outage Customer-X", ago(7200), "Immediate"),
        issue(102, "Slow page", ago(3 * 86400), "High", "Dev One"),
        issue(103, "Typo", ago(100), "Low"),
        issue(104, "No priority", ago(50), None)]
    f.searches["help"] = [issue(201, "Printer", ago(5 * 3600), "Normal", "Dev Two", "Help desk")]


@pytest.fixture
async def redmine():
    f = FakeRedmine()
    populate(f)
    await f.start()
    yield f
    await f.stop()


def test_schema_filter_and_check_config():
    jsonschema.Draft202012Validator.check_schema(RedminePlugin.config_schema)
    ok = {"id": "r", "type": "redmine", "url": "https://redmine.example.com", "queues": QUEUES}
    validate_options(RedminePlugin, ok)
    bad = [{k: v for k, v in ok.items() if k != "url"}, {k: v for k, v in ok.items() if k != "queues"},
           {**ok, "queues": ["nopipes"]}, {**ok, "priority_map": ["x = p9"]}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(RedminePlugin, b)
    for q in ("a | | limit=500", "a | | project_id=x&key=abc", "a | | include=attachments"):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(RedminePlugin, {**ok, "queues": [q]})
    assert parse_filter("?status_id=open&f[]=status_id") == [("status_id", "open"), ("f[]", "status_id")]
    assert RedminePlugin.api == 1 and set(RedminePlugin.secrets) == {"api_key"}


async def test_issues_priority_ack_and_privacy(redmine):
    snap = await poll(plugin(), redmine, queues=QUEUES)
    k = by_key(snap)
    a = k["ticket/101"]
    assert a.severity is Severity.CRIT and a.labels["priority"] == "p1" and a.title == "101" and not a.upstream_ack
    b = k["ticket/102"]
    assert b.severity is Severity.WARN and b.upstream_ack
    assert k["ticket/103"].severity is Severity.INFO and k["ticket/104"].labels["priority"] == "none"
    text = repr(snap)
    for secret in ("outage", "Dev One", "SECRET-BODY-TEXT", "SECRET-AUTHOR"):
        assert secret not in text
    f = snap.facts
    assert f["bugs_open"] == 4 and f["bugs_p1"] == 1 and f["bugs_p2"] == 1 and f["bugs_unassigned"] == 3
    assert f["queues_failed"] == 0


async def test_request_parameters_titles_and_priority_map(redmine):
    snap = await poll(plugin(), redmine, queues=QUEUES, show="titles", show_assignee=True, priority_map=["low = p1"])
    seen = redmine.seen[-1]
    assert seen["status_id"] == "open" and seen["sort"] == "created_on:asc" and seen["limit"] == "25"
    t = by_key(snap)["ticket/102"]
    assert t.title == "102 Slow page" and t.labels["assignee"] == "Dev One"
    assert snap.facts["bugs_p1"] == 2
    await poll(plugin(), redmine, queues=["a | | project_id=ops&sort=priority:desc"])
    assert redmine.seen[-1]["sort"] == "priority:desc"


async def test_counts_truncation_count_only_and_rejected_filter(redmine):
    redmine.searches["big"] = [issue(1000 + n, "x", ago(n + 10), "Low") for n in range(1, 251)]
    snap = await poll(plugin(), redmine, queues=["big | max=5 warn=100 | project_id=big"])
    assert snap.facts["big_open"] == 250 and snap.facts["big_more"] == 245
    assert by_key(snap)["queue/big"].severity is Severity.WARN
    snap = await poll(plugin(), redmine, queues=["big | count_only=yes | project_id=big"])
    assert snap.facts["big_open"] == 250 and len(snap.items) == 1 and redmine.seen[-1]["limit"] == "1"
    redmine.bad.add("bad")
    snap = await poll(plugin(), redmine, queues=QUEUES + ["b | | project_id=bad", "c | | limit=9"])
    k = by_key(snap)
    assert k["queue/b"].severity is Severity.UNKNOWN and k["queue/c"].severity is Severity.UNKNOWN
    assert "queue/bugs" in k and snap.facts["queues_failed"] == 2


async def test_issue_appears_and_clears(redmine):
    p = plugin()
    h = Harness(p, {"url": redmine.url, "queues": QUEUES}, {"api_key": KEY})
    try:
        first = by_key(await p.poll(h.ctx))
        redmine.searches["ops"].pop(0)
        later = by_key(await p.poll(h.ctx))
    finally:
        await h.sessions.close()
    assert "ticket/101" in first and "ticket/101" not in later


async def test_failures_wrong_credentials_unreachable_malformed(redmine):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), redmine, secrets={"api_key": "WRONG-KEY-VALUE"}, queues=QUEUES)
    assert "WRONG-KEY" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), redmine, secrets={}, queues=QUEUES)
    for raw in ({"issues": 5, "total_count": 1}, {"total_count": 1}, {"issues": [{"id": "x"}], "total_count": 1},
                {"issues": [{"id": 1, "created_on": "bad"}], "total_count": 1}):
        redmine.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), redmine, queues=QUEUES)
    redmine.raw = None
    await redmine.stop()
    with pytest.raises(Exception):
        await poll(plugin(), redmine, queues=QUEUES)
    await redmine.start()


async def test_read_only_allow_list_secret_leak_and_test_button(redmine, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), redmine, queues=QUEUES)
    p = plugin()
    h = Harness(p, {"url": redmine.url, "queues": QUEUES}, {"api_key": KEY})
    try:
        msg = await p.test(h.ctx)
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/issues/1.json")
    finally:
        await h.sessions.close()
    assert msg.startswith("connected; Redmine") and "SECRET-LOGIN" not in msg
    assert redmine.violations == [] and {m for m, _ in redmine.requests} == {"GET"}
    assert KEY not in repr(snap) and KEY not in caplog.text
    h = Harness(p, {"url": redmine.url, "queues": QUEUES}, {"api_key": "nope"})
    try:
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_golden_frames():
    f = FakeRedmine()
    populate(f)
    await f.start()
    try:
        qs = QUEUES + ['help | title="Help desk" oldest=4h | project_id=help']
        snap = await poll(plugin(), f, queues=qs, show="titles")
    finally:
        await f.stop()
    v = view_of(snap, now=NOW)
    check_golden("redmine_tickets", T.TicketsWidget({}), v)
    check_golden("redmine_queues", T.QueuesWidget({}), v)
    check_golden("redmine_tiles", T.TilesWidget({}), v)
    check_golden("redmine_problems", T.widgets()["problems"]({}), v)
