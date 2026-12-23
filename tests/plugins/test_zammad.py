"""zammad plugin against the fake Zammad API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.zammad import TOKEN, FakeZammad, ticket
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.zammad import ZammadPlugin

NOW = 1_800_000_000.0
QUEUES = ["support | title=Support warn=5 | group.name:Support AND state.name:open"]


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def plugin() -> ZammadPlugin:
    p = ZammadPlugin()
    p.now = lambda: NOW
    return p


async def poll(p, fake, secrets=None, **config):
    h = Harness(p, {"url": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets, interval=60.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def populate(f: FakeZammad) -> None:
    f.searches["group.name:Support"] = [
        ticket(20001, "Core outage Customer-X", ago(7200), "4 very high"),
        ticket(20002, "Slow page", ago(3 * 86400), "3 high", 5),
        ticket(20003, "Typo", ago(100), "1 low"),
        ticket(20004, "Odd priority", ago(50), "weird")]
    f.searches["group.name:Sales"] = [ticket(20010, "Quote", ago(5 * 3600), "2 normal", 5, "Sales")]


@pytest.fixture
async def zammad():
    f = FakeZammad()
    populate(f)
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(ZammadPlugin.config_schema)
    ok = {"id": "z", "type": "zammad", "url": "https://zammad.example.com", "queues": QUEUES}
    validate_options(ZammadPlugin, ok)
    bad = [{k: v for k, v in ok.items() if k != "url"}, {k: v for k, v in ok.items() if k != "queues"},
           {**ok, "queues": ["nopipes"]}, {**ok, "queues": ["a | max=500 | x"]},
           {**ok, "unassigned_after": "soon"}, {**ok, "priority_map": ["x = p9"]}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ZammadPlugin, b)
    assert ZammadPlugin.api == 1 and set(ZammadPlugin.secrets) == {"token"}


async def test_tickets_priority_ack_and_privacy(zammad):
    snap = await poll(plugin(), zammad, queues=QUEUES)
    k = by_key(snap)
    a = k["ticket/20001"]
    assert a.severity is Severity.CRIT and a.labels["priority"] == "p1" and a.title == "20001"
    assert not a.upstream_ack  # owner 1 is Zammad's "nobody"
    b = k["ticket/20002"]
    assert b.severity is Severity.WARN and b.upstream_ack
    assert k["ticket/20003"].severity is Severity.INFO and k["ticket/20004"].labels["priority"] == "none"
    text = repr(snap)
    for secret in ("outage", "SECRET-CUSTOMER", "SECRET-BODY-TEXT", "agent.smith"):
        assert secret not in text
    f = snap.facts
    assert f["support_open"] == 4 and f["support_p1"] == 1 and f["support_p2"] == 1 and f["support_unassigned"] == 3
    assert f["queues_failed"] == 0


async def test_titles_owner_and_priority_map(zammad):
    snap = await poll(plugin(), zammad, queues=QUEUES, show="titles", show_assignee=True, priority_map=["weird = p1"])
    t = by_key(snap)["ticket/20002"]
    assert t.title == "20002 Slow page" and t.labels["assignee"] == "agent.smith"
    assert snap.facts["support_p1"] == 2
    snap = await poll(plugin(), zammad, queues=["a | show=counts | group.name:Support"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"]


async def test_paging_cap_and_count_only(zammad):
    zammad.searches["group.name:Big"] = [ticket(30000 + n, "x", ago(n + 10), "1 low") for n in range(1, 251)]
    snap = await poll(plugin(), zammad, queues=["big | max=5 | group.name:Big"])
    assert snap.facts["big_open"] == 250 and snap.facts["big_more"] == 245 and "big_capped" not in snap.facts
    assert len([i for i in snap.items if i.key.startswith("ticket/")]) == 5
    snap = await poll(plugin(), zammad, queues=["big | count_only=yes | group.name:Big"])
    assert len(snap.items) == 1 and snap.facts["big_open"] == 250
    zammad.searches["group.name:Huge"] = [ticket(40000 + n, "x", ago(n + 10), "1 low") for n in range(1, 701)]
    snap = await poll(plugin(), zammad, queues=["huge | max=3 | group.name:Huge"])
    assert snap.facts["huge_open"] == 500 and snap.facts["huge_capped"] == 1


async def test_rejected_query_marks_only_that_queue(zammad):
    zammad.bad.add("BAD")
    snap = await poll(plugin(), zammad, queues=QUEUES + ["b | | BAD ="])
    k = by_key(snap)
    assert k["queue/b"].severity is Severity.UNKNOWN and "queue/support" in k and snap.facts["queues_failed"] == 1


async def test_ticket_appears_and_clears(zammad):
    p = plugin()
    h = Harness(p, {"url": zammad.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        first = by_key(await p.poll(h.ctx))
        zammad.searches["group.name:Support"].pop(0)
        later = by_key(await p.poll(h.ctx))
    finally:
        await h.sessions.close()
    assert "ticket/20001" in first and "ticket/20001" not in later


async def test_failures_wrong_credentials_unreachable_malformed(zammad):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), zammad, secrets={"token": "WRONG-TOKEN-VALUE"}, queues=QUEUES)
    assert "WRONG-TOKEN" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), zammad, secrets={}, queues=QUEUES)
    for raw in ({"tickets": []}, [{"number": "1"}], [{"number": "x", "created_at": "2027-01-01T00:00:00Z"}]):
        zammad.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), zammad, queues=QUEUES)
    zammad.raw = None
    await zammad.stop()
    with pytest.raises(Exception):
        await poll(plugin(), zammad, queues=QUEUES)
    await zammad.start()


async def test_read_only_allow_list_secret_leak_and_test_button(zammad, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), zammad, queues=QUEUES)
    p = plugin()
    h = Harness(p, {"url": zammad.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        msg = await p.test(h.ctx)
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/api/v1/tickets/1")
    finally:
        await h.sessions.close()
    assert msg.startswith("connected; Zammad") and "SECRET-LOGIN" not in msg
    assert zammad.violations == [] and {m for m, _ in zammad.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text
    h = Harness(p, {"url": zammad.url, "queues": QUEUES}, {"token": "nope"})
    try:
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_golden_frames():
    f = FakeZammad()
    populate(f)
    await f.start()
    try:
        qs = QUEUES + ['sales | title="Sales desk" oldest=4h | group.name:Sales']
        snap = await poll(plugin(), f, queues=qs, show="titles")
    finally:
        await f.stop()
    v = view_of(snap, now=NOW)
    check_golden("zammad_tickets", T.TicketsWidget({}), v)
    check_golden("zammad_queues", T.QueuesWidget({}), v)
    check_golden("zammad_tiles", T.TilesWidget({}), v)
    check_golden("zammad_problems", T.widgets()["problems"]({}), v)


async def test_escalation_time_as_sla():
    f = FakeZammad()
    f.searches["state"] = [
        ticket(1, "a", ago(900), owner_id=7, escalation=ago(60)),
        ticket(2, "b", ago(800), escalation=ago(-1800)),
        ticket(3, "c", ago(700), escalation=ago(-86400)),
        ticket(4, "d", ago(600), escalation=ago(60), state="pending reminder"),
        ticket(5, "e", ago(500), escalation=ago(60), state="closed"),
        ticket(6, "f", ago(400))]
    await f.start()
    try:
        off = await poll(plugin(), f, queues=["s | | state.name:open"])
        snap = await poll(plugin(), f, queues=["s | | state.name:open"], sla=True)
    finally:
        await f.stop()
    assert "sla_breached" not in off.facts and all("sla" not in i.labels for i in off.items)
    k = by_key(snap)
    assert {n: k[f"ticket/{n}"].labels.get("sla", "") for n in range(1, 7)} == {
        1: "breached", 2: "risk", 3: "", 4: "", 5: "", 6: ""}
    assert k["ticket/1"].severity is Severity.CRIT and not k["ticket/1"].upstream_ack  # flashes although owned
    assert k["ticket/2"].severity is Severity.WARN and "SLA at risk" in k["ticket/2"].detail
    assert snap.facts["sla_breached"] == 1 and snap.facts["sla_risk"] == 1
