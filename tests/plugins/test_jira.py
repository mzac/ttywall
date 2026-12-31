"""jira plugin against the fake Jira API, Cloud and Data Center (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.jira import EMAIL, SLA, TOKEN, FakeJira, issue, sla
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.jira import JiraPlugin, match_fields, sla_jql, sla_state, without_order

NOW = 1_800_000_000.0
QUEUES = ["incidents | title=Incidents warn=5 | project = OPS AND statusCategory != Done"]


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")


def plugin() -> JiraPlugin:
    p = JiraPlugin()
    p.now = lambda: NOW
    return p


async def poll(p, fake, secrets=None, **config):
    cfg = {"url": fake.url, "flavour": fake.flavour, **({"email": EMAIL} if fake.flavour == "cloud" else {}),
           **config}
    h = Harness(p, cfg, {"token": TOKEN} if secrets is None else secrets, interval=60.0)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def populate(f: FakeJira) -> None:
    f.searches["project = OPS"] = [
        issue("OPS-42", "Core outage Customer-X", ago(7200), "Highest", **{SLA: sla(breached=True, remaining_ms=-60000)}),
        issue("OPS-43", "Slow page", ago(3 * 86400), "High", "Dev One", **{SLA: sla(remaining_ms=600_000)}),
        issue("OPS-44", "Typo", ago(100), "Low", **{SLA: sla(remaining_ms=9_000_000)}),
        issue("OPS-45", "No priority", ago(50), None)]
    f.searches["project = HELP"] = [issue("HELP-7", "Printer", ago(5 * 3600), "Medium", "Dev Two")]


@pytest.fixture(params=["cloud", "datacenter"])
async def jira(request):
    f = FakeJira(request.param)
    populate(f)
    await f.start()
    yield f
    await f.stop()


# ---- configuration ----------------------------------------------------------------------------------------------

def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(JiraPlugin.config_schema)
    ok = {"id": "j", "type": "jira", "url": "https://example.atlassian.net", "email": EMAIL, "queues": QUEUES}
    validate_options(JiraPlugin, ok)
    validate_options(JiraPlugin, {**{k: v for k, v in ok.items() if k != "email"}, "flavour": "datacenter",
                                  "sla_fields": [SLA]})
    bad = [{k: v for k, v in ok.items() if k != "url"},
           {k: v for k, v in ok.items() if k != "email"},  # Cloud needs the email
           {k: v for k, v in ok.items() if k != "queues"},
           {**ok, "queues": ["nopipes"]}, {**ok, "queues": ["a | max=500 | project = A"]},
           {**ok, "sla_fields": ["10030"]}, {**ok, "sla_fields": ["customfield_x"]}, {**ok, "sla_fields": ["  "]},
           {**ok, "sla_warn_within": "soon"}, {**ok, "priority_map": ["x = p9"]},
           {**ok, "flavour": "server"}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(JiraPlugin, b)
    assert JiraPlugin.api == 1 and set(JiraPlugin.secrets) == {"token"}


def test_sla_state():
    w = 1_800_000
    assert sla_state(sla(breached=True), w) == "breached"
    assert sla_state(sla(remaining_ms=-5), w) == "breached"
    assert sla_state(sla(remaining_ms=600_000), w) == "risk"
    assert sla_state(sla(remaining_ms=600_000, paused=True), w) == ""
    assert sla_state(sla(remaining_ms=9_000_000), w) == ""
    assert sla_state({"completedCycles": [{"breached": True}]}, w) == ""  # finished: history
    assert sla_state(None, w) == "" and sla_state("x", w) == "" and sla_state({"ongoingCycle": 1}, w) == ""


# ---- tickets ----------------------------------------------------------------------------------------------------

async def test_tickets_priority_ack_sla_and_privacy(jira):
    snap = await poll(plugin(), jira, queues=QUEUES, sla_fields=[SLA])
    k = by_key(snap)
    a = k["ticket/OPS-42"]
    assert a.severity is Severity.CRIT and a.labels["priority"] == "p1" and a.labels["sla"] == "breached"
    assert a.title == "OPS-42" and "outage" not in repr(snap).lower()
    b = k["ticket/OPS-43"]  # p2 -> warn; SLA at risk -> warn; assigned but its SLA is at stake: still flashes
    assert b.severity is Severity.WARN and b.labels["sla"] == "risk" and not b.upstream_ack
    assert "SLA at risk" in b.detail
    c = k["ticket/OPS-44"]
    assert c.severity is Severity.INFO and "sla" not in c.labels
    assert k["ticket/OPS-45"].labels["priority"] == "none"
    assert "Dev One" not in repr(snap) and "SECRET-BODY-TEXT" not in repr(snap)
    f = snap.facts
    assert f["incidents_open"] == 4 and f["incidents_p1"] == 1 and f["incidents_p2"] == 1
    assert f["sla_breached"] == 1 and f["sla_risk"] == 1 and f["open"] == 4 and f["queues_failed"] == 0
    assert f["incidents_unassigned"] == 3


async def test_sla_severity_mapping_and_no_sla_fields(jira):
    k = by_key(await poll(plugin(), jira, queues=QUEUES, sla_fields=[SLA],
                          severity={"sla_breached": "warn", "sla_risk": "info", "p1": "info"}))
    assert k["ticket/OPS-42"].severity is Severity.WARN and k["ticket/OPS-43"].severity is Severity.WARN
    snap = await poll(plugin(), jira, queues=QUEUES)  # no SLA field configured: none requested, none judged
    assert "sla" not in by_key(snap)["ticket/OPS-42"].labels and "sla_breached" not in snap.facts
    assert SLA not in jira.fields_seen[-1]


async def test_titles_assignee_and_fields_requested(jira):
    snap = await poll(plugin(), jira, queues=QUEUES, show="titles", show_assignee=True)
    t = by_key(snap)["ticket/OPS-43"]
    assert t.title == "OPS-43 Slow page" and t.labels["assignee"] == "Dev One"
    assert "summary" in jira.fields_seen[-1]
    await poll(plugin(), jira, queues=QUEUES)
    assert "summary" not in jira.fields_seen[-1]  # not requested unless shown
    snap = await poll(plugin(), jira, queues=["a | show=counts | project = OPS"], show="titles")
    assert [i.key for i in snap.items] == ["queue/a"]


async def test_order_by_added_once_and_priority_map(jira):
    await poll(plugin(), jira, queues=QUEUES)
    assert jira.jqls[-1] == "project = OPS AND statusCategory != Done ORDER BY created ASC"
    await poll(plugin(), jira, queues=["a | | project = OPS order by priority DESC"])
    assert jira.jqls[-1] == "project = OPS order by priority DESC"
    snap = await poll(plugin(), jira, queues=QUEUES, priority_map=["low = p1"])
    assert snap.facts["incidents_p1"] == 2  # Highest and (remapped) Low


async def test_queue_counts_truncation_and_count_only(jira):
    jira.searches["project = BIG"] = [issue(f"BIG-{n}", "x", ago(n + 10), "Low") for n in range(1, 251)]
    snap = await poll(plugin(), jira, queues=["big | max=5 warn=100 | project = BIG"])
    assert snap.facts["big_open"] == 250 and snap.facts["big_truncated"] == 1 and snap.facts["big_more"] == 245
    assert len([i for i in snap.items if i.key.startswith("ticket/")]) == 5
    assert by_key(snap)["queue/big"].severity is Severity.WARN
    snap = await poll(plugin(), jira, queues=["big | count_only=yes | project = BIG"])
    assert snap.facts["big_open"] == 250 and len(snap.items) == 1
    jira.searches["project = HUGE"] = [issue(f"HUGE-{n}", "x", ago(n + 10), "Low") for n in range(1, 701)]
    snap = await poll(plugin(), jira, queues=["huge | max=3 | project = HUGE"])
    assert snap.facts["huge_open"] == 700 and "huge_capped" not in snap.facts
    assert ("huge_approximate" in snap.facts) == (jira.flavour == "cloud")
    if jira.flavour == "cloud":  # one search page and one count, without the ORDER BY
        assert jira.counted[-1] == "project = HUGE"
    else:
        assert jira.counted == []


async def test_cloud_without_the_count_endpoint_counts_by_paging(jira):
    jira.no_count = True
    jira.searches["project = HUGE"] = [issue(f"HUGE-{n}", "x", ago(n + 10), "Low") for n in range(1, 701)]
    for line in ("huge | max=3 | project = HUGE", "huge | count_only=yes | project = HUGE"):
        snap = await poll(plugin(), jira, queues=[line])
        if jira.flavour == "cloud":
            assert snap.facts["huge_open"] == 500 and snap.facts["huge_capped"] == 1
        else:
            assert snap.facts["huge_open"] == 700


def test_without_order():
    assert without_order("project = A ORDER BY created") == "project = A"
    assert without_order('summary ~ "order by" AND project = A') == 'summary ~ "order by" AND project = A'


async def test_group_by(jira):
    jira.searches["project = OPS"] = [
        issue("OPS-1", "x", ago(100), "Low", components=[{"name": "Network"}, {"name": "DNS"}],
              issuetype={"name": "Incident"}),
        issue("OPS-2", "x", ago(100), "Low", components=[], issuetype=None)]
    for group_by, want in (("component", ["Network, DNS", "no component"]), ("issuetype", ["Incident", "no type"]),
                           ("project", ["OPS", "OPS"])):
        snap = await poll(plugin(), jira, queues=["q | | project = OPS"], group_by=group_by)
        assert [by_key(snap)[f"ticket/OPS-{n}"].labels["group"] for n in (1, 2)] == want
    assert "components" not in jira.fields_seen[-1]


async def test_token_expiry_item(jira):
    day = lambda n: datetime.fromtimestamp(NOW + n * 86400, timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
    assert "token/expiry" not in by_key(await poll(plugin(), jira, queues=QUEUES))
    for days, sev, text in ((60, Severity.OK, "expires"), (5, Severity.WARN, "expires"), (-3, Severity.WARN, "expired")):
        item = by_key(await poll(plugin(), jira, queues=QUEUES, token_expires=day(days)))["token/expiry"]
        assert item.severity is sev and item.detail.startswith(text)
    item = by_key(await poll(plugin(), jira, queues=QUEUES, token_expires="9999-12-31"))["token/expiry"]
    assert item.severity is Severity.OK
    assert JiraPlugin.check_config({"queues": QUEUES, "email": EMAIL, "token_expires": "2027-13-01"})[0] == ["token_expires"]


async def test_rejected_jql_marks_only_that_queue(jira):
    jira.bad_jql.add("BAD")
    snap = await poll(plugin(), jira, queues=QUEUES + ["b | | BAD ="])
    k = by_key(snap)
    assert k["queue/b"].severity is Severity.UNKNOWN and "SECRET-JQL" not in repr(snap)
    assert "queue/incidents" in k and snap.facts["queues_failed"] == 1


async def test_sla_problem_appears_and_clears(jira):
    p = plugin()
    h = Harness(p, {"url": jira.url, "flavour": jira.flavour, "queues": QUEUES, "sla_fields": [SLA],
                    **({"email": EMAIL} if jira.flavour == "cloud" else {})}, {"token": TOKEN})
    try:
        first = by_key(await p.poll(h.ctx))
        jira.searches["project = OPS"][0]["fields"][SLA] = sla(remaining_ms=9_000_000)  # the SLA is met again
        later = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert first["ticket/OPS-42"].severity is Severity.CRIT
    assert by_key(later)["ticket/OPS-42"].severity is Severity.CRIT  # p1 stays; the SLA part is gone
    assert "sla" not in by_key(later)["ticket/OPS-42"].labels and later.facts["sla_breached"] == 0


# ---- failures ---------------------------------------------------------------------------------------------------

async def test_wrong_token_is_auth_failed(jira):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), jira, secrets={"token": "WRONG-TOKEN-VALUE"}, queues=QUEUES)
    assert "WRONG-TOKEN" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(plugin(), jira, secrets={}, queues=QUEUES)


async def test_rate_limit_unreachable_and_malformed(jira):
    jira.limited = True
    with pytest.raises(ConnectionError, match="rate limited"):
        await poll(plugin(), jira, queues=QUEUES)
    jira.limited = False
    for raw in ("<html>", '{"issues": 5}', '{"issues": [{"key": "OPS-1"}], "total": 1, "isLast": true}',
                '{"total": 1}', '{"issues": [{"key": "bad key", "fields": {"created": "2027-01-01T00:00:00Z"}}], '
                '"total": 1, "isLast": true}'):
        jira.raw = raw
        with pytest.raises(ValueError):
            await poll(plugin(), jira, queues=QUEUES)
    jira.raw = None
    await jira.stop()
    with pytest.raises(Exception):
        await poll(plugin(), jira, queues=QUEUES)
    await jira.start()


async def test_rate_limit_grace_keeps_last_answer_and_waits(jira):
    p = plugin()
    t = [1_000_000.0]
    p.now = lambda: t[0]
    good = await poll(p, jira, queues=QUEUES)
    jira.limited = True
    t[0] += 60
    snap = await poll(p, jira, queues=QUEUES)  # 429 within the grace: the last answer, marked
    assert snap.facts["rate_limited"] == 1 and [i.key for i in snap.items] == [i.key for i in good.items]
    jira.limited = False
    n = len(jira.jqls)
    t[0] += 10  # before Retry-After (30 s): no request at all
    snap = await poll(p, jira, queues=QUEUES)
    assert len(jira.jqls) == n and snap.facts["rate_limited"] == 1
    t[0] += 30  # after Retry-After: asks again
    snap = await poll(p, jira, queues=QUEUES)
    assert len(jira.jqls) > n and "rate_limited" not in snap.facts
    jira.limited = True
    t[0] += 4 * 60  # past the grace: the poll fails
    with pytest.raises(ConnectionError, match="rate limited"):
        await poll(p, jira, queues=QUEUES)


async def test_read_only_allow_list_and_secret_leak(jira, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), jira, queues=QUEUES, sla_fields=[SLA])
    p = plugin()
    cfg = {"url": jira.url, "flavour": jira.flavour, "email": EMAIL, "queues": QUEUES}
    h = Harness(p, cfg, {"token": TOKEN})
    try:
        await p.test(h.ctx)
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/rest/api/3/issue/OPS-1/comment")  # outside the allow-list: never sent
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/rest/api/3/issue")
    finally:
        await h.sessions.close()
    assert jira.violations == [] and {m for m, _ in jira.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text


async def test_test_button(jira):
    p = plugin()
    cfg = {"url": jira.url, "flavour": jira.flavour, "email": EMAIL, "queues": QUEUES}
    h = Harness(p, cfg, {"token": TOKEN})
    try:
        msg = await p.test(h.ctx)
    finally:
        await h.sessions.close()
    assert msg.startswith("connected; Jira ") and "SECRET-ACCOUNT" not in msg
    h = Harness(p, cfg, {"token": "nope"})
    try:
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- widgets ----------------------------------------------------------------------------------------------------

async def test_golden_frames():
    f = FakeJira("cloud")
    populate(f)
    await f.start()
    try:
        qs = QUEUES + ['help | title="Service desk" oldest=4h | project = HELP']
        snap = await poll(plugin(), f, queues=qs, sla_fields=[SLA], show="titles")
    finally:
        await f.stop()
    v = view_of(snap, now=NOW)
    check_golden("jira_tickets", T.TicketsWidget({}), v)
    check_golden("jira_queues", T.QueuesWidget({}), v)
    check_golden("jira_tiles", T.TilesWidget({}), v)
    check_golden("jira_problems", T.widgets()["problems"]({}), v)


async def test_on_hold_and_per_queue_sla(jira):
    jira.searches["project = OPS"][0]["fields"]["status"] = {"name": "Waiting for customer"}
    snap = await poll(plugin(), jira, queues=QUEUES, sla_fields=[SLA], on_hold_statuses=["waiting for Customer"])
    a = by_key(snap)["ticket/OPS-42"]
    assert "sla" not in a.labels and a.upstream_ack
    assert a.labels["state"] == "on_hold" and "on hold" in a.detail and "in progress" not in a.detail
    assert snap.facts["sla_breached"] == 0 and snap.facts["sla_risk"] == 1
    assert snap.facts["incidents_sla_risk"] == 1
    assert "status" in jira.fields_seen[0].split(",")
    # on hold counts as acknowledged even when assignment does not
    snap = await poll(plugin(), jira, queues=QUEUES, sla_fields=[SLA], on_hold_statuses=["Waiting for customer"],
                      acked_when="never")
    assert by_key(snap)["ticket/OPS-42"].upstream_ack


# ---- SLA fields by name, counts by JQL --------------------------------------------------------------------------

def field(fid: str, name: str, custom: str = "com.atlassian.servicedesk:sd-sla-field") -> dict:
    return {"id": fid, "name": name, "custom": True, "schema": {"custom": custom}}


def test_match_fields():
    fields = [field(SLA, "Time to resolution"), field("customfield_10099", "Time to resolution", "x:textfield"),
              field("customfield_10031", "Odd", "x:textfield"), {"id": "customfield_10032", "name": "Bare"}, {"id": "summary", "name": "Summary"}, "junk"]
    assert match_fields(["time to RESOLUTION", "Odd", "Bare", "Summary", "nope"], fields) == {
        "time to RESOLUTION": [SLA], "Bare": ["customfield_10032"]}
    with pytest.raises(ValueError):
        match_fields(["a"], {"values": []})


def test_sla_jql():
    both, breached = sla_jql("project = A OR project = B ORDER BY created", [SLA], 1800, ['Wait "x"'])
    c = "cf[10030]"
    assert breached == (f"(project = A OR project = B) AND (({c} = breached() AND ({c} = running() OR {c} = paused())))"
                        ' AND status not in ("Wait \\"x\\"")')
    assert f'{c} = running() AND {c} <= remaining("30m")' in both and "!=" not in both
    assert sla_jql("order by created", [SLA], 60, [])[1].startswith("((cf[10030]")


async def test_sla_fields_by_name_are_looked_up_once(jira):
    jira.fields = [field(SLA, "Time to resolution")]
    p = plugin()
    t = [NOW]
    p.now = lambda: t[0]
    for _ in range(2):
        snap = await poll(p, jira, queues=QUEUES, sla_fields=["time to resolution", SLA, "Gone"])
    assert jira.field_reads == 1 and snap.facts["sla_breached"] == 1 and snap.facts["sla_fields_missing"] == 1
    assert jira.fields_seen[-1].split(",").count(SLA) == 1 and "resolution" not in jira.fields_seen[-1]
    assert jira.sla_jqls == [] and jira.violations == []  # everything was read: nothing to count
    t[0] += 3601
    await poll(p, jira, queues=QUEUES, sla_fields=["Time to resolution"])
    assert jira.field_reads == 2
    await poll(plugin(), jira, queues=QUEUES, sla_fields=[SLA])
    assert jira.field_reads == 2  # ids need no list


async def test_sla_field_list_refused_leaves_the_sla_out(jira):
    jira.fields = [field(SLA, "Time to resolution")]
    for status in (403, 404, 500):
        jira.no_fields = status
        snap = await poll(plugin(), jira, queues=QUEUES, sla_fields=["Time to resolution"])
        assert "sla_breached" not in snap.facts and "incidents_sla_breached" not in snap.facts
        assert snap.facts["incidents_open"] == 4 and snap.facts["sla_fields_missing"] == 1


async def test_test_button_names_a_missing_sla_field(jira):
    p = plugin()
    cfg = {"url": jira.url, "flavour": jira.flavour, "email": EMAIL, "queues": QUEUES, "sla_fields": ["Gone"]}
    h = Harness(p, cfg, {"token": TOKEN})
    try:
        assert (await p.test(h.ctx)).endswith("SLA field not found: Gone")
    finally:
        await h.sessions.close()


async def test_sla_counted_by_jira_for_a_queue_not_read_in_full(jira):
    jira.sla_counts = (12, 9)
    lines = ["cut | max=1 | project = OPS", "num | count_only=yes | project = OPS", "all | | project = HELP"]
    snap = await poll(plugin(), jira, queues=lines, sla_fields=[SLA])
    for q in ("cut", "num"):
        assert (snap.facts[f"{q}_sla_breached"], snap.facts[f"{q}_sla_risk"]) == (9, 3)
    assert snap.facts["all_sla_breached"] == 0 and len(jira.sla_jqls) == 4  # two each, none for the full queue
    assert jira.violations == []
    jira.sla_counts, jira.sla_jqls = (0, 0), []
    snap = await poll(plugin(), jira, queues=lines[1:2], sla_fields=[SLA])
    assert snap.facts["num_sla_breached"] == 0 and len(jira.sla_jqls) == 1


async def test_sla_count_refused_is_left_out_and_not_repeated(jira):
    p = plugin()
    lines = ["cut | max=1 | project = OPS", "num | count_only=yes | project = OPS"]
    for _ in range(2):
        snap = await poll(p, jira, queues=lines, sla_fields=[SLA])  # sla_counts None: HTTP 400
    assert snap.facts["cut_sla_breached"] == 1  # from the listed issue, as before
    assert "num_sla_breached" not in snap.facts and snap.facts["num_open"] == 4
    assert len(jira.sla_jqls) == 2


async def test_failed_field_list_refresh_keeps_the_known_sla_fields(jira):
    """A breached SLA must not resolve (and flash again later) because the hourly refresh failed."""
    jira.fields = [field(SLA, "Time to resolution")]
    p = plugin()
    t = [NOW]
    p.now = lambda: t[0]
    await poll(p, jira, queues=QUEUES, sla_fields=["Time to resolution"])
    jira.no_fields = 500
    t[0] += 3601
    snap = await poll(p, jira, queues=QUEUES, sla_fields=["Time to resolution"])
    assert jira.field_reads == 2 and snap.facts["sla_breached"] == 1 and "sla_fields_missing" not in snap.facts


@pytest.mark.parametrize("status", [429, 502])
async def test_failed_sla_count_keeps_the_poll_and_the_last_count(jira, status):
    p = plugin()
    t = [NOW]
    p.now = lambda: t[0]
    lines = ["cut | max=1 | project = OPS", "num | count_only=yes | project = OPS"]
    jira.sla_counts = (12, 9)
    await poll(p, jira, queues=lines, sla_fields=[SLA])
    jira.sla_status, jira.sla_jqls = status, []
    snap = await poll(p, jira, queues=lines, sla_fields=[SLA])
    assert "rate_limited" not in snap.facts and snap.facts["num_open"] == 4
    assert snap.facts["cut_sla_breached"] == snap.facts["num_sla_breached"] == 9
    assert len(jira.sla_jqls) == (1 if status == 429 else 2)  # nothing more is asked after a 429
    jira.sla_status = 0
    jira.sla_counts = (5, 5)
    t[0] += 301  # tried again after minutes, not an hour
    snap = await poll(p, jira, queues=lines, sla_fields=[SLA])
    assert snap.facts["num_sla_breached"] == 5


async def test_sla_count_timeout_does_not_fail_the_poll(jira, monkeypatch):
    p = plugin()

    async def slow(ctx, jql):
        raise TimeoutError
    monkeypatch.setattr(p, "_count_query", slow)
    snap = await poll(p, jira, queues=["num | count_only=yes | project = OPS"], sla_fields=[SLA])
    assert snap.facts["num_open"] == 4 and "num_sla_breached" not in snap.facts
