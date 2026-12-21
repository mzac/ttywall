"""gitea plugin against the fake Gitea/Forgejo API (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.gitea import TOKEN, FakeGitea, issue, run
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
import ttywall.plugins._tickets as T
from ttywall.plugins.base import validate_options
from ttywall.plugins.gitea import GiteaPlugin, parse_actions, parse_scope

NOW = 1_800_000_000.0


def ago(seconds: float) -> str:
    return datetime.fromtimestamp(NOW - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plugin() -> GiteaPlugin:
    p = GiteaPlugin()
    p.now = lambda: NOW
    return p


QUEUES = ["bugs | title=Bugs warn=5 | owner=example-org&labels=bug"]
PRS = "reviews | title=Review kind=pr oldest=4h | owner=example-org"


async def poll(p, fake, secrets=None, interval=60.0, **config):
    h = Harness(p, {"url": fake.url, **config}, {"token": TOKEN} if secrets is None else secrets, interval=interval)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def gt():
    f = FakeGitea()
    f.items = [
        issue("example-org/app", 42, "Core outage Customer-X", ago(7200), ("bug", "priority/critical")),
        issue("example-org/app", 43, "Slow page", ago(3 * 86400), ("bug", "P2"), assignee="dev-one"),
        issue("example-org/lib", 7, "Typo", ago(100), ("bug",)),
        issue("example-org/lib", 8, "A feature", ago(50), ("enhancement",)),
        issue("example-org/app", 17, "Add feature", ago(5 * 3600), pr=True),
        issue("example-org/app", 18, "WIP thing", ago(60), pr=True, draft=True),
    ]
    f.runs["example-org/app"] = [run(3, "running", when=ago(30)), run(2, "failure", when=ago(600)),
                                 run(1, "success", when=ago(9000))]
    f.runs["example-org/lib"] = [run(5, "success", when=ago(900)), run(4, "cancelled", branch="dev")]
    await f.start()
    yield f
    await f.stop()


# ---- configuration ----------------------------------------------------------------------------------------------

def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(GiteaPlugin.config_schema)
    ok = {"id": "g", "type": "gitea", "url": "https://git.example.com", "queues": QUEUES}
    validate_options(GiteaPlugin, ok)
    validate_options(GiteaPlugin, {**ok, "queues": [], "actions": ["example-org/app"]})
    bad = [{"id": "g", "type": "gitea", "queues": QUEUES},
           {"id": "g", "type": "gitea", "url": "https://git.example.com"},
           {**ok, "queues": ["nopipes"]},
           {**ok, "queues": ["a | | labels=x"]},  # no scope
           {**ok, "queues": ["a | | owner=g&bogus=1"]},
           {**ok, "queues": ["a | | owner=g&repo=g/p"]},
           {**ok, "queues": ["a | | repo=noslash"]},
           {**ok, "queues": ["a | | owner=.."]},
           {**ok, "queues": ["a | | owner=g&labels=x&labels=y"]},
           {**ok, "queues": ["a | max=99 | owner=g"]},
           {**ok, "actions": ["noslash"]}, {**ok, "actions": ["g/p a b"]},
           {**ok, "priority_map": ["label = p9"]}, {**ok, "show": "everything"}, {**ok, "bogus": 1}]
    for b in bad:
        with pytest.raises(jsonschema.ValidationError):
            validate_options(GiteaPlugin, b)
    assert GiteaPlugin.api == 1 and set(GiteaPlugin.secrets) == {"token"}


def test_parsers():
    assert parse_scope("repo=example-org/app&labels=bug,priority/1&assigned_by=dev-one") == (
        "repo", "example-org/app", {"labels": "bug,priority/1", "assigned_by": "dev-one"})
    assert parse_scope("assigned=true&owner=example-org") == ("owner", "example-org", {"assigned": "true"})
    # a filter the endpoint of that scope does not know would be ignored by the server: refused when saved
    for bad in ("repo=example-org/app&assigned=true", "owner=example-org&created_by=dev-one"):
        with pytest.raises(ValueError, match="works only with"):
            parse_scope(bad)
    assert GiteaPlugin.check_config({"url": "https://git.example.com",
                                     "queues": ["a | | repo=example-org/app&review_requested=true"]})[0] == ["queues"]
    assert parse_actions(["g/p", "g/p release/1"]) == [{"repo": "g/p", "branch": ""}, {"repo": "g/p", "branch": "release/1"}]
    with pytest.raises(ValueError, match="line 2") as e:
        GiteaPlugin._parse_queues(["a | | owner=g", "SECRET-QUERY"])
    assert "SECRET-QUERY" not in str(e.value)
    # a non-ASCII name is refused when saved, not by the allow-list at poll time
    with pytest.raises(ValueError, match="owner/repo"):
        parse_scope("repo=exämple/app")
    with pytest.raises(ValueError, match="owner/repo"):
        parse_actions(["exämple/app"])


# ---- tickets ----------------------------------------------------------------------------------------------------

async def test_issues_severity_ack_and_ids_privacy(gt):
    snap = await poll(plugin(), gt, queues=QUEUES)
    k = by_key(snap)
    p1 = k["ticket/example-org/app#42"]
    assert p1.severity is Severity.CRIT and not p1.upstream_ack and p1.labels["priority"] == "p1"
    assert p1.title == "example-org/app#42" and "outage" not in repr(snap).lower()
    p2 = k["ticket/example-org/app#43"]
    assert p2.severity is Severity.WARN and p2.upstream_ack and p2.labels["state"] == "assigned"
    assert "ticket/example-org/lib#7" in k and "ticket/example-org/lib#8" not in k  # label filter
    assert "dev-one" not in repr(snap) and "SECRET-BODY-TEXT" not in repr(snap) and "reporter-one" not in repr(snap)
    assert k["queue/bugs"].detail == "3 open, 1 P1, 2 unassigned"
    f = snap.facts
    assert (f["bugs_open"], f["bugs_p1"], f["bugs_p2"], f["bugs_unassigned"]) == (3, 1, 1, 2)
    assert f["bugs_oldest_age"] == 7200  # sorted oldest first although the server lists the newest first


async def test_request_shape_owner_and_repo_scope(gt):
    await poll(plugin(), gt, queues=["a | | owner=example-org&labels=bug"])
    path = gt.requests[-1][1]
    assert path.startswith("/api/v1/repos/issues/search?") and "owner=example-org" in path
    assert "state=open" in path and "type=issues" in path
    snap = await poll(plugin(), gt, queues=["a | | repo=example-org/lib&labels=bug"])
    assert gt.requests[-1][1].startswith("/api/v1/repos/example-org/lib/issues?")
    assert [i.key for i in snap.items if i.key.startswith("ticket/")] == ["ticket/example-org/lib#7"]


async def test_titles_and_assignee(gt):
    snap = await poll(plugin(), gt, queues=QUEUES, show="titles", show_assignee=True)
    p2 = by_key(snap)["ticket/example-org/app#43"]
    assert p2.title == "example-org/app#43 Slow page" and p2.labels["assignee"] == "dev-one"
    assert "SECRET-BODY-TEXT" not in repr(snap)
    snap = await poll(plugin(), gt, queues=["i | show=counts | owner=example-org"], show="titles")
    assert [i.key for i in snap.items] == ["queue/i"]


async def test_in_progress_labels(gt):
    gt.items[2]["labels"] = [{"name": "bug"}, {"name": "Status/In-Progress"}]
    q = ["all | | owner=example-org"]
    assert not by_key(await poll(plugin(), gt, queues=q))["ticket/example-org/lib#7"].upstream_ack
    b = by_key(await poll(plugin(), gt, queues=q, in_progress_labels=["status/in-progress"]))["ticket/example-org/lib#7"]
    assert b.labels["state"] == "in_progress" and b.upstream_ack


async def test_pull_requests_drafts_left_out(gt):
    snap = await poll(plugin(), gt, queues=[PRS])
    k = by_key(snap)
    assert "pr/example-org/app#17" in k and "pr/example-org/app#18" not in k
    assert "type=pulls" in gt.requests[-1][1]
    assert k["queue/reviews"].severity is Severity.WARN  # 5 h old, oldest=4h


async def test_total_header_and_truncation(gt):
    gt.totals = 120
    snap = await poll(plugin(), gt, queues=["a | max=2 warn=100 | owner=example-org"])
    assert snap.facts["a_open"] == 120 and snap.facts["a_truncated"] == 1 and snap.facts["a_more"] == 118
    assert by_key(snap)["queue/a"].severity is Severity.WARN
    gt.totals = None
    gt.no_total = True
    snap = await poll(plugin(), gt, queues=["a | max=50 | owner=example-org"])
    assert snap.facts["a_open"] == 4


async def test_count_only_requests_one_row(gt):
    snap = await poll(plugin(), gt, queues=["a | count_only=yes | owner=example-org"])
    assert "limit=1" in gt.requests[-1][1] and [i.key for i in snap.items] == ["queue/a"]
    assert snap.facts["a_open"] == 4


async def test_unknown_repo_names_it_and_others_keep_working(gt):
    gt.hidden.add("example-org/secret")
    snap = await poll(plugin(), gt, queues=["a | | repo=example-org/secret", QUEUES[0]])
    k = by_key(snap)
    assert k["queue/a"].severity is Severity.UNKNOWN and "example-org/secret" in k["queue/a"].detail
    assert "queue/bugs" in k and snap.facts["queues_failed"] == 1


async def test_refused_filter_value_fails_only_that_queue(gt, monkeypatch):
    orig = gt.handle

    async def handle(request):
        if request.query.get("labels") == "refuse":
            import aiohttp.web as w
            return w.json_response({"message": "bad"}, status=422)
        return await orig(request)
    monkeypatch.setattr(gt, "handle", handle)
    snap = await poll(plugin(), gt, queues=["a | | owner=example-org&labels=refuse", QUEUES[0]])
    k = by_key(snap)
    assert k["queue/a"].severity is Severity.UNKNOWN and "HTTP 422" in k["queue/a"].detail
    assert "queue/bugs" in k


# ---- Actions ----------------------------------------------------------------------------------------------------

async def test_runs_latest_finished(gt):
    snap = await poll(plugin(), gt, actions=["example-org/app", "example-org/lib"])
    k = by_key(snap)
    assert k["run/example-org/app/actions@main"].severity is Severity.WARN  # the running one hides nothing
    assert k["run/example-org/app/actions@main"].labels["result"] == "failure"
    assert k["run/example-org/lib/actions@main"].severity is Severity.OK
    assert snap.facts["runs_failed"] == 1 and snap.facts["runs_total"] == 2
    crit = await poll(plugin(), gt, actions=["example-org/app"], severity={"ci_failed": "crit"})
    assert by_key(crit)["run/example-org/app/actions@main"].severity is Severity.CRIT
    dev = by_key(await poll(plugin(), gt, actions=["example-org/lib dev"]))
    assert dev["run/example-org/lib/actions@dev"].severity is Severity.INFO
    none = by_key(await poll(plugin(), gt, actions=["example-org/lib nothere"]))
    assert none["run/example-org/lib/actions@nothere"].labels["result"] == "none"
    nope = await poll(plugin(), gt, actions=["example-org/missing"])
    assert nope.items[0].severity is Severity.UNKNOWN and "example-org/missing" in nope.items[0].detail
    assert "SECRET-RUN-TITLE" not in repr(snap)


async def test_tasks_fallback_and_default_branch_once(gt):
    gt.flavour = "tasks"
    gt.default_branch["example-org/app"] = "trunk"
    gt.runs["example-org/app"] = [run(9, "failure", branch="trunk"), run(10, "success", branch="other")]
    p = plugin()
    h = Harness(p, {"url": gt.url, "actions": ["example-org/app"]}, {"token": TOKEN})
    try:
        a = await p.poll(h.ctx)
        await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert by_key(a)["run/example-org/app/actions@trunk"].severity is Severity.WARN  # the other branch is not taken
    assert [x for _, x in gt.requests].count("/api/v1/repos/example-org/app") == 1


async def test_tasks_are_jobs_grouped_per_run(gt):
    gt.flavour = "tasks"
    gt.runs["example-org/app"] = [
        run(20, "success", job="lint", number=7), run(21, "failure", job="test", number=7),  # one job failed
        run(30, "success", job="lint", number=8), run(31, "running", job="test", number=8),  # still running
    ]
    k = by_key(await poll(plugin(), gt, actions=["example-org/app"]))
    assert k["run/example-org/app/actions@main"].labels["result"] == "failure"
    gt.runs["example-org/app"].append(run(22, "success", job="test", number=7))  # the failed job re-run
    k = by_key(await poll(plugin(), gt, actions=["example-org/app"]))
    assert k["run/example-org/app/actions@main"].labels["result"] == "success"
    gt.runs["example-org/app"] = [run(40, "skipped", job="lint", number=9), run(41, "success", job="test", number=9)]
    k = by_key(await poll(plugin(), gt, actions=["example-org/app"]))
    assert k["run/example-org/app/actions@main"].severity is Severity.OK  # a skipped job in a good run


async def test_forgejo_runs_are_filtered_by_branch_here(gt):
    gt.flavour = "forgejo"  # Forgejo 12+: /actions/runs has no branch filter, the branch is "prettyref"
    gt.runs["example-org/app"] = [run(5, "failure", branch="dev"), run(4, "success"), run(3, "failure")]
    k = by_key(await poll(plugin(), gt, actions=["example-org/app", "example-org/app dev"]))
    assert k["run/example-org/app/actions@main"].severity is Severity.OK
    assert k["run/example-org/app/actions@main"].since is not None
    assert k["run/example-org/app/actions@dev"].labels["result"] == "failure"
    assert all("/actions/tasks" not in x for _, x in gt.requests)


async def test_actions_not_available(gt):
    gt.no_actions = True
    snap = await poll(plugin(), gt, actions=["example-org/app"])
    assert snap.items[0].severity is Severity.UNKNOWN and "Actions need" in snap.items[0].detail


# ---- failures ---------------------------------------------------------------------------------------------------

async def test_wrong_token_is_auth_failed(gt):
    with pytest.raises(AuthError) as e:
        await poll(plugin(), gt, secrets={"token": "WRONGWRONGTOKEN"}, queues=QUEUES)
    assert "WRONGWRONG" not in str(e.value)


async def test_rate_limit_keeps_picture_for_grace_then_raises(gt):
    p = plugin()
    h = Harness(p, {"url": gt.url, "queues": QUEUES}, {"token": TOKEN}, interval=60.0)
    try:
        good = await p.poll(h.ctx)
        gt.limited = True
        kept = await p.poll(h.ctx)
        assert {i.key for i in kept.items} == {i.key for i in good.items} and kept.facts["rate_limited"] == 1
        n = len(gt.requests)
        await p.poll(h.ctx)
        assert len(gt.requests) == n
        p.now = lambda: NOW + 4 * 60
        with pytest.raises(ConnectionError, match="rate limited"):
            await p.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_unreachable_and_malformed(gt):
    gt.raw = "<html>"
    with pytest.raises(ValueError):
        await poll(plugin(), gt, queues=["a | | owner=g"])
    gt.raw = '{"not": "a list"}'
    with pytest.raises(ValueError, match="unexpected"):
        await poll(plugin(), gt, queues=["a | | owner=g"])
    gt.raw = '[{"number": 1}]'
    with pytest.raises(ValueError, match="unexpected"):
        await poll(plugin(), gt, queues=["a | | owner=g"])
    gt.raw = "[1]"
    with pytest.raises(ValueError, match="unexpected"):
        await poll(plugin(), gt, queues=["a | | owner=g"])
    await gt.stop()
    with pytest.raises(Exception):
        await poll(plugin(), gt, queues=QUEUES)
    await gt.start()


async def test_redirect_to_another_host_is_not_followed(gt):
    gt.redirect_to = "http://127.0.0.2:9/steal"
    with pytest.raises(ConnectionError, match="another host"):
        await poll(plugin(), gt, queues=QUEUES)
    assert len(gt.requests) == 1


async def test_same_host_redirect_is_followed(gt):
    gt.redirect_to = gt.url + "/api/v1/repos/issues/search?owner=example-org&state=open&type=issues&limit=5"
    snap = await poll(plugin(), gt, queues=["a | | owner=example-org"])
    assert snap.facts["a_open"] == 4


async def test_read_only_allow_list_and_secret_leak(gt, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), gt, queues=QUEUES + [PRS], actions=["example-org/app"])
    p = plugin()
    h = Harness(p, {"url": gt.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        await p.test(h.ctx)
        for bad in ("/repos/a/b/issues/1/comments", "/repos/a/b/pulls/1/merge", "/user", "/repos/a/b/contents/x",
                    "/admin/users"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, bad)
    finally:
        await h.sessions.close()
    assert gt.violations == [] and {m for m, _ in gt.requests} == {"GET"}
    assert TOKEN not in repr(snap) and TOKEN not in caplog.text


async def test_test_button(gt):
    p = plugin()
    h = Harness(p, {"url": gt.url, "queues": QUEUES}, {"token": TOKEN})
    try:
        assert await p.test(h.ctx) == "connected; server 1.22.0, token set"
    finally:
        await h.sessions.close()
    h = Harness(p, {"url": gt.url, "queues": QUEUES}, {"token": "BADBADBADTOKEN"})
    try:
        with pytest.raises(AuthError):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()
    gt.token = None
    h = Harness(p, {"url": gt.url, "queues": QUEUES}, {})
    try:
        assert "public data only" in await p.test(h.ctx)
    finally:
        await h.sessions.close()
    gt.hidden.add("example-org/secret")
    h = Harness(p, {"url": gt.url, "queues": QUEUES + ["s | | repo=example-org/secret"],
                    "actions": ["example-org/gone"]}, {})
    try:
        with pytest.raises(ValueError, match="s: example-org/secret: not found.*example-org/gone"):
            await p.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- widgets ----------------------------------------------------------------------------------------------------

async def _view(gt, **config):
    return view_of(await poll(plugin(), gt, **config), now=NOW)


async def test_golden_frames(gt):
    ids = await _view(gt, queues=QUEUES + [PRS], actions=["example-org/app", "example-org/lib"])
    titles = await _view(gt, queues=QUEUES, show="titles", show_assignee=True)
    check_golden("gitea_tickets", T.TicketsWidget({}), ids)
    check_golden("gitea_tickets_titles", T.TicketsWidget({}), titles)
    check_golden("gitea_queues", T.QueuesWidget({}), ids)
    check_golden("gitea_runs", T.RunsWidget({}), ids)
    check_golden("gitea_problems", T.widgets()["problems"]({}), ids)
    p = plugin()
    h = Harness(p, {"url": gt.url, "queues": QUEUES + [PRS]}, {"token": TOKEN}, interval=60.0)
    try:
        for total in (2, 3, 5, 4, 6, 9, 7, 8):
            gt.totals = total
            snap = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    check_golden("gitea_tiles", T.TilesWidget({}), view_of(snap, now=NOW))


async def test_problem_appears_and_clears(gt):
    p = plugin()
    h = Harness(p, {"url": gt.url, "queues": QUEUES, "actions": ["example-org/app"]}, {"token": TOKEN})
    try:
        first = by_key(await p.poll(h.ctx))
        assert first["ticket/example-org/app#42"].severity is Severity.CRIT
        assert first["run/example-org/app/actions@main"].severity is Severity.WARN
        gt.items = [i for i in gt.items if i["number"] != 42]  # the ticket is closed
        gt.runs["example-org/app"].insert(0, run(10, "success"))
        second = by_key(await p.poll(h.ctx))
    finally:
        await h.sessions.close()
    assert "ticket/example-org/app#42" not in second
    assert second["run/example-org/app/actions@main"].severity is Severity.OK
