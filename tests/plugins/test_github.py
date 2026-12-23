"""github plugin against the fake GitHub API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.github import TOKEN, FakeGitHub, issue, run
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.github import GitHubPlugin, parse_actions, parse_expiry

NOW = 1_800_000_000.0


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plugin() -> GitHubPlugin:
    p = GitHubPlugin()
    p.now = lambda: NOW
    return p


QUEUES = ["incidents | title=Incidents warn=5 | is:issue is:open label:incident org:example-org"]


async def poll(p, fake, secrets=None, interval=60.0, **config):
    h = Harness(p, {"url": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets, interval=interval)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def gh():
    f = FakeGitHub()
    f.searches["label:incident"] = [
        issue("example-org/app", 42, "Core outage Customer-X", ago(7200), ("P1", "incident")),
        issue("example-org/app", 43, "Slow page", ago(3 * 86400), ("P2", "incident"), assignee="dev-one"),
        issue("example-org/lib", 7, "Typo", ago(100), ("incident",)),
    ]
    f.searches["review:required"] = [
        issue("example-org/app", 50, "Add feature", ago(5 * 3600), (), pr=True),
        issue("example-org/app", 42, "dup", ago(10), ("P1",), pr=False)]
    f.runs["example-org/app"] = [
        run("ci.yml", "failure", when=ago(600)), run("ci.yml", "success", when=ago(9000)),
        run("deploy.yml", "success", when=ago(7200)), run("nightly.yml", "cancelled", when=ago(80000)),
        run("lint.yml", None, status="in_progress"), run("lint.yml", "success", when=ago(500))]
    await f.start()
    yield f
    await f.stop()


# ---- configuration ----------------------------------------------------------------------------------------------

def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(GitHubPlugin.config_schema)
    ok = {"id": "g", "type": "github", "queues": QUEUES}
    validate_options(GitHubPlugin, ok)
    validate_options(GitHubPlugin, {"id": "g", "type": "github", "actions": ["example-org/app"]})
    bad = [{"id": "g", "type": "github"},
           {**ok, "queues": ["nopipes"]},
           {**ok, "queues": ["a | max=500 | is:issue"]},
           {**ok, "queues": ["a | bogus=1 | is:issue"]},
           {**ok, "queues": ["a | | q", "a | | q"]},
           {**ok, "queues": [f"q{n} | | is:issue" for n in range(21)]},
           {**ok, "actions": ["not a repo"]},
           {**ok, "actions": ["o/r main other"]},
           {**ok, "actions": ["../.."]},
           {**ok, "priority_map": ["label = p9"]},
           {**ok, "unassigned_after": "soon"},
           {**ok, "show": "everything"}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(GitHubPlugin, b)
    assert GitHubPlugin.api == 1 and set(GitHubPlugin.secrets) == {"token"}


def test_parsers():
    q = T.parse_queues(["a | title=\"Two words\" max=10 warn=3 crit=9 oldest=4h | is:pr is:open review:required"])[0]
    assert (q.title, q.max, q.warn, q.crit, q.oldest, q.kind) == ("Two words", 10, 3, 9, 14400, "pr")
    assert parse_actions(["o/r", "o/r dev", "o/r ci.yml", "o/r release/1 ci.yml"]) == [
        {"repo": "o/r", "branch": "", "workflow": ""}, {"repo": "o/r", "branch": "dev", "workflow": ""},
        {"repo": "o/r", "branch": "", "workflow": "ci.yml"},
        {"repo": "o/r", "branch": "release/1", "workflow": "ci.yml"}]
    with pytest.raises(ValueError, match="line 2") as e:
        T.parse_queues(["a | | q", "SECRET-QUERY"])
    assert "SECRET-QUERY" not in str(e.value)


# ---- tickets ----------------------------------------------------------------------------------------------------

async def test_tickets_severity_ack_and_ids_privacy(gh):
    snap = await poll(plugin(), gh, queues=QUEUES)
    k = by_key(snap)
    p1 = k["ticket/example-org/app#42"]
    assert p1.severity is Severity.CRIT and not p1.upstream_ack and p1.labels["priority"] == "p1"
    assert p1.title == "example-org/app#42" and "outage" not in repr(snap).lower()  # ids: no title kept
    p2 = k["ticket/example-org/app#43"]
    assert p2.severity is Severity.WARN and p2.upstream_ack and p2.labels["state"] == "assigned"
    assert k["ticket/example-org/lib#7"].severity is Severity.INFO
    assert "assignee" not in p2.labels and "dev-one" not in repr(snap)
    assert "SECRET-BODY-TEXT" not in repr(snap) and "reporter-one" not in repr(snap)
    q = k["queue/incidents"]
    assert q.severity is Severity.OK and q.detail == "3 open, 1 P1, 2 unassigned"
    f = snap.facts
    assert (f["incidents_open"], f["incidents_p1"], f["incidents_p2"], f["incidents_unassigned"]) == (3, 1, 1, 2)
    assert f["open"] == 3 and f["queues"] == 1 and f["queues_failed"] == 0 and f["rate_remaining"] == 29
    assert f["incidents_oldest_age"] == 7200 and f["incidents_truncated"] == 0


async def test_titles_assignee_and_never_requested_fields(gh):
    snap = await poll(plugin(), gh, queues=QUEUES, show="titles", show_assignee=True)
    p2 = by_key(snap)["ticket/example-org/app#43"]
    assert p2.title == "example-org/app#43 Slow page" and p2.labels["assignee"] == "dev-one"
    assert "SECRET-BODY-TEXT" not in repr(snap)
    # a queue may be stricter than the instance, never looser
    snap = await poll(plugin(), gh, queues=["incidents | show=counts | label:incident"], show="titles")
    assert [i.key for i in snap.items] == ["queue/incidents"]
    snap = await poll(plugin(), gh, queues=["incidents | show=titles | label:incident"], show="ids")
    assert "Slow" not in repr(snap)


async def test_counts_mode_queue_carries_worst_severity(gh):
    snap = await poll(plugin(), gh, queues=["incidents | | label:incident"], show="counts")
    assert by_key(snap)["queue/incidents"].severity is Severity.CRIT and len(snap.items) == 1


async def test_queue_thresholds_oldest_truncation_and_unassigned_long(gh):
    gh.totals["label:incident"] = 120
    snap = await poll(plugin(), gh, queues=["incidents | max=2 warn=100 crit=200 | label:incident"])
    assert by_key(snap)["queue/incidents"].severity is Severity.WARN and snap.facts["incidents_truncated"] == 1
    assert snap.facts["incidents_open"] == 120 and len([i for i in snap.items if i.key.startswith("ticket/")]) == 2
    gh.totals.clear()
    snap = await poll(plugin(), gh, queues=["incidents | oldest=1h | label:incident"])  # oldest unassigned: 2 h
    assert by_key(snap)["queue/incidents"].severity is Severity.WARN
    snap = await poll(plugin(), gh, queues=["incidents | | label:incident"], unassigned_after="1h")
    assert by_key(snap)["ticket/example-org/app#42"].severity is Severity.CRIT
    assert by_key(snap)["ticket/example-org/lib#7"].severity is Severity.INFO  # 100 s old
    snap = await poll(plugin(), gh, queues=["incidents | | label:incident"],
                      priority_map=["incident = p2"], severity={"p2": "crit"})
    assert by_key(snap)["ticket/example-org/lib#7"].severity is Severity.CRIT


async def test_pull_requests_draft_filter_and_dedup(gh):
    snap = await poll(plugin(), gh, queues=["a | | label:incident", "reviews | | is:pr is:open review:required"])
    assert "draft%3Afalse" in " ".join(p for _, p in gh.requests) or "draft:false" in " ".join(p for _, p in gh.requests)
    k = by_key(snap)
    assert "pr/example-org/app#50" in k and k["pr/example-org/app#50"].labels["queue"] == "reviews"
    assert k["ticket/example-org/app#42"].labels["queue"] == "a"  # listed once, under the first queue
    assert sum(1 for i in snap.items if i.key == "ticket/example-org/app#42") == 1
    n = len(gh.requests)
    await poll(plugin(), gh, queues=["reviews | | is:pr is:open draft:true"])
    assert "draft%3Afalse" not in gh.requests[n][1] and "draft:false" not in gh.requests[n][1]


async def test_bad_query_makes_only_that_queue_unknown(gh):
    gh.bad_queries.add("broken")
    snap = await poll(plugin(), gh, queues=["good | | label:incident", "bad | | broken"])
    k = by_key(snap)
    assert k["queue/bad"].severity is Severity.UNKNOWN and k["queue/good"].severity is Severity.OK
    assert snap.facts["queues_failed"] == 1 and snap.facts["good_open"] == 3


async def test_count_only_requests_one_row(gh):
    snap = await poll(plugin(), gh, queues=["a | count_only=yes | label:incident"])
    assert "per_page=1" in gh.requests[-1][1] and [i.key for i in snap.items] == ["queue/a"]
    assert snap.facts["a_open"] == 1 or snap.facts["a_open"] == 3


# ---- Actions ----------------------------------------------------------------------------------------------------

async def test_actions_latest_completed_run_per_workflow(gh):
    snap = await poll(plugin(), gh, actions=["example-org/app"])
    k = by_key(snap)
    assert k["run/example-org/app/ci.yml@main"].severity is Severity.WARN  # the newest failed, an older one passed
    assert k["run/example-org/app/deploy.yml@main"].severity is Severity.OK
    assert k["run/example-org/app/nightly.yml@main"].severity is Severity.INFO
    assert k["run/example-org/app/lint.yml@main"].labels["result"] == "success"  # a run in progress hides nothing
    assert snap.facts["runs_failed"] == 1 and snap.facts["runs_total"] == 4
    only = await poll(plugin(), gh, actions=["example-org/app main deploy.yml"], severity={"ci_failed": "crit"})
    assert [i.key for i in only.items] == ["run/example-org/app/deploy.yml@main"]
    crit = await poll(plugin(), gh, actions=["example-org/app"], severity={"ci_failed": "crit"})
    assert by_key(crit)["run/example-org/app/ci.yml@main"].severity is Severity.CRIT
    nope = await poll(plugin(), gh, actions=["example-org/missing"])
    assert nope.items[0].severity is Severity.UNKNOWN
    info = await poll(plugin(), gh, actions=["example-org/app"], severity={"ci_failed": "info"})
    assert info.facts["runs_failed"] == 1  # a failed run counts whatever severity it maps to
    none = await poll(plugin(), gh, actions=["example-org/app main release.yml"])
    assert [(i.key, i.severity, i.labels["result"]) for i in none.items] == [
        ("run/example-org/app/release.yml@main", Severity.INFO, "none")]


async def test_actions_default_branch_is_looked_up_once(gh):
    gh.default_branch["example-org/app"] = "trunk"
    gh.runs["example-org/app"] = [run("ci.yml", "failure", when=ago(60), branch="trunk"),
                                  run("old.yml", "failure", when=ago(60))]
    p = plugin()
    h = Harness(p, {"url": gh.url, "actions": ["example-org/app", "example-org/app main"]}, {"token": TOKEN})
    try:
        a = await p.poll(h.ctx)
        await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    k = by_key(a)  # every workflow is listed on every line's branch; "none" where it has no run there
    assert k["run/example-org/app/ci.yml@trunk"].labels["result"] == "failure"
    assert k["run/example-org/app/old.yml@main"].labels["result"] == "failure"
    assert k["run/example-org/app/old.yml@trunk"].labels["result"] == "none"
    assert k["run/example-org/app/ci.yml@main"].labels["result"] == "none"
    assert [path for _, path in gh.requests].count("/repos/example-org/app") == 1  # cached across polls
    miss = await poll(plugin(), gh, actions=["example-org/missing"])  # unreadable: falls back to main, one error item
    assert miss.items[0].labels["branch"] == "main" and miss.items[0].severity is Severity.UNKNOWN


async def test_actions_lists_every_workflow(gh):
    gh.extra_workflows["example-org/app"] = [("release.yml", "active"), ("old.yml", "disabled_manually")]
    k = by_key(await poll(plugin(), gh, actions=["example-org/app"]))
    assert k["run/example-org/app/release.yml@main"].labels["result"] == "none"
    assert k["run/example-org/app/release.yml@main"].severity is Severity.INFO
    assert "run/example-org/app/old.yml@main" not in k and "run/example-org/app/ci.yml@main" in k
    only = by_key(await poll(plugin(), gh, actions=["example-org/app main ci.yml"]))
    assert list(only) == ["run/example-org/app/ci.yml@main"]
    gh.no_workflows_list.add("example-org/app")  # the list is refused: the runs alone are used
    k = by_key(await poll(plugin(), gh, actions=["example-org/app"]))
    assert "run/example-org/app/release.yml@main" not in k and "run/example-org/app/ci.yml@main" in k


async def test_default_branch_is_refreshed_hourly(gh):
    gh.default_branch["example-org/app"] = "trunk"
    p = plugin()
    clock = [1_000_000.0]
    p.now = lambda: clock[0]
    h = Harness(p, {"url": gh.url, "actions": ["example-org/app"]}, {"token": TOKEN})
    try:
        assert "run/example-org/app/ci.yml@trunk" in by_key(await p.poll(h.ctx))
        gh.default_branch["example-org/app"] = "main"
        clock[0] += 600
        assert "run/example-org/app/ci.yml@trunk" in by_key(await p.poll(h.ctx))
        clock[0] += 3600
        assert "run/example-org/app/ci.yml@main" in by_key(await p.poll(h.ctx))
    finally:
        await h.sessions.close()


def test_search_budget_at_save_time():
    from ttywall.plugins.base import validate_options as v
    qs = [f"q{n} | | is:issue" for n in range(11)]
    v(GitHubPlugin, {"id": "g", "type": "github", "queues": qs, "interval": "60s"})
    with pytest.raises(jsonschema.ValidationError) as e:
        v(GitHubPlugin, {"id": "g", "type": "github", "queues": qs, "interval": "30s"})
    assert list(e.value.path) == ["queues"] and e.value.validator == "search-budget"
    v(GitHubPlugin, {"id": "g", "type": "github", "queues": qs[:2], "interval": "10s"})
    v(GitHubPlugin, {"id": "g", "type": "github", "queues": qs})  # the default interval (60 s) is used


async def test_history_fact_and_more_fact(gh):
    p = plugin()
    h = Harness(p, {"url": gh.url, "queues": QUEUES + ["c | count_only=yes | is:issue label:incident"]},
                {"token": TOKEN}, interval=60.0)
    try:
        for _ in range(3):
            snap = await p.poll(h.ctx)
        gh.bad_queries.add("org:example-org")  # a failed queue adds no point but keeps its history
        failed = await p.poll(h.ctx)
        gh.bad_queries.clear()
    finally:
        await h.sessions.close()
    assert snap.facts["incidents_history"] == [3, 3, 3] and snap.facts["c_history"] == [3, 3, 3]
    assert failed.facts["incidents_history"] == [3, 3, 3] and failed.facts["c_history"] == [3, 3, 3, 3]
    assert snap.facts["incidents_more"] == 0 and "c_more" not in snap.facts
    gh.totals["label:incident"] = 40
    q = ["incidents | max=2 | is:issue is:open label:incident"]
    snap = await poll(plugin(), gh, queues=q)
    assert snap.facts["incidents_more"] == 38 and snap.facts["incidents_history"] == [40]


async def test_actions_forbidden_for_one_repo_is_not_auth_failed(gh):
    gh.forbidden.add("example-org/secret")
    gh.runs["example-org/secret"] = []
    snap = await poll(plugin(), gh, queues=QUEUES, actions=["example-org/app", "example-org/secret"])
    k = by_key(snap)
    assert k["run/example-org/secret/*@main/error"].severity is Severity.UNKNOWN
    assert "HTTP 403" in k["run/example-org/secret/*@main/error"].detail
    assert k["run/example-org/app/ci.yml@main"].severity is Severity.WARN and "queue/incidents" in k


async def test_actions_etag_304_keeps_the_answer(gh):
    p = plugin()
    a = await poll(p, gh, actions=["example-org/app"])
    h = Harness(p, {"url": gh.url, "actions": ["example-org/app"]}, {"token": TOKEN})
    try:
        b = await p.poll(h.ctx)
        c = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert {i.key for i in b.items} == {i.key for i in a.items} == {i.key for i in c.items}
    assert len([r for r in gh.requests if r[0] == "GET"]) >= 3


# ---- failures ---------------------------------------------------------------------------------------------------

async def test_wrong_token_is_auth_failed(gh):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), gh, secrets={"token": "ghp_WRONGWRONG"}, queues=QUEUES)
    assert "ghp_WRONG" not in str(e.value)


async def test_secondary_limit_keeps_picture_for_grace_then_raises(gh):
    p = plugin()
    h = Harness(p, {"url": gh.url, "queues": QUEUES}, {"token": TOKEN}, interval=60.0)
    try:
        good = await p.poll(h.ctx)
        gh.limited = "secondary"
        kept = await p.poll(h.ctx)  # 403 + retry-after is not an auth failure
        assert {i.key for i in kept.items} == {i.key for i in good.items} and kept.facts["rate_limited"] == 1
        n = len(gh.requests)
        await p.poll(h.ctx)
        assert len(gh.requests) == n  # waits for retry-after: no request
        p.now = lambda: NOW + 4 * 60  # past the grace of 3 intervals
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_primary_limit_and_no_picture_yet(gh):
    gh.limited = "primary"
    with pytest.raises(ConnectionError, match="rate limited"):
        await poll(plugin(), gh, queues=QUEUES)


async def test_unreachable_and_malformed(gh):
    gh.raw = "<html>"
    with pytest.raises(ValueError):
        await poll(plugin(), gh, queues=["a | | label:incident"])
    gh.raw = '{"total_count": 1, "items": [{"number": 1}]}'
    with pytest.raises(ValueError, match="unexpected"):
        await poll(plugin(), gh, queues=["a | | label:incident"])
    gh.raw = '{"items": []}'
    with pytest.raises(ValueError, match="unexpected"):
        await poll(plugin(), gh, queues=["a | | label:incident"])
    await gh.stop()
    with pytest.raises(Exception):
        await poll(plugin(), gh, queues=QUEUES)
    await gh.start()


async def test_budget_refuses_too_many_search_requests(gh):
    qs = [f"q{n} | | label:incident" for n in range(12)]
    with pytest.raises(ValueError, match="search requests"):
        await poll(plugin(), gh, queues=qs, interval=30.0)
    assert gh.requests == []
    with pytest.raises(ValueError, match="search requests"):  # no token: GitHub allows fewer searches
        await poll(plugin(), gh, secrets={}, queues=qs[:9], interval=60.0)


async def test_token_expiry_item(gh):
    gh.expiry = "2027-01-20 10:00:00 UTC"  # five days after NOW
    snap = await poll(plugin(), gh, queues=QUEUES)
    assert by_key(snap)["token/expiry"].severity is Severity.WARN
    gh.expiry = "2027-06-20 10:00:00 UTC"
    assert by_key(await poll(plugin(), gh, queues=QUEUES))["token/expiry"].severity is Severity.OK
    gh.expiry = "2027-01-20 02:00:00 -0800"  # the header with an offset
    assert by_key(await poll(plugin(), gh, queues=QUEUES))["token/expiry"].severity is Severity.WARN
    assert parse_expiry("2027-01-20 02:00:00 -0800") == datetime(2027, 1, 20, 10, 0, tzinfo=timezone.utc)
    assert parse_expiry("2027-01-20T10:00:00Z") == datetime(2027, 1, 20, 10, 0, tzinfo=timezone.utc)
    assert parse_expiry("soon") is None
    gh.expiry = None
    assert "token/expiry" not in by_key(await poll(plugin(), gh, queues=QUEUES))


async def test_read_only_allow_list_and_secret_leak(gh, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), gh, queues=QUEUES, actions=["example-org/app"])
    p = plugin()
    h = Harness(p, {"url": gh.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        await p.test(h.ctx)
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/repos/o/r/issues/1/comments")  # outside the allow-list: never sent
    finally:
        await h.sessions.close()
    assert gh.violations == [] and {m for m, _ in gh.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text


async def test_test_button(gh):
    p = plugin()
    h = Harness(p, {"url": gh.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        assert await p.test(h.ctx) == "connected; token accepted, search limit 29/30 left"
    finally:
        await h.sessions.close()
    gh.token = None
    h = Harness(p, {"url": gh.url, "queues": QUEUES}, {})
    try:
        assert "public data only" in await p.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- widgets ----------------------------------------------------------------------------------------------------

async def _view(gh, **config):
    snap = await poll(plugin(), gh, **config)
    return view_of(snap, now=NOW)


async def test_golden_frames(gh):
    ids = await _view(gh, queues=QUEUES + ["reviews | title=Review oldest=4h | is:pr is:open review:required"],
                      actions=["example-org/app"])
    titles = await _view(gh, queues=QUEUES, show="titles", show_assignee=True)
    check_golden("github_tickets", T.TicketsWidget({}), ids)
    check_golden("github_tickets_titles", T.TicketsWidget({}), titles)
    check_golden("github_queues", T.QueuesWidget({}), ids)
    check_golden("github_runs", T.RunsWidget({}), ids)
    check_golden("github_problems", T.widgets()["problems"]({}), ids)
    # tiles with a history, and tickets with a "+N more" row (the search found 40, two were listed)
    p = plugin()
    cfg = {"url": gh.url, "queues": QUEUES + ["reviews | title=Review oldest=4h | is:pr is:open review:required"]}
    h = Harness(p, cfg, {"token": TOKEN}, interval=60.0)
    try:
        for total in (2, 3, 5, 4, 6, 9, 7, 8):
            gh.totals["label:incident"] = total
            snap = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    check_golden("github_tiles", T.TilesWidget({}), view_of(snap, now=NOW))
    gh.totals["label:incident"] = 40
    more = await _view(gh, queues=["incidents | title=Incidents max=2 | is:issue is:open label:incident"])
    check_golden("github_tickets_more", T.TicketsWidget({}), more)


async def test_history_survives_a_restart(gh):
    saved: list = []
    for total in (2, 3, 5):
        gh.totals["label:incident"] = total
        p = plugin()  # a new instance each time, as after a restart
        h = Harness(p, {"url": gh.url, "queues": QUEUES}, {"token": TOKEN}, interval=60.0)
        h.ctx._state_mem = saved[-1] if saved else None
        try:
            snap = await p.poll(h.ctx)
        finally:
            await h.sessions.close()
        saved.append(h.ctx.load_state())
    assert snap.facts["incidents_history"] == [2, 3, 5]
    assert T.load_history({"a": [1, "x", -1, True, 2], "b": 5, 3: [1]}) == {"a": [1, 2]}


def test_tile_note():
    facts = {"a_unassigned": 3, "a_oldest_age": 4 * 86400, "b_unassigned": 0, "b_oldest_age": 0}
    assert T.tile_note(facts, "a") == "3 unassigned, oldest 4d"
    assert T.tile_note(facts, "b") == "" and T.tile_note({}, "c") == ""


async def test_tile_note_is_opt_in(gh):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    v = await _view(gh, queues=QUEUES)
    assert "oldest" not in render(T.TilesWidget({}), v, 60, 8, LINUX)
    assert "oldest" in render(T.TilesWidget({"note": True}), v, 60, 8, LINUX)


async def test_widgets_options(gh):
    v = await _view(gh, queues=QUEUES, show="titles")
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    out = render(T.TicketsWidget({"only": "unassigned", "max": 1}), v, 80, 8, LINUX)
    assert "app#42" in out and "app#43" not in out
    assert "no tickets" in render(T.TicketsWidget({"queue": "nothere"}), v, 40, 8, LINUX)


def test_check_saved_anonymous_budget():
    """Issue #540: the web save knows which secrets exist; only names are passed."""
    q = {"queues": [f"q{n} | | is:issue" for n in range(10)]}
    none = frozenset()
    assert GitHubPlugin.check_saved(q, has_secrets=none, interval=60.0)[0] == ["queues"]
    assert GitHubPlugin.check_saved(q, has_secrets=frozenset({"token"}), interval=60.0) is None
    assert GitHubPlugin.check_saved({**q, "token_env": "GH_TOKEN"}, has_secrets=none, interval=60.0) is None
    assert GitHubPlugin.check_saved(q, has_secrets=none, interval=120.0) is None  # 5 a minute
    assert GitHubPlugin.check_saved({"queues": "not a list ["}, has_secrets=none, interval=1.0) is None
