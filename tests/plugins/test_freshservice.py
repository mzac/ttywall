"""freshservice plugin against the fake Freshservice/Freshdesk API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.freshservice import TOKEN, FakeFreshservice, ticket
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.freshservice import FreshservicePlugin

NOW = 1_800_000_000.0
QUEUES = ["support | title=Support warn=5 | status:2 AND group_id:1"]


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plugin() -> FreshservicePlugin:
    p = FreshservicePlugin()
    p.now = lambda: NOW
    return p


async def poll(p, fake, secrets=None, **config):
    h = Harness(p, {"url": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets, interval=120.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def populate(f: FakeFreshservice) -> None:
    f.filters["group_id:1"] = [
        ticket(301, "Slow page", ago(3 * 86400), 3, 5, due=ago(-600)),
        ticket(302, "Core outage Customer-X", ago(7200), 4, due=ago(600)),
        ticket(303, "Waiting on vendor", ago(100), 1, status=3, due=ago(600)),
        ticket(304, "Question", ago(50), 2, due=ago(-7 * 86400))]


@pytest.fixture
async def fresh():
    f = FakeFreshservice()
    populate(f)
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(FreshservicePlugin.config_schema)
    ok = {"id": "f", "type": "freshservice", "url": "https://example.freshservice.com",
          "queues": QUEUES + ['q | | "priority:4"']}
    validate_options(FreshservicePlugin, ok)
    bad = [{k: v for k, v in ok.items() if k != "url"}, {k: v for k, v in ok.items() if k != "queues"},
           {**ok, "queues": ["nopipes"]}, {**ok, "queues": ['a | | tag:"x"']}, {**ok, "product": "other"}, {**ok, "workspace": "x"},
           {**ok, "sla_warn_within": "soon"}, {**ok, "priority_map": ["4 = p9"]}, {**ok, "on_hold_statuses": ["x"]},
           {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(FreshservicePlugin, b)
    assert FreshservicePlugin.api == 1 and set(FreshservicePlugin.secrets) == {"token"}


async def test_priority_states_privacy_and_query_quoting(fresh):
    snap = await poll(plugin(), fresh, queues=QUEUES)
    k = by_key(snap)
    assert k["ticket/302"].severity is Severity.CRIT and k["ticket/302"].labels["priority"] == "p1"
    assert k["ticket/301"].severity is Severity.WARN and k["ticket/301"].upstream_ack
    assert k["ticket/303"].labels["state"] == "on_hold" and k["ticket/304"].labels["priority"] == "p3"
    assert "sla" not in k["ticket/302"].labels and "sla_breached" not in snap.facts  # off unless asked for
    for secret in ("outage", "SECRET-CUSTOMER", "SECRET-BODY-TEXT", "900001"):
        assert secret not in repr(snap)
    assert fresh.queries == ['"status:2 AND group_id:1"'] and fresh.params[0]["per_page"] == "100"
    assert snap.facts["support_open"] == 4 and snap.facts["support_unassigned"] == 3


async def test_due_time_and_titles(fresh):
    snap = await poll(plugin(), fresh, queues=QUEUES, sla=True, show="titles")
    k = by_key(snap)
    assert k["ticket/302"].labels["sla"] == "breached" and k["ticket/301"].labels["sla"] == "risk"
    assert k["ticket/301"].severity is Severity.WARN and not k["ticket/301"].upstream_ack
    assert "sla" not in k["ticket/303"].labels and "sla" not in k["ticket/304"].labels
    assert k["ticket/301"].title == "301 Slow page"
    assert snap.facts["sla_breached"] == 1 and snap.facts["sla_risk"] == 1


async def test_resolved_tickets_have_no_due_time_and_workspace(fresh):
    fresh.filters["group_id:1"] = [ticket(501, "x", ago(9000), status=s, due=ago(600)) | {"id": 500 + s} for s in (2, 4, 5)]
    k = by_key(await poll(plugin(), fresh, queues=QUEUES, sla=True, workspace="all"))
    assert k["ticket/502"].labels["sla"] == "breached"
    assert "sla" not in k["ticket/504"].labels and "sla" not in k["ticket/505"].labels
    await poll(plugin(), fresh, queues=QUEUES, workspace="7")
    await poll(plugin(), fresh, queues=QUEUES)
    await poll(plugin(), fresh, queues=QUEUES, workspace="7", product="freshdesk")
    assert [p.get("workspace_id") for p in fresh.params] == ["0", "7", None, None]


async def test_freshdesk_pages_sorting_cap_and_count_only(fresh):
    fresh.filters["priority:1"] = [ticket(1000 + n, "x", ago(n + 10), 1) for n in range(1, 71)]  # newest first
    cfg = dict(product="freshdesk", queues=["big | max=3 | priority:1"])
    snap = await poll(plugin(), fresh, **cfg)
    assert snap.facts["big_open"] == 70 and snap.facts["big_more"] == 67 and "big_capped" not in snap.facts
    assert [i.key for i in snap.items if i.key.startswith("ticket/")] == ["ticket/1070", "ticket/1069", "ticket/1068"]
    assert len(fresh.requests) == 3 and "per_page" not in fresh.params[0]
    fresh.requests.clear()
    snap = await poll(plugin(), fresh, product="freshdesk", queues=["big | count_only=yes | priority:1"])
    assert snap.facts["big_open"] == 70 and len(fresh.requests) == 1
    fresh.with_total = False  # no total in the answer: the pages are counted, up to the limit
    fresh.filters["priority:2"] = [ticket(2000 + n, "x", ago(n + 10), 2) for n in range(1, 602)]
    snap = await poll(plugin(), fresh, queues=["huge | max=3 | priority:2"])
    assert snap.facts["huge_open"] == 500 and snap.facts["huge_capped"] == 1


async def test_waiting_statuses_follow_the_product(fresh):
    fresh.filters["group_id:1"] = [ticket(401, "x", ago(10), status=6)]
    assert by_key(await poll(plugin(), fresh, queues=QUEUES))["ticket/401"].labels["state"] == "open"
    assert by_key(await poll(plugin(), fresh, queues=QUEUES, product="freshdesk"))["ticket/401"].labels["state"] == "on_hold"
    snap = await poll(plugin(), fresh, queues=QUEUES, on_hold_statuses=["6"])
    assert by_key(snap)["ticket/401"].labels["state"] == "on_hold"


async def test_rejected_query_marks_only_that_queue_and_clearing(fresh):
    fresh.bad.add("BAD")
    p = plugin()
    h = Harness(p, {"url": fresh.url, "queues": QUEUES + ["b | | BAD"]}, {"token": TOKEN})
    try:
        first = by_key(await p.poll(h.ctx))
        fresh.filters["group_id:1"].pop(1)
        later = by_key(await p.poll(h.ctx))
    finally:
        await h.sessions.close()
    assert first["queue/b"].severity is Severity.UNKNOWN
    assert "ticket/302" in first and "ticket/302" not in later


async def test_rate_limit_grace(fresh):
    p = plugin()
    clock = [NOW]
    p.now = lambda: clock[0]
    h = Harness(p, {"url": fresh.url, "queues": QUEUES}, {"token": TOKEN}, interval=120.0)
    try:
        good = await p.poll(h.ctx)
        fresh.limited = "600"
        clock[0] += 120
        held = await p.poll(h.ctx)
        assert held.items == good.items and held.facts["rate_limited"] == 1
        clock[0] += 300
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_failures_wrong_credentials_unreachable_malformed(fresh):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), fresh, secrets={"token": "WRONG-KEY-VALUE"}, queues=QUEUES)
    assert "WRONG-KEY" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), fresh, secrets={}, queues=QUEUES)
    for raw in ({"results": []}, [], {"tickets": [{"id": "x", "created_at": ago(1)}]}, {"tickets": [{"id": 1}]}):
        fresh.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), fresh, queues=QUEUES)
    fresh.raw = None
    await fresh.stop()
    with pytest.raises(Exception):
        await poll(plugin(), fresh, queues=QUEUES)
    await fresh.start()


async def test_read_only_allow_list_secret_leak_and_test_button(fresh, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), fresh, queues=QUEUES)
    p = plugin()
    h = Harness(p, {"url": fresh.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        msg = await p.test(h.ctx)
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/api/v2/tickets/1/reply", {})
        fresh.bad.add("group_id")
        with pytest.raises(ValueError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()
    assert msg == "connected; Freshservice, credentials accepted"
    assert fresh.violations == [] and {m for m, _ in fresh.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text


async def test_golden_frames():
    f = FakeFreshservice()
    populate(f)
    await f.start()
    try:
        snap = await poll(plugin(), f, queues=QUEUES, show="titles", sla=True)
    finally:
        await f.stop()
    v = view_of(snap, now=NOW)
    check_golden("freshservice_tickets", T.TicketsWidget({}), v)
    check_golden("freshservice_queues", T.QueuesWidget({}), v)
    check_golden("freshservice_tiles", T.TilesWidget({}), v)
    check_golden("freshservice_problems", T.widgets()["problems"]({}), v)


@pytest.mark.parametrize("wrapped", [True, False])
async def test_first_response_time(wrapped):
    f = FakeFreshservice()
    f.wrapped = wrapped
    f.filters["group_id:1"] = [
        ticket(1, "a", ago(900), responder=7, fr_due=ago(60)),
        ticket(2, "b", ago(800), fr_due=ago(-1800)),
        ticket(3, "c", ago(700), fr_due=ago(60)),
        ticket(4, "d", ago(600), fr_due=ago(-7 * 86400)),
        ticket(5, "e", ago(500), status=3, fr_due=ago(60))]
    f.answered[3] = ago(120)
    await f.start()
    try:
        off = await poll(plugin(), f, queues=QUEUES, sla=True)
        assert f.looked_up == [] and off.facts["sla_breached"] == 0
        p = plugin()
        snap = await poll(p, f, queues=QUEUES, sla=True, first_response=True)
        first, f.looked_up = sorted(f.looked_up), []
        again = await poll(p, f, queues=QUEUES, sla=True, first_response=True)
    finally:
        await f.stop()
    assert first == [1, 2, 3] and sorted(f.looked_up) == [1, 2]  # an answered ticket is never read again
    for s in (snap, again):
        k = by_key(s)
        assert {n: k[f"ticket/{n}"].labels.get("sla", "") for n in range(1, 6)} == {
            1: "breached", 2: "risk", 3: "", 4: "", 5: ""}
        assert k["ticket/1"].severity is Severity.CRIT and not k["ticket/1"].upstream_ack
        assert s.facts["sla_breached"] == 1 and s.facts["sla_risk"] == 1
    assert "SECRET-BODY-TEXT" not in repr(snap) and f.violations == []


async def test_first_response_lookups_are_capped():
    f = FakeFreshservice()
    f.filters["group_id:1"] = [ticket(n, "x", ago(1000 - n), fr_due=ago(100 - n)) for n in range(1, 26)]
    await f.start()
    try:
        p = plugin()
        one = await poll(p, f, queues=QUEUES, sla=True, first_response=True)
        assert len(f.looked_up) == 20 and one.facts["sla_breached"] == 20
        two = await poll(p, f, queues=QUEUES, sla=True, first_response=True)
    finally:
        await f.stop()
    assert len(f.looked_up) == 40 and set(f.looked_up) == set(range(1, 26)) and two.facts["sla_breached"] == 25


async def test_first_response_lookup_failures_keep_the_ticket_list():
    f = FakeFreshservice()
    f.filters["group_id:1"] = [ticket(n, "x", ago(1000 - n), fr_due=ago(100 - n)) for n in range(1, 26)]
    f.single = {n: 403 if n % 2 else 404 for n in range(1, 21)}
    await f.start()
    try:
        p = plugin()
        one = await poll(p, f, queues=QUEUES, sla=True, first_response=True)
        two = await poll(p, f, queues=QUEUES, sla=True, first_response=True)
        limited = plugin()
        f.single, f.looked_up = {3: 429}, []
        three = await poll(limited, f, queues=QUEUES, sla=True, first_response=True)
    finally:
        await f.stop()
    # tickets the agent may not open are no credential error and do not keep the others from being read
    assert one.facts["sla_breached"] == 0 and two.facts["sla_breached"] == 5
    assert len([i for i in one.items if i.key.startswith("ticket/")]) == 25
    assert f.looked_up == [1, 2, 3] and three.facts["sla_breached"] == 2 and "rate_limited" not in three.facts
