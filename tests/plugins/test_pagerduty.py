"""pagerduty plugin against the fake PagerDuty API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.pagerduty import KEY, FakePagerDuty, incident, oncall
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.pagerduty import (OnCallWidget, PagerDutyPlugin, parse_filter, parse_oncalls, person)
from ttywall.render.term import LINUX

NOW = 1_800_000_000.0


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ahead(seconds: float) -> str:
    return ago(-seconds)


def plugin() -> PagerDutyPlugin:
    p = PagerDutyPlugin()
    p.now = lambda: NOW
    return p


QUEUES = ["prod | title=Production warn=5 | *"]
ONCALLS = ["primary | title=Primary | schedules=PSCH001"]


async def poll(p, fake, secrets=None, interval=60.0, **config):
    h = Harness(p, {"url": fake.url, **config}, {"api_key": KEY} if secrets is None else secrets, interval=interval)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def pd():
    f = FakePagerDuty()
    f.incidents = [
        incident(101, "Checkout down Customer-X", ago(7200), "high"),
        incident(102, "Slow search", ago(3 * 86400), "low", "acknowledged", "Search", "PSVC002", assignee="Jane Doe"),
        incident(103, "Disk 80 percent", ago(100), "low", priority="P2"),
        incident(104, "Resolved earlier", ago(50), "high", "resolved")]
    f.oncalls = [oncall("Alex Example", "PUSR1", "Primary rota", "Platform", 1, ahead(5 * 3600)),
                 oncall("Sam Sample", "PUSR2", "Primary rota", "Platform", 2),
                 oncall("Alex Example", "PUSR1", "Primary rota", "Platform", 1, ahead(5 * 3600)),
                 oncall("Pat Placeholder", "PUSR3", None, "Network", 1, None)]
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(PagerDutyPlugin.config_schema)
    ok = {"id": "p", "type": "pagerduty", "queues": QUEUES}
    validate_options(PagerDutyPlugin, ok)
    validate_options(PagerDutyPlugin, {"id": "p", "type": "pagerduty", "oncalls": ONCALLS})
    bad = [{"id": "p", "type": "pagerduty"}, {**ok, "queues": ["nopipes"]},
           {**ok, "queues": ["a | | bogus=1"]}, {**ok, "queues": ["a | | services=../x"]},
           {**ok, "queues": ["a | | urgency=medium"]}, {**ok, "queues": ["a | | *", "a | | *"]},
           {**ok, "oncalls": ["a | level=0 | *"]}, {**ok, "oncalls": ["a | | services=P1"]},
           {**ok, "names": "nick"}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PagerDutyPlugin, b)
    assert set(PagerDutyPlugin.secrets) == {"api_key"}


def test_parsers_and_privacy():
    assert parse_filter("services=PA,PB urgency=high", {"services": "s[]", "urgency": "u[]"}, "x") == [
        ("s[]", "PA"), ("s[]", "PB"), ("u[]", "high")]
    assert parse_filter("*", {}, "x") == []
    o = parse_oncalls(["a | title=\"Two words\" level=2 | schedules=P1 policies=P2"])[0]
    assert (o.title, o.level, len(o.params)) == ("Two words", 2, 2)
    with pytest.raises(ValueError, match="line 2") as e:
        parse_oncalls(["a | | *", "SECRET-LINE"])
    assert "SECRET-LINE" not in str(e.value)
    assert person("Alex Example", "full") == "Alex Example" and person("Alex Example", "initials") == "A.E."
    assert person("Alex Example", "hidden") == ""


async def test_incidents_severity_ack_and_privacy(pd):
    # problem appears and clears: an incident that is resolved is not requested, so its item disappears
    snap = await poll(plugin(), pd, queues=QUEUES)
    k = by_key(snap)
    assert set(k) == {"ticket/#101", "ticket/#102", "ticket/#103", "queue/prod"}  # resolved never requested
    assert k["ticket/#101"].severity is Severity.CRIT and not k["ticket/#101"].upstream_ack
    assert k["ticket/#102"].severity is Severity.INFO and k["ticket/#102"].upstream_ack
    assert k["ticket/#103"].labels["priority"] == "p2" and k["ticket/#103"].severity is Severity.WARN  # priority wins
    assert k["ticket/#101"].labels["group"] == "Checkout API"
    text = repr(snap)
    for secret in ("Customer-X", "SECRET-DETAILS", "Jane", "secret@example.com"):
        assert secret not in text
    f = snap.facts
    assert (f["prod_open"], f["prod_p1"], f["prod_p2"], f["prod_unassigned"]) == (3, 1, 1, 2) and f["open"] == 3
    assert (f["prod_triggered"], f["prod_acknowledged"], f["prod_high"], f["prod_low"]) == (2, 1, 1, 2)
    assert (f["triggered"], f["acknowledged"], f["high"], f["low"]) == (2, 1, 1, 2)
    # no oncalls lines: /oncalls is never requested
    assert not [p for _, p in pd.requests if p.startswith("/oncalls")]


async def test_titles_assignee_and_names_privacy(pd):
    snap = await poll(plugin(), pd, queues=QUEUES, show="titles", show_assignee=True)
    k = by_key(snap)
    assert k["ticket/#101"].title == "#101 Checkout down Customer-X" and k["ticket/#102"].labels["assignee"] == "Jane Doe"
    snap = await poll(plugin(), pd, queues=QUEUES, show="titles", show_assignee=True, names="initials")
    assert by_key(snap)["ticket/#102"].labels["assignee"] == "J.D." and "Jane" not in repr(snap)
    snap = await poll(plugin(), pd, queues=QUEUES, show_assignee=True, names="hidden")
    assert "assignee" not in by_key(snap)["ticket/#102"].labels
    snap = await poll(plugin(), pd, queues=["a | show=counts | *"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"]


async def test_filters_are_sent(pd):
    snap = await poll(plugin(), pd, queues=["s | | services=PSVC002 urgency=low"])
    assert [i.key for i in snap.items if i.key.startswith("ticket/")] == ["ticket/#102"]
    assert "service_ids%5B%5D=PSVC002" in pd.requests[0][1] or "service_ids[]=PSVC002" in pd.requests[0][1]


async def test_pagination_total_and_truncation(pd):
    pd.incidents = [incident(n, "x", ago(n * 10)) for n in range(1, 251)]
    pd.total = None
    snap = await poll(plugin(), pd, queues=["a | max=150 | *"])
    assert len([i for i in snap.items if i.key.startswith("ticket/")]) == 150
    assert snap.facts["a_open"] == 250 and snap.facts["a_more"] == 100
    pages = [p for _, p in pd.requests if p.startswith("/incidents")]
    assert len(pages) == 2 and "offset=100" in pages[1]
    snap = await poll(plugin(), pd, queues=["c | count_only=yes | *"])
    assert snap.facts["c_open"] == 250 and [i.key for i in snap.items] == ["queue/c"]


async def test_queue_thresholds_and_not_acknowledged_long(pd):
    snap = await poll(plugin(), pd, queues=["a | warn=2 crit=3 | *"])
    assert by_key(snap)["queue/a"].severity is Severity.CRIT
    snap = await poll(plugin(), pd, queues=["a | | *"], unassigned_after="1h",
                      severity={"unassigned_long": "crit"})
    assert by_key(snap)["ticket/#102"].severity is Severity.INFO
    assert by_key(snap)["ticket/#101"].severity is Severity.CRIT


async def test_oncalls(pd):
    snap = await poll(plugin(), pd, oncalls=["primary | title=Primary | *"])
    k = by_key(snap)
    assert set(k) == {"oncall/primary/Primary rota/1/PUSR1", "oncall/primary/Network/1/PUSR3"}  # level 2 left, dedup
    a = k["oncall/primary/Primary rota/1/PUSR1"]
    assert a.labels["person"] == "Alex Example" and a.severity is Severity.OK and float(a.labels["until"]) == NOW + 18000
    assert snap.facts["primary_oncall"] == 2 and snap.facts["oncall_empty"] == 0
    deep = by_key(await poll(plugin(), pd, oncalls=["primary | level=2 | *"]))
    assert "oncall/primary/Primary rota/2/PUSR2" in deep
    hid = await poll(plugin(), pd, oncalls=["primary | | *"], names="initials")
    assert "Alex" not in repr(hid) and by_key(hid)["oncall/primary/Primary rota/1/PUSR1"].labels["person"] == "A.E."
    hid = await poll(plugin(), pd, oncalls=["primary | | *"], names="hidden")
    assert "Alex" not in repr(hid) and "secret@example.com" not in repr(hid)
    assert "PUSR" not in repr(hid)  # nor the user ids
    assert len([i for i in hid.items if i.labels.get("level") == "1"]) == 2
    pd.oncalls = []
    snap = await poll(plugin(), pd, oncalls=["primary | title=Primary | *"])
    assert by_key(snap)["oncall/primary/none"].severity is Severity.WARN and snap.facts["oncall_empty"] == 1
    snap = await poll(plugin(), pd, oncalls=["primary | | *"], severity={"nobody_oncall": "crit"})
    assert by_key(snap)["oncall/primary/none"].severity is Severity.CRIT


async def test_wrong_key_is_auth_failed(pd):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), pd, secrets={"api_key": "WRONGKEY123"}, queues=QUEUES)
    assert "WRONGKEY" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), pd, secrets={}, queues=QUEUES)
    pd.forbidden = True
    with pytest.raises(AuthError, match="403"):
        await poll(plugin(), pd, queues=QUEUES)
    pd.forbidden = False


async def test_rate_limit_keeps_picture_for_grace_then_raises(pd):
    p = plugin()
    h = Harness(p, {"url": pd.url, "queues": QUEUES}, {"api_key": KEY}, interval=60.0)
    try:
        good = await p.poll(h.ctx)
        pd.limited = True
        kept = await p.poll(h.ctx)
        assert {i.key for i in kept.items} == {i.key for i in good.items} and kept.facts["rate_limited"] == 1
        n = len(pd.requests)
        await p.poll(h.ctx)
        assert len(pd.requests) == n  # waits for the reset: no request
        p.now = lambda: NOW + 4 * 60
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_no_picture_yet_malformed_unreachable(pd):
    pd.limited = True
    with pytest.raises(ConnectionError, match="rate limited"):
        await poll(plugin(), pd, queues=QUEUES)
    pd.limited = False
    for raw in ("<html>", '{"incidents": 5}', '{"incidents": [{"incident_number": 1}]}', "[]"):
        pd.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), pd, queues=QUEUES)
    pd.raw = None
    await pd.stop()
    with pytest.raises(Exception):
        await poll(plugin(), pd, queues=QUEUES)
    await pd.start()


async def test_read_only_allow_list_and_secret_leak(pd, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), pd, queues=QUEUES, oncalls=ONCALLS)
    p = plugin()
    h = Harness(p, {"url": pd.url, "queues": QUEUES}, {"api_key": KEY})
    try:
        assert await p.test(h.ctx) == "connected; API key accepted"
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/incidents/P1/notes")
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/users")
    finally:
        await h.sessions.close()
    assert pd.violations == [] and {m for m, _ in pd.requests} == {"GET"}
    assert KEY not in repr(snap) and KEY not in caplog.text


async def _view(pd, **config):
    return view_of(await poll(plugin(), pd, **config), now=NOW)


async def test_golden_frames(pd):
    v = await _view(pd, queues=QUEUES, oncalls=["primary | title=Primary | *"])
    t = await _view(pd, queues=QUEUES, show="titles", show_assignee=True, names="initials")
    check_golden("pagerduty_tickets", T.TicketsWidget({}), v)
    check_golden("pagerduty_tickets_titles", T.TicketsWidget({}), t)
    check_golden("pagerduty_queues", T.QueuesWidget({}), v)
    check_golden("pagerduty_oncall", OnCallWidget({}), v)
    check_golden("pagerduty_problems", T.widgets()["problems"]({}), v)
    p = plugin()
    h = Harness(p, {"url": pd.url, "queues": QUEUES}, {"api_key": KEY}, interval=60.0)
    try:
        full = list(pd.incidents)
        for n in (1, 2, 4, 3, 5, 6):
            pd.incidents = [incident(i, "x", ago(i * 10)) for i in range(1, n + 1)]
            snap = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    pd.incidents = full
    check_golden("pagerduty_tiles", T.TilesWidget({}), view_of(snap, now=NOW))
    pd.oncalls = []
    empty = await _view(pd, oncalls=["primary | title=Primary | *"])
    check_golden("pagerduty_oncall_nobody", OnCallWidget({}), empty)
    assert "no on-call" in render(OnCallWidget({"line": "x"}), v, 40, 8, LINUX)
