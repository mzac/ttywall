"""servicenow plugin against the fake ServiceNow instance (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.servicenow import (CLIENT_ID, CLIENT_SECRET, PASSWORD, USER, FakeServiceNow, sid, ticket)
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.servicenow import ServiceNowPlugin, parse_state_map

NOW = 1_800_000_000.0
QUEUES = ["incidents | title=Incidents warn=5 | assignment_group.name=Network"]
BASIC = {"auth": "basic", "username": USER}
BASIC_SECRETS = {"password": PASSWORD}
OAUTH = {"auth": "oauth", "client_id": CLIENT_ID}
OAUTH_SECRETS = {"client_secret": CLIENT_SECRET}


def ts(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def plugin() -> ServiceNowPlugin:
    p = ServiceNowPlugin()
    p.now = lambda: NOW
    return p


def creds(fake):
    return (BASIC, BASIC_SECRETS) if fake.auth == "basic" else (OAUTH, OAUTH_SECRETS)


async def poll(p, fake, secrets=None, **config):
    c, s = creds(fake)
    h = Harness(p, {"url": fake.url, **c, **config}, s if secrets is None else secrets, interval=60.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def populate(f: FakeServiceNow) -> None:
    f.tables["incident"] = [
        ticket(1, "INC0010001", ts(7200), "1", None, "Network", "1", "Core outage Customer-X"),
        ticket(2, "INC0010002", ts(3 * 86400), "2", "Dev One", "Network", "2", "Slow page"),
        ticket(3, "INC0010003", ts(100), "4", None, "Network", "1", "Typo"),
        ticket(4, "INC0010004", ts(50), None, None, None, "1", "No priority")]
    f.tables["change_request"] = [ticket(5, "CHG0030001", ts(5 * 3600), "3", "Dev Two", "CAB", "-1", "Upgrade")]


@pytest.fixture(params=["basic", "oauth"])
async def snow(request):
    f = FakeServiceNow(request.param)
    populate(f)
    await f.start()
    yield f
    await f.stop()


# ---- configuration ----------------------------------------------------------------------------------------------

def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(ServiceNowPlugin.config_schema)
    ok = {"id": "s", "type": "servicenow", "url": "https://example.service-now.com", **BASIC, "queues": QUEUES}
    validate_options(ServiceNowPlugin, ok)
    validate_options(ServiceNowPlugin, {"id": "s", "type": "servicenow", "url": ok["url"], **OAUTH,
                                        "queues": ["c | table=change_request | state=-1"], "sla": True,
                                        "state_map": ["change_request:-2 = in_progress"]})
    bad = [{k: v for k, v in ok.items() if k != "url"},
           {k: v for k, v in ok.items() if k != "username"},  # basic needs the user
           {k: v for k, v in ok.items() if k != "queues"},
           {**ok, "queues": ["nopipes"]}, {**ok, "queues": ["a | table=Bad-Table | x=1"]},
           {**ok, "queues": ["a | table=a/../b | x=1"]}, {**ok, "queues": ["a | max=500 | x=1"]},
           {**ok, "state_map": ["nonsense"]}, {**ok, "state_map": ["2 = done"]}, {**ok, "sla_warn_within": "soon"},
           {**ok, "auth": "password"}, {k: v for k, v in {**ok, **OAUTH, "auth": "oauth"}.items() if k != "client_id"},
           {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ServiceNowPlugin, b)
    assert ServiceNowPlugin.api == 1 and set(ServiceNowPlugin.secrets) == {"password", "client_secret"}


def test_state_map():
    assert parse_state_map(["2 = in_progress", "problem:104 = in_progress"]) == {"*": {"2"}, "problem": {"104"}}
    with pytest.raises(ValueError):
        parse_state_map(["x:y = in_progress"])


# ---- tickets ----------------------------------------------------------------------------------------------------

async def test_tickets_priority_state_and_privacy(snow):
    snap = await poll(plugin(), snow, queues=QUEUES)
    k = by_key(snap)
    a = k["ticket/INC0010001"]
    assert a.severity is Severity.CRIT and a.labels["priority"] == "p1"
    assert a.title == "INC0010001" and "outage" not in repr(snap).lower()
    b = k["ticket/INC0010002"]  # p2, assigned, state 2 In Progress
    assert b.severity is Severity.WARN and b.upstream_ack and b.labels["state"] == "in_progress"
    assert k["ticket/INC0010003"].severity is Severity.INFO
    assert k["ticket/INC0010004"].labels["priority"] == "none"
    assert "Dev One" not in repr(snap) and "SECRET-BODY-TEXT" not in repr(snap)
    f = snap.facts
    assert f["incidents_open"] == 4 and f["incidents_p1"] == 1 and f["incidents_p2"] == 1
    assert f["incidents_unassigned"] == 3 and f["queues_failed"] == 0
    # one count request and one list request per queue
    assert [(kd, t) for kd, t, _ in snow.queries] == [("stats", "incident"), ("table", "incident")]


async def test_request_parameters_and_active_and_order(snow):
    await poll(plugin(), snow, queues=QUEUES)
    stats, lst = snow.queries[0][2], snow.queries[1][2]
    assert lst["sysparm_query"] == "active=true^assignment_group.name=Network^ORDERBYpriority^ORDERBYopened_at"
    assert stats["sysparm_query"] == "active=true^assignment_group.name=Network"
    assert stats["sysparm_count"] == "true" and stats["sysparm_group_by"] == "priority"
    assert lst["sysparm_limit"] == "25" and lst["sysparm_exclude_reference_link"] == "true"
    assert lst["sysparm_no_count"] == "true"
    await poll(plugin(), snow, queues=["a | | active=false^priority=1^ORDERBYDESCnumber"])
    assert snow.queries[-1][2]["sysparm_query"] == "active=false^priority=1^ORDERBYDESCnumber"
    await poll(plugin(), snow, queues=["a | | priority=1^NQactive=false^state=6^NQpriority=2"])
    assert snow.queries[-1][2]["sysparm_query"] == ("active=true^priority=1^NQactive=false^state=6^NQactive=true^"
                                                    "priority=2^ORDERBYpriority^ORDERBYopened_at")


async def test_tables_and_keys(snow):
    snap = await poll(plugin(), snow, queues=["changes | table=change_request | type=normal"])
    t = by_key(snap)["ticket/CHG0030001"]
    assert t.upstream_ack and t.labels["state"] == "in_progress"  # state -1 Implement
    assert snow.queries[0][1] == "change_request"
    snap = await poll(plugin(), snow, queues=["changes | table=change_request | type=normal"],
                      state_map=["change_request:-1 = in_progress"])
    assert snap.facts["changes_open"] == 1


async def test_titles_assignee_and_fields_requested(snow):
    snap = await poll(plugin(), snow, queues=QUEUES, show="titles", show_assignee=True)
    t = by_key(snap)["ticket/INC0010002"]
    assert t.title == "INC0010002 Slow page" and t.labels["assignee"] == "Dev One"
    assert "short_description" in snow.queries[-1][2]["sysparm_fields"]
    await poll(plugin(), snow, queues=QUEUES)
    fields = snow.queries[-1][2]["sysparm_fields"]
    assert "short_description" not in fields
    for never in ("description", "work_notes", "comments", "caller_id", "assigned_to.name"):
        assert never not in fields.split(",")
    assert snow.queries[-1][2]["sysparm_display_value"] == "false"  # no display value of the assignee either
    snap = await poll(plugin(), snow, queues=["a | show=counts | x=1"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"]


async def test_count_only_makes_no_list_request(snow):
    snap = await poll(plugin(), snow, queues=["a | count_only=yes | x=1"])
    assert snap.facts["a_open"] == 4 and [kd for kd, _, _ in snow.queries] == ["stats"]


async def test_truncation(snow):
    snow.tables["incident"] = [ticket(n, f"INC{n:07d}", ts(n + 10), "4") for n in range(1, 31)]
    snap = await poll(plugin(), snow, queues=["big | max=5 warn=20 | x=1"])
    assert snap.facts["big_open"] == 30 and snap.facts["big_truncated"] == 1 and snap.facts["big_more"] == 25
    assert len([i for i in snap.items if i.key.startswith("ticket/")]) == 5
    assert by_key(snap)["queue/big"].severity is Severity.WARN


# ---- SLA --------------------------------------------------------------------------------------------------------

def sla_row(n: int, stage="in_progress", breached="false", end_in=3600):
    return {"task": sid(n), "stage": stage, "has_breached": breached,
            "planned_end_time": datetime.fromtimestamp(NOW + end_in, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")}


async def test_sla_breached_risk_paused_and_clears(snow):
    snow.slas = [sla_row(1, breached="true"), sla_row(2, end_in=600), sla_row(3, stage="paused", end_in=60),
                 sla_row(2, end_in=99999), sla_row(4, end_in=-30)]
    p = plugin()
    c, s = creds(snow)
    h = Harness(p, {"url": snow.url, **c, "queues": QUEUES, "sla": True}, s, interval=60.0)
    try:
        first = await p.poll(h.ctx)
        snow.slas = []
        later = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    k = by_key(first)
    assert k["ticket/INC0010001"].labels["sla"] == "breached"
    b = k["ticket/INC0010002"]  # assigned + SLA at risk: still flashes
    assert b.labels["sla"] == "risk" and not b.upstream_ack and "SLA at risk" in b.detail
    assert "sla" not in k["ticket/INC0010003"].labels  # paused: no countdown
    assert k["ticket/INC0010004"].labels["sla"] == "breached"  # planned end in the past
    assert first.facts["sla_breached"] == 2 and first.facts["sla_risk"] == 1
    assert later.facts["sla_breached"] == 0 and by_key(later)["ticket/INC0010002"].upstream_ack
    sla_q = [q for kd, t, q in snow.queries if t == "task_sla"][0]
    assert sla_q["sysparm_query"] == f"taskIN{sid(1)},{sid(2)},{sid(3)},{sid(4)}^active=true"
    assert sla_q["sysparm_fields"] == "task,stage,has_breached,planned_end_time"


async def test_sla_off_by_default_and_acl(snow):
    await poll(plugin(), snow, queues=QUEUES)
    assert not any(t == "task_sla" for _, t, _ in snow.queries)
    snow.forbidden.add("task_sla")
    snap = await poll(plugin(), snow, queues=QUEUES + ["b | table=change_request | x=1"], sla=True)
    k = by_key(snap)
    assert k["queue/incidents"].severity is Severity.UNKNOWN and "task_sla" in k["queue/incidents"].detail
    assert "ticket/CHG0030001" not in k and snap.facts["queues_failed"] == 2


# ---- failures ---------------------------------------------------------------------------------------------------

async def test_wrong_credentials_is_auth_failed(snow):
    bad = {"password": "WRONG-PASSWORD-VALUE"} if snow.auth == "basic" else {"client_secret": "WRONG-SECRET-VALUE"}
    with pytest.raises(AuthError) as e:
        await poll(plugin(), snow, secrets=bad, queues=QUEUES)
    assert "WRONG-" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), snow, secrets={}, queues=QUEUES)


async def test_forbidden_table_marks_only_that_queue(snow):
    snow.forbidden.add("change_request")
    snap = await poll(plugin(), snow, queues=QUEUES + ["c | table=change_request | x=1"])
    k = by_key(snap)
    assert k["queue/c"].severity is Severity.UNKNOWN
    assert "change_request" in k["queue/c"].detail and "check the ACL" in k["queue/c"].detail
    assert "SECRET-ACL" not in repr(snap) and "queue/incidents" in k and snap.facts["queues_failed"] == 1


async def test_rejected_query_marks_the_queue(snow):
    snow.bad_query = True
    snap = await poll(plugin(), snow, queues=QUEUES)
    assert by_key(snap)["queue/incidents"].severity is Severity.UNKNOWN and "SECRET-QUERY" not in repr(snap)


async def test_oauth_token_is_cached_and_refetched_after_revoke():
    f = FakeServiceNow("oauth")
    populate(f)
    await f.start()
    try:
        p = plugin()
        h = Harness(p, {"url": f.url, **OAUTH, "queues": QUEUES}, OAUTH_SECRETS, interval=60.0)
        try:
            await p.poll(h.ctx)
            await p.poll(h.ctx)
            assert f.token_requests == 1  # kept in memory
            f.revoke = True
            with pytest.raises(AuthError):
                await p.poll(h.ctx)
            f.revoke = False
            await p.poll(h.ctx)
            assert f.token_requests == 2  # a rejected token is dropped
        finally:
            await h.sessions.close()
    finally:
        await f.stop()


async def test_rate_limit_unreachable_and_malformed(snow):
    snow.limited = {"Retry-After": "30"}
    with pytest.raises(ConnectionError, match="rate limited"):
        await poll(plugin(), snow, queues=QUEUES)
    snow.limited = None
    for raw in ("<html>", '{"result": 5}', '{"nope": 1}', '{"result": [{"number": {"value": "bad"}}]}',
                '{"result": [{"stats": {"count": "x"}}]}'):
        snow.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), snow, queues=QUEUES)
    snow.raw = None
    await snow.stop()
    with pytest.raises(Exception):
        await poll(plugin(), snow, queues=QUEUES)
    await snow.start()


async def test_rate_limit_reset_header_and_grace(snow):
    p = plugin()
    t = [1_800_000_000.0]
    p.now = lambda: t[0]
    good = await poll(p, snow, queues=QUEUES)
    snow.limited = {"X-RateLimit-Reset": str(int(t[0] + 90))}
    t[0] += 60
    snap = await poll(p, snow, queues=QUEUES)
    assert snap.facts["rate_limited"] == 1 and [i.key for i in snap.items] == [i.key for i in good.items]
    snow.limited = None
    n = len(snow.queries)
    t[0] += 10
    snap = await poll(p, snow, queues=QUEUES)  # before the reset time: no request
    assert len(snow.queries) == n and snap.facts["rate_limited"] == 1
    t[0] += 30
    snap = await poll(p, snow, queues=QUEUES)
    assert len(snow.queries) > n and "rate_limited" not in snap.facts


async def test_read_only_allow_list_and_secret_leak(snow, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), snow, queues=QUEUES, sla=True)
    p = plugin()
    c, s = creds(snow)
    h = Harness(p, {"url": snow.url, **c, "queues": QUEUES}, s)
    try:
        await p.test(h.ctx)
        for path in ("/api/now/table/incident/" + sid(1), "/api/now/table/Bad-Table", "/api/now/table/a/b",
                     "/api/now/v2/table/incident", "/api/now/attachment", "/api/now/import/x"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, path, {})
    finally:
        await h.sessions.close()
    assert snow.violations == []
    assert {m for m, _ in snow.requests} == ({"GET"} if snow.auth == "basic" else {"GET", "POST"})
    for secret in (PASSWORD, CLIENT_SECRET, "SYNTHETIC-SNOW-ACCESS-TOKEN"):
        assert secret not in repr(snap) and secret not in caplog.text


async def test_test_button_shows_the_count_per_queue(snow):
    p = plugin()
    c, s = creds(snow)
    h = Harness(p, {"url": snow.url, **c, "queues": QUEUES + ["c | table=change_request | x=1"]}, s)
    try:
        msg = await p.test(h.ctx)
        snow.forbidden.add("change_request")
        denied = await p.test(h.ctx)
    finally:
        await h.sessions.close()
    assert "incidents: 4 open" in msg and "c: 1 open" in msg and "SECRET" not in msg
    assert "check the ACL" in denied
    p = plugin()
    h = Harness(p, {"url": snow.url, **c, "queues": QUEUES}, {"password": "nope", "client_secret": "nope"})
    try:
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- widgets ----------------------------------------------------------------------------------------------------

async def test_golden_frames():
    f = FakeServiceNow("basic")
    populate(f)
    await f.start()
    try:
        qs = QUEUES + ['changes | title="Changes" table=change_request oldest=4h | type=normal']
        snap = await poll(plugin(), f, queues=qs, show="titles")
    finally:
        await f.stop()
    v = view_of(snap, now=NOW)
    check_golden("servicenow_tickets", T.TicketsWidget({}), v)
    check_golden("servicenow_queues", T.QueuesWidget({}), v)
    check_golden("servicenow_tiles", T.TilesWidget({}), v)
    check_golden("servicenow_problems", T.widgets()["problems"]({}), v)
