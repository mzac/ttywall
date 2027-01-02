"""gitlab plugin against the fake GitLab API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.gitlab import TOKEN, FakeGitLab, issue, pipeline
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.gitlab import (COUNT_ARGS, GitLabPlugin, graphql_document, graphql_filters, parse_pipelines,
                                    parse_scope)

NOW = 1_800_000_000.0


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plugin() -> GitLabPlugin:
    p = GitLabPlugin()
    p.now = lambda: NOW
    return p


QUEUES = ["incidents | title=Incidents warn=5 | group=example-group&issue_type=incident"]
MRS = "reviews | title=Review kind=pr oldest=4h | group=example-group"


async def poll(p, fake, secrets=None, interval=60.0, **config):
    h = Harness(p, {"url": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets, interval=interval)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def last(fake, start=0):
    """The newest list request after ``start`` (the token-expiry lookup comes last in a poll)."""
    return [p for _, p in fake.requests[start:] if "/personal_access_tokens/" not in p][-1]


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def gl():
    f = FakeGitLab()
    f.items = [
        issue("example-group/app", 42, "Core outage Customer-X", ago(7200), ("prod",), issue_type="incident",
              severity="CRITICAL"),
        issue("example-group/app", 43, "Slow page", ago(3 * 86400), ("priority::2",), assignee="dev-one",
              issue_type="incident", severity="UNKNOWN"),
        issue("example-group/lib", 7, "Typo", ago(100), (), issue_type="incident", severity="LOW"),
        issue("example-group/lib", 8, "A plain bug", ago(50), ("bug",)),
        issue("example-group/app", 17, "Add feature", ago(5 * 3600), (), mr=True),
        issue("example-group/app", 18, "WIP thing", ago(60), (), mr=True, draft=True),
    ]
    f.pipelines["example-group/app"] = [
        pipeline("running", when=ago(30)), pipeline("failed", when=ago(600)), pipeline("success", when=ago(9000))]
    f.pipelines["example-group/lib"] = [pipeline("success", when=ago(900)), pipeline("canceled", ref="dev")]
    await f.start()
    yield f
    await f.stop()


# ---- configuration ----------------------------------------------------------------------------------------------

def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(GitLabPlugin.config_schema)
    ok = {"id": "g", "type": "gitlab", "queues": QUEUES}
    validate_options(GitLabPlugin, ok)
    validate_options(GitLabPlugin, {"id": "g", "type": "gitlab", "pipelines": ["example-group/app"]})
    bad = [{"id": "g", "type": "gitlab"},
           {**ok, "queues": ["nopipes"]},
           {**ok, "queues": ["a | | labels=x"]},  # no scope
           {**ok, "queues": ["a | | group=g&bogus=1"]},  # filter outside the list
           {**ok, "queues": ["a | | group=g&project=g/p"]},
           {**ok, "queues": ["a | | group=../x"]},
           {**ok, "queues": ["a | | group=g&labels=x&labels=y"]},
           {**ok, "queues": ["a | | just text"]},
           {**ok, "queues": ["a | | group=g", "a | | group=g"]},
           {**ok, "pipelines": ["noslash"]},
           {**ok, "pipelines": ["g/p a b"]},
           {**ok, "pipelines": ["../.."]},
           {**ok, "priority_map": ["label = p9"]},
           {**ok, "show": "everything"}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(GitLabPlugin, b)
    assert GitLabPlugin.api == 1 and set(GitLabPlugin.secrets) == {"token"}


def test_parsers():
    assert parse_scope("project=example-group/sub/app&labels=bug,priority::1&assignee_id=None") == (
        "project", "example-group/sub/app", {"labels": "bug,priority::1", "assignee_id": "None"})
    assert parse_pipelines(["g/p", "g/p release/1"]) == [{"project": "g/p", "ref": ""},
                                                        {"project": "g/p", "ref": "release/1"}]
    with pytest.raises(ValueError, match="line 2") as e:
        GitLabPlugin._parse_queues(["a | | group=g", "SECRET-QUERY"])
    assert "SECRET-QUERY" not in str(e.value)


# ---- tickets ----------------------------------------------------------------------------------------------------

async def test_incidents_severity_ack_and_ids_privacy(gl):
    snap = await poll(plugin(), gl, queues=QUEUES)
    k = by_key(snap)
    p1 = k["ticket/example-group/app#42"]
    assert p1.severity is Severity.CRIT and not p1.upstream_ack and p1.labels["priority"] == "p1"
    assert p1.title == "example-group/app#42" and "outage" not in repr(snap).lower()
    p2 = k["ticket/example-group/app#43"]  # the scoped label priority::2 maps to p2
    assert p2.severity is Severity.WARN and p2.upstream_ack and p2.labels["state"] == "assigned"
    assert k["ticket/example-group/lib#7"].labels["priority"] == "p4"  # incident severity LOW
    assert "ticket/example-group/lib#8" not in k  # not an incident
    assert "dev-one" not in repr(snap) and "SECRET-BODY-TEXT" not in repr(snap) and "reporter-one" not in repr(snap)
    q = k["queue/incidents"]
    assert q.detail == "3 open, 1 P1, 2 unassigned"
    f = snap.facts
    assert (f["incidents_open"], f["incidents_p1"], f["incidents_p2"], f["incidents_unassigned"]) == (3, 1, 1, 2)
    assert f["open"] == 3 and f["queues"] == 1 and f["queues_failed"] == 0 and f["incidents_truncated"] == 0
    assert f["incidents_oldest_age"] == 7200
    assert "assignee" not in p2.labels


async def test_request_shape_labels_and_project_scope(gl):
    await poll(plugin(), gl, queues=["a | | project=example-group/lib&labels=bug"])
    path = last(gl)
    assert path.startswith("/api/v4/projects/example-group%2Flib/issues?") and "labels=bug" in path
    assert "state=opened" in path and "scope=all" in path
    snap = await poll(plugin(), gl, queues=["a | | project=example-group/lib&labels=bug"])
    assert [i.key for i in snap.items if i.key.startswith("ticket/")] == ["ticket/example-group/lib#8"]


async def test_titles_and_assignee(gl):
    snap = await poll(plugin(), gl, queues=QUEUES, show="titles", show_assignee=True)
    p2 = by_key(snap)["ticket/example-group/app#43"]
    assert p2.title == "example-group/app#43 Slow page" and p2.labels["assignee"] == "dev-one"
    assert "SECRET-BODY-TEXT" not in repr(snap)
    snap = await poll(plugin(), gl, queues=["i | show=counts | group=example-group"], show="titles")
    assert [i.key for i in snap.items] == ["queue/i"]


def _local_day(offset_days: int) -> str:
    """The server's local date ``offset_days`` from NOW (due dates are local days)."""
    return datetime.fromtimestamp(NOW + offset_days * 86400).strftime("%Y-%m-%d")


def test_due_state():
    from ttywall.plugins.gitlab import due_state
    assert due_state(_local_day(-1), NOW) == "breached"
    assert due_state(_local_day(0), NOW) == "risk"
    assert due_state(_local_day(1), NOW) == ""
    assert due_state(None, NOW) == "" and due_state("soon", NOW) == "" and due_state(20260101, NOW) == ""


async def test_in_progress_labels_and_due_date_as_sla(gl):
    gl.items[3]["labels"] = ["bug", "Workflow::In Progress"]  # lib#8, unassigned
    gl.items[3]["due_date"] = _local_day(-2)
    gl.items[2]["due_date"] = _local_day(0)  # lib#7, LOW incident
    q = ["all | | group=example-group"]
    snap = await poll(plugin(), gl, queues=q)  # both options off: nothing changes
    k = by_key(snap)
    assert k["ticket/example-group/lib#8"].labels["state"] == "open" and "sla" not in k["ticket/example-group/lib#8"].labels
    assert not k["ticket/example-group/lib#8"].upstream_ack
    snap = await poll(plugin(), gl, queues=q, in_progress_labels=["workflow::in progress"], due_date_as_sla=True)
    k = by_key(snap)
    b = k["ticket/example-group/lib#8"]
    assert b.labels["state"] == "in_progress" and b.labels["assigned"] == "no"
    assert b.labels["sla"] == "breached" and b.severity is Severity.CRIT
    assert not b.upstream_ack  # a breached service level still flashes, in progress or not
    assert "in progress" in b.detail and "SLA breached" in b.detail
    r = k["ticket/example-group/lib#7"]
    assert r.labels["sla"] == "risk" and r.severity is Severity.WARN
    snap = await poll(plugin(), gl, queues=q, in_progress_labels=["workflow::in progress"])
    b = by_key(snap)["ticket/example-group/lib#8"]
    assert b.upstream_ack and b.severity is Severity.INFO  # in progress counts as acknowledged
    snap = await poll(plugin(), gl, queues=q, in_progress_labels=["workflow::in progress"], acked_when="never",
                      due_date_as_sla=True, severity={"sla_breached": "warn"})
    b = by_key(snap)["ticket/example-group/lib#8"]
    assert not b.upstream_ack and b.severity is Severity.WARN


async def test_merge_requests_drafts_left_out(gl):
    snap = await poll(plugin(), gl, queues=[MRS])
    k = by_key(snap)
    assert "pr/example-group/app!17" in k and "pr/example-group/app!18" not in k
    assert "wip=no" in last(gl) and "/merge_requests" in last(gl)
    assert k["queue/reviews"].severity is Severity.WARN  # 5 h old, oldest=4h
    n = len(gl.requests)
    snap = await poll(plugin(), gl, queues=["r | kind=pr | group=example-group&wip=yes"])
    assert "wip=no" not in last(gl, n)


async def test_total_header_truncation_and_fallbacks(gl):
    gl.totals["issues"] = 120
    snap = await poll(plugin(), gl, queues=["a | max=2 warn=100 | group=example-group"])
    assert snap.facts["a_open"] == 120 and snap.facts["a_truncated"] == 1 and snap.facts["a_more"] == 118
    assert by_key(snap)["queue/a"].severity is Severity.WARN
    gl.totals.clear()
    gl.no_total = True  # X-Total is absent above 10,000 rows: issues use the statistics endpoint
    gl.statistics_opened = 12345
    gl.graphql = "off"
    snap = await poll(plugin(), gl, queues=["a | max=2 | group=example-group"])
    assert snap.facts["a_open"] == 12345 and any("issues_statistics" in p for _, p in gl.requests)
    # the statistics endpoint does not know issue_type: its count would be of every issue
    n = len(gl.requests)
    snap = await poll(plugin(), gl, queues=["a | max=2 | group=example-group&issue_type=incident"])
    assert snap.facts["a_open"] == 2 and not any("issues_statistics" in p for _, p in gl.requests[n:])
    gl.graphql = "on"
    snap = await poll(plugin(), gl, queues=["a | max=50 | group=example-group"])  # fewer rows than asked: exact
    assert snap.facts["a_open"] == 4


async def test_count_only_requests_one_row(gl):
    snap = await poll(plugin(), gl, queues=["a | count_only=yes | group=example-group"])
    assert "per_page=1" in last(gl) and [i.key for i in snap.items] == ["queue/a"]
    assert snap.facts["a_open"] == 4


async def test_unknown_project_names_it_and_others_keep_working(gl):
    gl.hidden.add("example-group/secret")
    snap = await poll(plugin(), gl, queues=["a | | project=example-group/secret", QUEUES[0]])
    k = by_key(snap)
    assert k["queue/a"].severity is Severity.UNKNOWN and "example-group/secret" in k["queue/a"].detail
    assert "queue/incidents" in k and snap.facts["queues_failed"] == 1
    gl.forbidden.add("example-group/lib")
    k = by_key(await poll(plugin(), gl, queues=["b | | project=example-group/lib"]))
    assert "HTTP 403" in k["queue/b"].detail


async def test_refused_filter_value_fails_only_that_queue(gl):
    snap = await poll(plugin(), gl, queues=["a | kind=pr | project=example-group/app&wip=maybe", QUEUES[0]])
    k = by_key(snap)
    assert k["queue/a"].severity is Severity.UNKNOWN and "HTTP 400" in k["queue/a"].detail
    assert "queue/incidents" in k and snap.facts["queues_failed"] == 1


# ---- GraphQL: counts above 10,000 and the incident SLA ------------------------------------------------------------

async def test_counts_above_10000_come_from_graphql(gl):
    gl.no_total = True
    gl.counts = {"issues": 23456, "mergeRequests": 11111}
    snap = await poll(plugin(), gl, queues=[
        "a | max=1 | group=example-group&issue_type=incident&labels=prod&not[labels]=wontfix,later&milestone=None",
        "m | kind=pr max=1 | project=example-group/app&reviewer_username=someone&created_after=2027-01-01",
        "c | count_only=yes | group=example-group"])
    assert (snap.facts["a_open"], snap.facts["m_open"], snap.facts["c_open"]) == (23456, 11111, 23456)
    assert not any("issues_statistics" in p for _, p in gl.requests)
    (doc, var), (mdoc, mvar), _ = gl.queries
    assert "group(fullPath: $path)" in doc and "includeSubgroups: true" in doc and "state: opened" in doc
    assert var == {"path": "example-group", "types": ["INCIDENT"], "labelName": ["prod"],
                   "not": {"labelName": ["wontfix", "later"]}, "milestoneWildcardId": "NONE"}
    assert "project(fullPath: $path)" in mdoc and "includeSubgroups" not in mdoc and "$draft: Boolean" in mdoc
    assert mvar == {"path": "example-group/app", "reviewerUsername": "someone", "draft": False,
                    "createdAfter": "2027-01-01T00:00:00Z"}
    assert "someone" not in mdoc and gl.violations == []


async def test_filter_without_a_graphql_equivalent_gives_no_wrong_count(gl):
    gl.no_total = True
    gl.counts = {"issues": 23456}
    snap = await poll(plugin(), gl, queues=["a | max=1 | group=example-group&severity=high"])
    assert snap.facts["a_open"] == 1 and gl.queries == []
    assert graphql_filters("issues", {"labels": "None"}) is None
    assert graphql_filters("merge_requests", {"wip": "yes", "draft": "false"}) is None
    assert graphql_filters("issues", {"target_branch": "main"}) is None


def test_only_queries_can_be_built():
    for scope in ("group", "project"):
        for what, args in (("sla", []), *((w, list(a)) for w, a in COUNT_ARGS.items())):
            doc = graphql_document(scope, what, args)
            assert doc.startswith("query ttywall") and "mutation" not in doc
    for bad in (("user", "sla", []), ("group", "createIssue", []), ("group", "issues", ["x) { id } mutation"]),
                ("group", "sla", ["labelName"])):
        with pytest.raises(RuntimeError):
            graphql_document(*bad)


def in_hours(hours: float) -> str:
    return datetime.fromtimestamp(NOW + hours * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def test_incident_sla(gl):
    gl.sla = {"example-group/app#42": in_hours(-1), "example-group/app#43": in_hours(0.5)}
    off = await poll(plugin(), gl, queues=QUEUES)
    assert gl.queries == [] and "sla" not in by_key(off)["ticket/example-group/app#42"].labels
    gl.sla_page = 1  # paged until every listed incident is found
    snap = await poll(plugin(), gl, queues=QUEUES, sla=True)
    k = by_key(snap)
    assert k["ticket/example-group/app#42"].labels["sla"] == "breached"
    risk = k["ticket/example-group/app#43"]  # assigned, but a service level at stake still flashes
    assert risk.labels["sla"] == "risk" and risk.severity is Severity.WARN and not risk.upstream_ack
    assert "sla" not in k["ticket/example-group/lib#7"].labels
    assert (snap.facts["sla_breached"], snap.facts["sla_risk"]) == (1, 1)
    assert len(gl.queries) == 3 and gl.violations == []
    later = await poll(plugin(), gl, queues=QUEUES, sla=True, sla_warn_within="5m")
    assert "sla" not in by_key(later)["ticket/example-group/app#43"].labels


async def test_incident_sla_is_kept_over_a_failed_query(gl):
    gl.sla = {"example-group/app#42": in_hours(-1)}
    p = plugin()
    await poll(p, gl, queues=QUEUES, sla=True)
    gl.graphql = "broken"
    snap = await poll(p, gl, queues=QUEUES, sla=True)
    assert by_key(snap)["ticket/example-group/app#42"].labels["sla"] == "breached"


@pytest.mark.parametrize("how", ["off", "ce", "broken"])
async def test_incident_sla_is_quietly_absent(gl, how):
    gl.graphql = how
    p = plugin()
    for _ in range(2):
        snap = await poll(p, gl, queues=QUEUES, sla=True)
        assert by_key(snap)["ticket/example-group/app#42"].severity is Severity.CRIT
        assert "sla" not in by_key(snap)["ticket/example-group/app#42"].labels and snap.facts["sla_breached"] == 0
    assert len(gl.queries) == (1 if how == "ce" else 2)  # a missing field is not asked for again for an hour
    h = Harness(p, {"url": gl.url, "queues": QUEUES, "sla": True}, {"token": TOKEN})
    try:
        assert "incident SLA not available here" in await p.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- pipelines --------------------------------------------------------------------------------------------------

async def test_pipelines_latest_finished(gl):
    snap = await poll(plugin(), gl, pipelines=["example-group/app", "example-group/lib"])
    k = by_key(snap)
    assert k["run/example-group/app/pipeline@main"].severity is Severity.WARN  # the running one hides nothing
    assert k["run/example-group/app/pipeline@main"].labels["result"] == "failed"
    assert k["run/example-group/lib/pipeline@main"].severity is Severity.OK
    assert snap.facts["runs_failed"] == 1 and snap.facts["runs_total"] == 2
    crit = await poll(plugin(), gl, pipelines=["example-group/app"], severity={"ci_failed": "crit"})
    assert by_key(crit)["run/example-group/app/pipeline@main"].severity is Severity.CRIT
    dev = by_key(await poll(plugin(), gl, pipelines=["example-group/lib dev"]))
    assert dev["run/example-group/lib/pipeline@dev"].severity is Severity.INFO
    assert dev["run/example-group/lib/pipeline@dev"].labels["result"] == "cancelled"
    none = by_key(await poll(plugin(), gl, pipelines=["example-group/lib nothere"]))
    assert none["run/example-group/lib/pipeline@nothere"].labels["result"] == "none"
    nope = await poll(plugin(), gl, pipelines=["example-group/missing"])
    assert nope.items[0].severity is Severity.UNKNOWN and "example-group/missing" in nope.items[0].detail


async def test_default_branch_looked_up_once(gl):
    gl.default_branch["example-group/app"] = "trunk"
    gl.pipelines["example-group/app"] = [pipeline("failed", ref="trunk")]
    p = plugin()
    h = Harness(p, {"url": gl.url, "pipelines": ["example-group/app"]}, {"token": TOKEN})
    try:
        a = await p.poll(h.ctx)
        await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert "run/example-group/app/pipeline@trunk" in by_key(a)
    assert [path for _, path in gl.requests].count("/api/v4/projects/example-group%2Fapp") == 1


# ---- failures ---------------------------------------------------------------------------------------------------

async def test_wrong_token_is_auth_failed(gl):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), gl, secrets={"token": "glpat-WRONGWRONG"}, queues=QUEUES)
    assert "glpat-WRONG" not in str(e.value)


async def test_rate_limit_keeps_picture_for_grace_then_raises(gl):
    p = plugin()
    h = Harness(p, {"url": gl.url, "queues": QUEUES}, {"token": TOKEN}, interval=60.0)
    try:
        good = await p.poll(h.ctx)
        gl.limited = True
        kept = await p.poll(h.ctx)
        assert {i.key for i in kept.items} == {i.key for i in good.items} and kept.facts["rate_limited"] == 1
        n = len(gl.requests)
        await p.poll(h.ctx)
        assert len(gl.requests) == n  # waits for Retry-After: no request
        p.now = lambda: NOW + 4 * 60
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_no_picture_yet_when_limited(gl):
    gl.limited = True
    with pytest.raises(ConnectionError, match="rate limited"):
        await poll(plugin(), gl, queues=QUEUES)


async def test_unreachable_and_malformed(gl):
    gl.raw = "<html>"
    with pytest.raises(ValueError):
        await poll(plugin(), gl, queues=["a | | group=g"])
    gl.raw = '{"not": "a list"}'
    with pytest.raises(ValueError, match="unexpected"):
        await poll(plugin(), gl, queues=["a | | group=g"])
    gl.raw = '[{"iid": 1}]'
    with pytest.raises(ValueError, match="unexpected"):
        await poll(plugin(), gl, queues=["a | | group=g"])
    await gl.stop()
    with pytest.raises(Exception):
        await poll(plugin(), gl, queues=QUEUES)
    await gl.start()


async def test_redirect_to_another_host_is_not_followed(gl):
    gl.redirect_to = "http://127.0.0.2:9/steal"
    with pytest.raises(ConnectionError, match="another host"):
        await poll(plugin(), gl, queues=QUEUES)
    assert len(gl.requests) == 1


async def test_same_host_redirect_is_followed(gl):
    gl.redirect_to = gl.url + "/api/v4/groups/example-group/issues?state=opened&per_page=5"
    snap = await poll(plugin(), gl, queues=["a | | group=example-group"])
    assert snap.facts["a_open"] == 4


async def test_token_expiry_item(gl):
    gl.expires_at = "2027-01-20"  # five days after NOW
    p = plugin()
    snap = await poll(p, gl, queues=QUEUES)
    assert by_key(snap)["token/expiry"].severity is Severity.WARN
    gl.expires_at = "2027-06-20"
    assert by_key(await poll(plugin(), gl, queues=QUEUES))["token/expiry"].severity is Severity.OK
    gl.expires_at = None
    assert "token/expiry" not in by_key(await poll(plugin(), gl, queues=QUEUES))


async def test_expiry_is_looked_up_hourly(gl):
    gl.expires_at = "2027-06-20"
    p = plugin()
    h = Harness(p, {"url": gl.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        await p.poll(h.ctx)
        await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert [x for _, x in gl.requests].count("/api/v4/personal_access_tokens/self") == 1


async def test_read_only_allow_list_and_secret_leak(gl, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), gl, queues=QUEUES + [MRS], pipelines=["example-group/app"])
    p = plugin()
    h = Harness(p, {"url": gl.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        await p.test(h.ctx)
        for bad in ("/projects/1/issues/1/notes", "/projects/1/merge_requests/1/merge", "/user", "/projects/1/repository/files"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, bad)  # outside the allow-list: never sent
    finally:
        await h.sessions.close()
    assert gl.violations == [] and {m for m, _ in gl.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text


async def test_test_button(gl):
    p = plugin()
    h = Harness(p, {"url": gl.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        assert await p.test(h.ctx) == "connected; token accepted"
        gl.scopes = ["api"]
        gl.expires_at = "2027-06-20"
        out = await p.test(h.ctx)
        assert "WARNING: scope api" in out and "expires 2027-06-20" in out
    finally:
        await h.sessions.close()
    h = Harness(p, {"url": gl.url, "queues": QUEUES}, {"token": "glpat-BAD"})
    try:
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()
    gl.token = None  # a public instance: Test still reads every queue
    h = Harness(p, {"url": gl.url, "queues": QUEUES}, {})
    try:
        n = len(gl.requests)
        assert "public data only" in await p.test(h.ctx)
        assert len(gl.requests) > n
    finally:
        await h.sessions.close()
    gl.hidden.add("example-group/secret")
    h = Harness(p, {"url": gl.url, "queues": QUEUES + ["s | | project=example-group/secret"],
                    "pipelines": ["example-group/gone"]}, {})
    try:
        with pytest.raises(ValueError, match="s: example-group/secret: not found.*example-group/gone"):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- widgets ----------------------------------------------------------------------------------------------------

async def _view(gl, **config):
    return view_of(await poll(plugin(), gl, **config), now=NOW)


async def test_golden_frames(gl):
    ids = await _view(gl, queues=QUEUES + [MRS], pipelines=["example-group/app", "example-group/lib"])
    titles = await _view(gl, queues=QUEUES, show="titles", show_assignee=True)
    check_golden("gitlab_tickets", T.TicketsWidget({}), ids)
    check_golden("gitlab_tickets_titles", T.TicketsWidget({}), titles)
    check_golden("gitlab_queues", T.QueuesWidget({}), ids)
    check_golden("gitlab_runs", T.RunsWidget({}), ids)
    check_golden("gitlab_problems", T.widgets()["problems"]({}), ids)
    p = plugin()
    h = Harness(p, {"url": gl.url, "queues": QUEUES + [MRS]}, {"token": TOKEN}, interval=60.0)
    try:
        for total in (2, 3, 5, 4, 6, 9, 7, 8):
            gl.totals["issues"] = total
            snap = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    check_golden("gitlab_tiles", T.TilesWidget({}), view_of(snap, now=NOW))
