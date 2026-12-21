"""jsm_ops plugin against the fake JSM Operations API (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.jsm_ops import CLOUD, EMAIL, TOKEN, FakeJsmOps, alert
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.jsm_ops import JsmOpsPlugin

NOW = 1_800_000_000.0
QUEUES = ["netops | title=NetOps warn=5 | priority: (P1 OR P2) AND responders: netops"]


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def plugin() -> JsmOpsPlugin:
    p = JsmOpsPlugin()
    p.now = lambda: NOW
    return p


async def poll(p, fake, secrets=None, **config):
    cfg = {"cloud_id": CLOUD, "email": EMAIL, "api_url": fake.url, **config}
    h = Harness(p, cfg, {"token": TOKEN} if secrets is None else secrets, interval=30.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def populate(f: FakeJsmOps) -> None:
    f.searches["responders: netops"] = [
        alert("101", "Core router down Customer-X", ago(7200), "P1"),
        alert("102", "Link flapping", ago(3 * 3600), "P2", acknowledged=True),
        alert("103", "Disk warning", ago(600), "P3", snoozed=True),
        alert("104", "Old and closed", ago(9000), "P1", status="closed"),
        alert("105", "No priority", ago(50), "")]


@pytest.fixture
async def ops():
    f = FakeJsmOps()
    populate(f)
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(JsmOpsPlugin.config_schema)
    ok = {"id": "o", "type": "jsm_ops", "cloud_id": CLOUD, "email": EMAIL, "queues": QUEUES}
    validate_options(JsmOpsPlugin, ok)
    bad = [{k: v for k, v in ok.items() if k != "cloud_id"}, {k: v for k, v in ok.items() if k != "email"},
           {k: v for k, v in ok.items() if k != "queues"}, {**ok, "cloud_id": "no/slash"},
           {**ok, "queues": ["nopipes"]}, {**ok, "unacked_after": "soon"}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(JsmOpsPlugin, b)
    assert JsmOpsPlugin.api == 1 and set(JsmOpsPlugin.secrets) == {"token"}


async def test_alerts_priority_ack_privacy_and_closed(ops):
    snap = await poll(plugin(), ops, queues=QUEUES)
    k = by_key(snap)
    a = k["alert/101"]
    assert a.severity is Severity.CRIT and a.labels["priority"] == "p1" and not a.upstream_ack
    assert a.title == "101" and "router" not in repr(snap).lower()
    b = k["alert/102"]  # acknowledged: upstream_ack
    assert b.severity is Severity.WARN and b.upstream_ack
    c = k["alert/103"]  # snoozed counts as acknowledged
    assert c.severity is Severity.INFO and c.upstream_ack
    assert "alert/104" not in k and k["alert/105"].labels["priority"] == "none"
    for secret in ("SECRET-BODY-TEXT", "SECRET-USER-ID", "SECRET-ALIAS", "dev@example.com"):
        assert secret not in repr(snap)
    f = snap.facts
    assert f["netops_open"] == 4 and f["netops_p1"] == 1 and f["netops_p2"] == 1 and f["open"] == 4
    assert f["netops_unassigned"] == 2 and f["queues_failed"] == 0
    # alerts are acknowledged, not assigned
    assert "acknowledged" in b.detail and b.labels["state"] == "acknowledged"
    assert "unacknowledged" in a.detail and a.labels["state"] == "open"
    assert "2 unacknowledged" in k["queue/netops"].detail and "unassigned" not in k["queue/netops"].detail


async def test_titles_status_added_and_acked_never(ops):
    snap = await poll(plugin(), ops, queues=QUEUES, show="titles", acked_when="never")
    t = by_key(snap)["alert/102"]
    assert t.title == "102 Link flapping" and not t.upstream_ack
    assert ops.queries[-1] == "status: open AND (priority: (P1 OR P2) AND responders: netops)"
    await poll(plugin(), ops, queues=["a | | status: acknowledged AND responders: netops"])
    assert ops.queries[-1] == "status: acknowledged AND responders: netops"


async def test_unacked_too_long_and_severity_map(ops):
    k = by_key(await poll(plugin(), ops, queues=QUEUES, unacked_after="1h",
                          severity={"p1": "warn", "unassigned_long": "crit"}))
    assert k["alert/101"].severity is Severity.CRIT  # unacknowledged for 2 h
    assert k["alert/103"].severity is Severity.INFO  # acknowledged (snoozed): not unacknowledged
    snap = await poll(plugin(), ops, queues=QUEUES, severity={"p1": "warn"})
    assert by_key(snap)["alert/101"].severity is Severity.WARN


async def test_paging_first_page_only_and_truncation(ops):
    ops.searches["responders: big"] = [alert(str(n), "x", ago(n + 10), "P4") for n in range(1, 101)]
    ops.has_next = True
    snap = await poll(plugin(), ops, queues=["big | max=5 warn=50 | responders: big"])
    assert snap.facts["big_open"] == 100 and snap.facts["big_capped"] == 1 and snap.facts["big_more"] == 95
    assert len([i for i in snap.items if i.key.startswith("alert/")]) == 5
    assert by_key(snap)["queue/big"].severity is Severity.WARN
    assert set(ops.sizes) == {"100"} and len(ops.requests) == 1  # one request per queue, one page


async def test_rejected_query_marks_only_that_queue(ops):
    ops.bad.add("BAD")
    snap = await poll(plugin(), ops, queues=QUEUES + ["b | | BAD ="])
    k = by_key(snap)
    assert k["queue/b"].severity is Severity.UNKNOWN and "SECRET-QUERY" not in repr(snap)
    assert "queue/netops" in k and snap.facts["queues_failed"] == 1


async def test_alert_appears_and_clears(ops):
    p = plugin()
    h = Harness(p, {"cloud_id": CLOUD, "email": EMAIL, "api_url": ops.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        first = by_key(await p.poll(h.ctx))
        ops.searches["responders: netops"].pop(0)  # closed upstream: no longer listed
        later = by_key(await p.poll(h.ctx))
    finally:
        await h.sessions.close()
    assert "alert/101" in first and "alert/101" not in later


async def test_wrong_token_is_auth_failed(ops):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), ops, secrets={"token": "WRONG-TOKEN-VALUE"}, queues=QUEUES)
    assert "WRONG-TOKEN" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), ops, secrets={}, queues=QUEUES)


async def test_rate_limit_unreachable_and_malformed(ops):
    ops.limited = True
    with pytest.raises(ConnectionError, match="rate limited"):
        await poll(plugin(), ops, queues=QUEUES)
    ops.limited = False
    for raw in ("<html>", '{"values": 5}', '{"count": 1}', '{"values": [{"tinyId": "1"}]}',
                '{"values": [{"tinyId": "bad id", "createdAt": "2027-01-01T00:00:00Z"}]}'):
        ops.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), ops, queues=QUEUES)
    ops.raw = None
    await ops.stop()
    with pytest.raises(Exception):
        await poll(plugin(), ops, queues=QUEUES)
    await ops.start()


async def test_rate_limit_grace_keeps_last_answer_and_waits(ops):
    p = plugin()
    t = [1_000_000.0]
    p.now = lambda: t[0]
    good = await poll(p, ops, queues=QUEUES)
    ops.limited = True
    t[0] += 30
    snap = await poll(p, ops, queues=QUEUES)
    assert snap.facts["rate_limited"] == 1 and [i.key for i in snap.items] == [i.key for i in good.items]
    ops.limited = False
    n = len(ops.requests)
    t[0] += 10  # before Retry-After: no request
    await poll(p, ops, queues=QUEUES)
    assert len(ops.requests) == n
    t[0] += 30
    snap = await poll(p, ops, queues=QUEUES)
    assert len(ops.requests) > n and "rate_limited" not in snap.facts


async def test_read_only_allow_list_and_secret_leak(ops, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), ops, queues=QUEUES)
    p = plugin()
    h = Harness(p, {"cloud_id": CLOUD, "email": EMAIL, "api_url": ops.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        await p.test(h.ctx)
        for path in ("/v1/alerts/101/acknowledge", "/v1/alerts/101", "/v1/schedules/x/on-calls/override", "/v2/alerts"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, path)  # outside the allow-list: never sent
    finally:
        await h.sessions.close()
    assert ops.violations == [] and {m for m, _ in ops.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text


async def test_test_button(ops):
    p = plugin()
    cfg = {"cloud_id": CLOUD, "email": EMAIL, "api_url": ops.url, "queues": QUEUES}
    h = Harness(p, cfg, {"token": TOKEN})
    try:
        msg = await p.test(h.ctx)
    finally:
        await h.sessions.close()
    assert msg.startswith("connected; Jira Service Management") and "SECRET" not in msg
    h = Harness(p, cfg, {"token": "nope"})
    try:
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_golden_frames():
    f = FakeJsmOps()
    populate(f)
    f.searches["responders: desk"] = [alert("201", "Printer", ago(5 * 3600), "P3")]
    await f.start()
    try:
        qs = QUEUES + ['desk | title="Service desk" oldest=4h | responders: desk']
        snap = await poll(plugin(), f, queues=qs, show="titles")
    finally:
        await f.stop()
    v = view_of(snap, now=NOW)
    check_golden("jsm_ops_tickets", T.TicketsWidget({}), v)
    check_golden("jsm_ops_queues", T.QueuesWidget({}), v)
    check_golden("jsm_ops_tiles", T.TilesWidget({}), v)
    check_golden("jsm_ops_problems", T.widgets()["problems"]({}), v)


async def test_links_next_also_caps_and_is_pr_stays_alerts(ops):
    ops.searches["is:pr"] = [alert("7", "x", ago(60), "P2", acknowledged=True)]
    snap = await poll(plugin(), ops, queues=["q | | is:pr"])
    assert "alert/7" in by_key(snap) and snap.facts["q_oldest_age"] == 0  # acknowledged: not the oldest open
    p = plugin()
    body = {"values": [], "links": {"next": "https://example.com/next"}}
    ops.raw = json.dumps(body)
    assert (await poll(p, ops, queues=["q | | x"])).facts["q_capped"] == 1


def test_kind_option_rejected():
    msg = JsmOpsPlugin.check_config({"queues": ["q | kind=pr | x"]})
    assert msg and "kind" in msg[1]
    assert JsmOpsPlugin.check_config({"queues": ["q | title=\"a kind=b\" | x"]}) is None


async def test_oncall_schedules_counts_and_names_privacy(ops):
    ops.schedules = {"NetOps primary": ["ann@example.com", "bob@example.com"], "Desk": []}
    cfg = {"queues": QUEUES, "schedules": ["NetOps primary", "desk", "Missing"]}
    snap = await poll(plugin(), ops, **cfg)
    it = by_key(snap)
    assert it["oncall/netops_primary"].severity == Severity.OK
    assert it["oncall/netops_primary"].detail == "2 on call"
    assert "ann@example.com" not in repr(snap) and "names" not in it["oncall/netops_primary"].labels
    assert it["oncall/desk"].severity == Severity.WARN and it["oncall/desk"].detail == "nobody on call"
    assert it["oncall/missing"].severity == Severity.UNKNOWN
    assert snap.facts["oncall_netops_primary_count"] == 2 and snap.facts["oncall_desk_count"] == 0
    snap = await poll(plugin(), ops, **cfg, oncall_names=True, severity={"nobody_on_call": "info"})
    it = by_key(snap)
    assert it["oncall/netops_primary"].labels["names"] == "ann@example.com, bob@example.com"
    assert it["oncall/desk"].severity == Severity.INFO
    assert ops.violations == [] and {m for m, _ in ops.requests} == {"GET"}


async def test_group_by_team_and_lookup_cache(ops):
    p = plugin()
    snap = await poll(p, ops, queues=QUEUES, group_by_team=True)
    a = by_key(snap)["alert/101"]
    assert a.labels["group"] == "NetOps" and "NetOps" in a.detail
    assert "SECRET-USER-ID" not in repr(snap)
    snap = await poll(plugin(), ops, queues=QUEUES)
    assert by_key(snap)["alert/101"].labels["group"] == ""


async def test_oncall_golden():
    f = FakeJsmOps()
    populate(f)
    f.schedules = {"NetOps primary": ["ann@example.com"], "Service desk": []}
    await f.start()
    try:
        snap = await poll(plugin(), f, queues=QUEUES, schedules=["NetOps primary", "Service desk"], oncall_names=True)
    finally:
        await f.stop()
    check_golden("jsm_ops_oncall", JsmOpsPlugin.widgets["oncall"]({}), view_of(snap, now=NOW))


async def test_oncall_cache_and_removed_schedule(ops):
    ops.schedules = {"NetOps primary": ["ann@example.com"]}
    p = plugin()
    t = [NOW]
    p.now = lambda: t[0]
    cfg = {"queues": QUEUES, "schedules": ["NetOps primary"]}
    await poll(p, ops, **cfg)
    calls = sum(1 for _, path in ops.requests if "/on-calls" in path)
    t[0] += 30  # inside the on-call cache: no new request
    await poll(p, ops, **cfg)
    assert sum(1 for _, path in ops.requests if "/on-calls" in path) == calls
    del ops.schedules["NetOps primary"]  # removed upstream while the schedule list is still cached
    t[0] += 60
    snap = await poll(p, ops, **cfg)
    assert by_key(snap)["oncall/netops_primary"].severity == Severity.UNKNOWN
    assert p._schedules is not None and p._schedules[0] == 0.0  # the list is read again next time


def test_schedule_names_must_give_distinct_keys():
    msg = JsmOpsPlugin.check_config({"queues": QUEUES, "schedules": ["Net Ops", "net-ops"]})
    assert msg and msg[0] == ["schedules"]
    assert JsmOpsPlugin.check_config({"queues": QUEUES, "schedules": ["Net Ops", "Desk"]}) is None


async def test_forbidden_lists_degrade_only_their_part(ops):
    """An account that may view alerts but not teams or schedules keeps its alerts; only that part is unknown."""
    ops.schedules = {"NetOps primary": ["ann@example.com"]}
    ops.denied = {"/v1/teams", "/v1/schedules"}
    p = plugin()
    t = [NOW]
    p.now = lambda: t[0]
    cfg = {"queues": QUEUES, "schedules": ["NetOps primary"], "group_by_team": True}
    snap = await poll(p, ops, **cfg)
    it = by_key(snap)
    assert it["alert/101"].labels["group"] == "" and snap.facts["teams_denied"] == 1
    assert it["oncall/netops_primary"].severity == Severity.UNKNOWN
    assert it["oncall/netops_primary"].labels["error"] == "no permission"
    lists = sum(1 for _, path in ops.requests if path.endswith(("/v1/teams", "/v1/schedules")))
    t[0] += 30  # the refusal is remembered: not asked again on every poll
    snap = await poll(p, ops, **cfg)
    assert sum(1 for _, path in ops.requests if path.endswith(("/v1/teams", "/v1/schedules"))) == lists
    assert snap.facts["teams_denied"] == 1
    ops.denied = {"/on-calls"}
    t[0] += 700  # after the lookup TTL: the lists are read again, the on-call request is refused
    snap = await poll(p, ops, **cfg)
    it = by_key(snap)
    assert it["alert/101"].labels["group"] == "NetOps" and "teams_denied" not in snap.facts
    assert it["oncall/netops_primary"].severity == Severity.UNKNOWN
    assert "permission" in it["oncall/netops_primary"].detail
    calls = sum(1 for _, path in ops.requests if "/on-calls" in path)
    t[0] += 30  # the refused on-call request is not repeated inside its TTL either
    await poll(p, ops, **cfg)
    assert sum(1 for _, path in ops.requests if "/on-calls" in path) == calls
    ops.denied = set()
    t[0] += 700
    snap = await poll(p, ops, **cfg)
    assert by_key(snap)["oncall/netops_primary"].severity == Severity.OK


async def test_lists_not_offered_keep_the_alerts(ops):
    """A 404 on the team or schedule list (a path this site does not have) degrades only that part."""
    ops.schedules = {"NetOps primary": ["ann@example.com"]}
    ops.missing = {"/v1/teams", "/v1/schedules"}
    snap = await poll(plugin(), ops, queues=QUEUES, schedules=["NetOps primary"], group_by_team=True)
    it = by_key(snap)
    assert it["alert/101"].labels["group"] == "" and snap.facts["teams_denied"] == 1
    assert it["oncall/netops_primary"].severity == Severity.UNKNOWN
    assert "HTTP 404" in it["oncall/netops_primary"].detail
