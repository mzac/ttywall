"""zendesk plugin against the fake Zendesk API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.zendesk import EMAIL, TOKEN, FakeZendesk, ticket
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.zendesk import ZendeskPlugin

NOW = 1_800_000_000.0
QUEUES = ["support | title=Support warn=5 | status<solved group:Support"]


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plugin(now: float = NOW) -> ZendeskPlugin:
    p = ZendeskPlugin()
    p.now = lambda: now
    return p


async def poll(p, fake, secrets=None, **config):
    h = Harness(p, {"url": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets, interval=60.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def populate(f: FakeZendesk) -> None:
    f.searches["group:Support"] = [
        ticket(20001, "Core outage Customer-X", ago(7200), "urgent"),
        ticket(20002, "Slow page", ago(3 * 86400), "high", 5),
        ticket(20003, "Waiting on vendor", ago(100), "low", None, "pending"),
        ticket(20004, "No priority", ago(50), None)]
    f.views[360001] = [ticket(20010, "Quote", ago(5 * 3600), "normal", 5)]


@pytest.fixture
async def zendesk():
    f = FakeZendesk()
    populate(f)
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(ZendeskPlugin.config_schema)
    ok = {"id": "z", "type": "zendesk", "url": "https://example.zendesk.com", "queues": QUEUES + ["v | | view:360001",
                                                                                             "t | | ticket_type:incident"]}
    validate_options(ZendeskPlugin, ok)
    bad = [{k: v for k, v in ok.items() if k != "url"}, {k: v for k, v in ok.items() if k != "queues"},
           {**ok, "queues": ["nopipes"]}, {**ok, "queues": ["a | | view:abc"]}, {**ok, "queues": ["a | | type:user"]},
           {**ok, "queues": ["a | | status:open -type:organization"]},
           {**ok, "unassigned_after": "soon"}, {**ok, "priority_map": ["x = p9"]}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ZendeskPlugin, b)
    assert ZendeskPlugin.api == 1 and set(ZendeskPlugin.secrets) == {"token"}


async def test_tickets_priority_states_and_privacy(zendesk):
    snap = await poll(plugin(), zendesk, queues=QUEUES)
    k = by_key(snap)
    a = k["ticket/20001"]
    assert a.severity is Severity.CRIT and a.labels["priority"] == "p1" and a.title == "20001" and not a.upstream_ack
    assert k["ticket/20002"].severity is Severity.WARN and k["ticket/20002"].upstream_ack
    assert k["ticket/20003"].labels["state"] == "on_hold" and k["ticket/20003"].upstream_ack
    assert k["ticket/20004"].labels["priority"] == "none"
    for secret in ("outage", "SECRET-CUSTOMER", "SECRET-BODY-TEXT", "900001"):
        assert secret not in repr(snap)
    assert zendesk.queries == ["type:ticket status<solved group:Support"]
    f = snap.facts
    assert f["support_open"] == 4 and f["support_p1"] == 1 and f["support_unassigned"] == 3 and f["queues_failed"] == 0


async def test_titles_counts_count_only_and_view(zendesk):
    snap = await poll(plugin(), zendesk, queues=QUEUES + ["v | | view:360001"], show="titles")
    k = by_key(snap)
    assert k["ticket/20002"].title == "20002 Slow page" and k["ticket/20010"].title == "20010 Quote"
    assert any(p.startswith("/api/v2/views/360001/tickets.json") for _, p in zendesk.requests)
    sorts = ["sort_by=created&" in p for _, p in zendesk.requests]  # a view sorts by column name, not field name
    assert sorts == [False, True] and "sort_by=created_at&" in zendesk.requests[0][1]
    snap = await poll(plugin(), zendesk, queues=["a | show=counts | group:Support"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"]
    snap = await poll(plugin(), zendesk, queues=["a | count_only=yes | group:Support"])
    assert snap.facts["a_open"] == 4 and "per_page=1&" in zendesk.requests[-1][1]


async def test_rejected_query_and_missing_view_mark_only_that_queue(zendesk):
    zendesk.bad.add("BAD")
    snap = await poll(plugin(), zendesk, queues=QUEUES + ["b | | BAD", "c | | view:1"])
    k = by_key(snap)
    assert k["queue/b"].severity is Severity.UNKNOWN and k["queue/c"].severity is Severity.UNKNOWN
    assert "ticket/20001" in k and snap.facts["queues_failed"] == 2


async def test_appears_clears_and_api_token_auth(zendesk):
    p = plugin()
    h = Harness(p, {"url": zendesk.url, "queues": QUEUES, "email": EMAIL}, {"token": TOKEN})
    try:
        first = by_key(await p.poll(h.ctx))
        zendesk.searches["group:Support"].pop(0)
        later = by_key(await p.poll(h.ctx))
    finally:
        await h.sessions.close()
    assert "ticket/20001" in first and "ticket/20001" not in later and set(zendesk.auth) == {"Basic"}


async def test_rate_limit_keeps_the_last_answer_then_fails(zendesk):
    p = plugin()
    clock = [NOW]
    p.now = lambda: clock[0]
    h = Harness(p, {"url": zendesk.url, "queues": QUEUES}, {"token": TOKEN}, interval=60.0)
    try:
        good = await p.poll(h.ctx)
        zendesk.limited = "120"
        clock[0] += 60
        held = await p.poll(h.ctx)
        assert held.items == good.items and held.facts["rate_limited"] == 1
        sent = len(zendesk.requests)
        clock[0] += 60  # inside Retry-After: nothing is asked
        assert (await p.poll(h.ctx)).facts["rate_limited"] == 1 and len(zendesk.requests) == sent
        clock[0] += 120
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.test(h.ctx)
        zendesk.limited = None
        clock[0] += 200
        assert "rate_limited" not in (await p.poll(h.ctx)).facts
    finally:
        await h.sessions.close()


async def test_failures_wrong_credentials_unreachable_malformed(zendesk):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), zendesk, secrets={"token": "WRONG-TOKEN-VALUE"}, queues=QUEUES)
    assert "WRONG-TOKEN" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), zendesk, secrets={}, queues=QUEUES)
    for raw in ({"tickets": []}, [], {"results": [{"id": "x"}], "count": 1}, {"results": [], "count": None}):
        zendesk.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), zendesk, queues=QUEUES)
    zendesk.raw = None
    await zendesk.stop()
    with pytest.raises(Exception):
        await poll(plugin(), zendesk, queues=QUEUES)
    await zendesk.start()


async def test_read_only_allow_list_secret_leak_and_test_button(zendesk, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), zendesk, queues=QUEUES)
    p = plugin()
    h = Harness(p, {"url": zendesk.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        msg = await p.test(h.ctx)
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/api/v2/tickets/1.json")
        zendesk.anonymous = True
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()
    assert msg == "connected; Zendesk, credentials accepted"
    assert zendesk.violations == [] and {m for m, _ in zendesk.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text


async def test_golden_frames():
    f = FakeZendesk()
    populate(f)
    await f.start()
    try:
        qs = QUEUES + ['sales | title="Sales desk" oldest=4h | view:360001']
        snap = await poll(plugin(), f, queues=qs, show="titles")
    finally:
        await f.stop()
    v = view_of(snap, now=NOW)
    check_golden("zendesk_tickets", T.TicketsWidget({}), v)
    check_golden("zendesk_queues", T.QueuesWidget({}), v)
    check_golden("zendesk_tiles", T.TilesWidget({}), v)
    check_golden("zendesk_problems", T.widgets()["problems"]({}), v)


async def test_sla_policies():
    f = FakeZendesk()
    f.searches["group:Support"] = f.views[77] = [
        ticket(1, "a", ago(900), assignee=7, slas=[("first_reply_time", "achieved", ago(60)),
                                                   ("requester_wait_time", "active", ago(60))]),
        ticket(2, "b", ago(800), slas=[("first_reply_time", "active", ago(-1800))]),
        ticket(3, "c", ago(700), slas=[("first_reply_time", "achieved", ago(60)),
                                       ("agent_work_time", "paused", ago(60))]),
        ticket(4, "d", ago(600), status="pending", slas=[("first_reply_time", "active", ago(60))]),
        ticket(5, "e", ago(500), slas=[])]
    await f.start()
    try:
        off = await poll(plugin(), f, queues=["s | | group:Support"])
        searched = await poll(plugin(), f, queues=["s | | group:Support"], sla=True)
        viewed = await poll(plugin(), f, queues=["v | | view:77"], sla=True)
    finally:
        await f.stop()
    assert f.includes == [None, "tickets(slas)", "slas"]
    assert "sla_breached" not in off.facts and all("sla" not in i.labels for i in off.items)
    for snap in (searched, viewed):
        k = by_key(snap)
        assert {n: k[f"ticket/{n}"].labels.get("sla", "") for n in range(1, 6)} == {
            1: "breached", 2: "risk", 3: "", 4: "", 5: ""}
        assert k["ticket/1"].severity is Severity.CRIT and not k["ticket/1"].upstream_ack
        assert snap.facts["sla_breached"] == 1 and snap.facts["sla_risk"] == 1
