"""updates plugin against fake What's Up Docker and GitHub servers (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.updates import FakeUpdates
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.updates import UpdatesPlugin, is_major, is_newer, parse_project, parse_repo

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
async def fake():
    f = FakeUpdates()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, secrets=None, plugin=None, **config):
    h = Harness(plugin or UpdatesPlugin(now=lambda: NOW), {"url": fake.url, "api_url": fake.url, "gitlab_url": fake.url, **config}, secrets=secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_and_options():
    jsonschema.Draft202012Validator.check_schema(UpdatesPlugin.config_schema)
    validate_options(UpdatesPlugin, {"id": "u", "type": "updates", "url": "http://wud.example.net:3000", "warn_days": 7})
    validate_options(UpdatesPlugin, {"id": "u", "type": "updates", "backend": "github", "repositories": ["example/app:1.0"]})
    for bad in ({"id": "u", "type": "updates", "backend": "svn"}, {"id": "u", "type": "updates", "warn_days": -1},
                {"id": "u", "type": "updates", "token": "x"}, {"id": "u", "type": "updates", "severity": {"update": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(UpdatesPlugin, bad)
    assert set(UpdatesPlugin.secrets) == {"password", "token"}


def test_versions_and_entries():
    assert is_newer("v1.3.0", "1.2.9") and not is_newer("1.2", "1.2.0") and not is_newer("1.0", "1.1")
    assert not is_newer("1.2.0", "1.2") and is_newer("1.2.1", "1.2")
    assert is_newer("nightly-2", "nightly-1") and not is_newer("latest", "latest")
    assert is_major("2.0.0", "1.9") and not is_major("1.9", "1.2")
    assert parse_repo("example/app:1.0") == ("example/app", "1.0") and parse_repo("example/app") == ("example/app", None)
    for bad in ("", "app", "../x/y", "a/b:c d", "a/b/c"):
        with pytest.raises(ValueError):
            parse_repo(bad)


async def test_wud_updates_and_age(fake):
    snap = await poll(fake)
    k = by_key(snap)
    assert set(k) == {"wud/c1", "wud/c2"}  # c3 is up to date: no row
    assert k["wud/c1"].severity is Severity.INFO and k["wud/c1"].detail == "1.2.0 -> 1.3.0"
    assert k["wud/c2"].severity is Severity.WARN and "published 79 days ago" in k["wud/c2"].detail
    assert snap.facts == {"updates": 2, "checked": 3, "oldest_days": 79}


async def test_wud_clears_when_updated(fake):
    fake.containers[0]["updateAvailable"] = False
    assert "wud/c1" not in by_key(await poll(fake))


async def test_warn_days_major_and_severity_mapping(fake):
    k = by_key(await poll(fake, warn_days=0))
    assert k["wud/c2"].severity is Severity.INFO
    k = by_key(await poll(fake, warn_days=0, warn_major=True))
    assert k["wud/c2"].severity is Severity.WARN and "major" in k["wud/c2"].detail
    k = by_key(await poll(fake, warn_days=30, warn_major=True))  # both reasons are named
    assert "new major version" in k["wud/c2"].detail and "published 79 days ago" in k["wud/c2"].detail
    k = by_key(await poll(fake, warn_days=1, severity={"update": "warn", "stale": "crit"}))
    assert k["wud/c1"].severity is Severity.CRIT and k["wud/c2"].severity is Severity.CRIT


async def test_wud_basic_auth_and_wrong_credentials(fake):
    fake.auth = "viewer:s3cret"
    snap = await poll(fake, secrets={"password": "s3cret"}, username="viewer")
    assert snap.facts["updates"] == 2
    with pytest.raises(AuthError):
        await poll(fake, secrets={"password": "wrong"}, username="viewer")


async def test_wud_unreachable_http_error_and_malformed(fake):
    fake.status_override = 500
    with pytest.raises(ConnectionError):
        await poll(fake)
    fake.status_override = 403
    with pytest.raises(AuthError):
        await poll(fake)
    fake.status_override = None
    for raw in ("not json", "{}", "[1, 2]"):
        fake.raw = raw
        with pytest.raises(ValueError):
            await poll(fake)
    fake.raw = None
    await fake.stop()
    with pytest.raises(Exception):
        await poll(fake)


async def test_wud_needs_url_and_untrusted_text_is_clipped(fake):
    with pytest.raises(ValueError, match="URL"):
        await poll(fake, url="")
    fake.containers[0]["name"] = "x" * 500 + "\nevil"
    snap = await poll(fake)
    assert all(len(i.title) <= 60 and "\n" not in i.title for i in snap.items)


async def test_github_releases_etag_and_security(fake):
    p = UpdatesPlugin(now=lambda: NOW)
    repos = ["example/app:v2.3.0", "example/lib:1.0.0", "example/tool:3.1.0", "example/none"]
    snap = await poll(fake, plugin=p, backend="github", repositories=repos)
    k = by_key(snap)
    assert k["github/example/app"].severity is Severity.INFO and k["github/example/app"].detail == "v2.3.0 -> v2.4.0"
    assert k["github/example/lib"].severity is Severity.WARN and "security" in k["github/example/lib"].detail
    assert k["github/example/tool"].severity is Severity.OK and k["github/example/none"].severity is Severity.UNKNOWN
    assert snap.facts["updates"] == 2 and snap.facts["checked"] == 4
    n = len(fake.requests)
    snap2 = await poll(fake, plugin=p, backend="github", repositories=repos)  # ETag: 304 answers, same result
    assert by_key(snap2)["github/example/lib"].detail == k["github/example/lib"].detail
    assert any("If-None-Match" in h for h in fake.headers_seen[n:])
    fake.releases["example/app"]["tag_name"] = "v2.5.0"
    assert by_key(await poll(fake, plugin=p, backend="github", repositories=repos))["github/example/app"].detail == "v2.3.0 -> v2.5.0"


async def test_github_without_current_version_and_old_release(fake):
    k = by_key(await poll(fake, backend="github", repositories=["example/tool:2.0.0", "example/app"]))
    assert k["github/example/tool"].severity is Severity.WARN  # published 48 days ago
    assert k["github/example/app"].severity is Severity.OK and "latest release v2.4.0" in k["github/example/app"].detail


async def test_github_token_auth_rate_limit_and_errors(fake):
    fake.token = "ghp_synthetic"
    snap = await poll(fake, secrets={"token": "ghp_synthetic"}, backend="github", repositories=["example/app:1"])
    assert snap.facts["updates"] == 1
    with pytest.raises(AuthError):
        await poll(fake, secrets={"token": "bad"}, backend="github", repositories=["example/app:1"])
    fake.token = None
    fake.status_override = 403
    with pytest.raises(ConnectionError, match="rate limit"):
        await poll(fake, backend="github", repositories=["example/app:1"])
    fake.status_override = None
    with pytest.raises(ValueError):
        await poll(fake, backend="github", repositories=[])


async def test_read_only_and_no_secret_leak(fake, caplog):
    caplog.set_level(logging.DEBUG)
    fake.auth = "viewer:s3cret-value"
    snap = await poll(fake, secrets={"password": "s3cret-value"}, username="viewer")
    text = json.dumps([i.__dict__ for i in snap.items], default=str) + caplog.text
    assert "s3cret-value" not in text and fake.violations == [] and all(m == "GET" for m, _ in fake.requests)


async def test_test_method(fake):
    h = Harness(UpdatesPlugin(now=lambda: NOW), {"url": fake.url})
    assert await h.plugin.test(h.ctx) == "connected; 3 checked, 2 with an update"
    await h.sessions.close()


async def test_widget_golden_frames(fake):
    snap = await poll(fake, warn_days=30)
    check_golden("updates_list", UpdatesPlugin.widgets["list"]({}), view_of(snap, now=NOW))
    check_golden("updates_problems", UpdatesPlugin.widgets["problems"]({}), view_of(snap, now=NOW))


def test_widget_empty_clean_and_tiny_views():
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.plugin_api import Item
    from ttywall.render.term import LINUX
    clean = Snapshot(items=(Item("github/example/app", "example/app", Severity.OK, "up to date",
                                 labels={"kind": "update", "update": "0"}),))
    assert "up to date" in render(UpdatesPlugin.widgets["list"]({}), view_of(clean), 40, 8, LINUX)
    for w, h in ((40, 8), (1, 1), (0, 0)):
        render(UpdatesPlugin.widgets["list"]({}), view_of(Snapshot()), w, h, LINUX)


async def test_widget_shows_latest_only_and_unfetched_rows(fake):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    snap = await poll(fake, backend="github", repositories=["example/app:v2.3.0", "example/tool", "example/none"])
    out = render(UpdatesPlugin.widgets["list"]({}), view_of(snap, now=NOW), 60, 8, LINUX)
    assert "example/app" in out and "example/tool" in out and "3.1.0" in out
    assert "example/none" in out and "no release found" in out
    only = await poll(fake, backend="github", repositories=["example/tool"])
    out = render(UpdatesPlugin.widgets["list"]({}), view_of(only, now=NOW), 40, 8, LINUX)
    assert "example/tool" in out and "up to date" not in out


PROJ = ["example/app:v2.3.0", "grp/sub/lib:1.0.0", "42:3.1.0", "example/none"]


async def test_gitlab_releases_and_nested_paths(fake):
    snap = await poll(fake, backend="gitlab", projects=PROJ)
    k = by_key(snap)
    assert k["gitlab/example/app"].severity is Severity.INFO and k["gitlab/example/app"].detail == "v2.3.0 -> v2.4.0"
    assert k["gitlab/grp/sub/lib"].severity is Severity.WARN and "security" in k["gitlab/grp/sub/lib"].detail
    assert k["gitlab/42"].severity is Severity.OK and k["gitlab/example/none"].severity is Severity.UNKNOWN
    assert snap.facts["updates"] == 2 and snap.facts["checked"] == 4
    assert any("grp%2Fsub%2Flib" in p for _, p in fake.requests) and fake.violations == []
    k = by_key(await poll(fake, backend="gitlab", projects=["42", "example/app:1"], warn_days=0))
    assert "latest release 3.1.0" in k["gitlab/42"].detail


async def test_gitlab_token_and_errors(fake):
    fake.gl_token = "glpat-synthetic"
    await poll(fake, secrets={"token": "glpat-synthetic"}, backend="gitlab", projects=["example/app:1"])
    assert fake.headers_seen[-1]["PRIVATE-TOKEN"] == "glpat-synthetic"
    with pytest.raises(AuthError):
        await poll(fake, secrets={"token": "bad"}, backend="gitlab", projects=["example/app:1"])
    fake.gl_token = None
    fake.status_override = 429
    with pytest.raises(ConnectionError, match="rate limit"):
        await poll(fake, backend="gitlab", projects=["example/app:1"])
    fake.status_override = None
    with pytest.raises(ValueError):
        await poll(fake, backend="gitlab", projects=[])


async def test_gitlab_conditional_requests(fake):
    h = Harness(UpdatesPlugin(now=lambda: NOW), {"url": fake.url, "gitlab_url": fake.url, "backend": "gitlab",
                                                 "projects": ["example/app:2.3.0"]})
    try:
        first = by_key(await h.plugin.poll(h.ctx))
        assert fake.gl_304 == 0
        second = by_key(await h.plugin.poll(h.ctx))
        assert fake.gl_304 == 1  # the release body was not sent again
        assert second["gitlab/example/app"].detail == first["gitlab/example/app"].detail
        fake.projects["example/app"] = {**fake.projects["example/app"], "tag_name": "v9.9.9"}
        third = by_key(await h.plugin.poll(h.ctx))
        assert "v9.9.9" in third["gitlab/example/app"].detail  # a new release is seen
        assert len(h.plugin._gl_etags) == 1  # one cache entry per project: the new release replaced the old one
    finally:
        await h.sessions.close()


async def test_gitlab_token_never_follows_a_redirect_to_another_host(fake):
    fake.gl_redirect = "http://other.example.net/api/v4/projects/1/releases/v2.4.0"
    before = len(fake.requests)
    with pytest.raises(ConnectionError, match="another host"):
        await poll(fake, secrets={"token": "glpat-synthetic"}, backend="gitlab", projects=["example/app:1"])
    assert [p.split("/releases/")[1] for _, p in fake.requests[before:]] == ["permalink/latest"]  # not followed
    fake.gl_redirect = None
    snap = await poll(fake, secrets={"token": "glpat-synthetic"}, backend="gitlab", projects=["example/app:1"])
    assert by_key(snap)["gitlab/example/app"].severity is not Severity.UNKNOWN
    assert any(p.endswith("/releases/v2.4.0") for _, p in fake.requests)


def test_parse_project_and_save_time_checks():
    assert parse_project("grp/sub/lib:1.0") == ("grp/sub/lib", "1.0") and parse_project("42") == ("42", None)
    for bad in ("", "lib", "a/../b", "a/b:c d", "a b/c"):
        with pytest.raises(ValueError):
            parse_project(bad)
    base = {"id": "u", "type": "updates"}
    for bad in ({}, {"url": " "}, {"backend": "github"}, {"backend": "github", "repositories": ["nope"]},
                {"backend": "gitlab"}, {"backend": "gitlab", "projects": ["a/b", "bad"]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(UpdatesPlugin, {**base, **bad})
    validate_options(UpdatesPlugin, {**base, "backend": "gitlab", "projects": ["a/b:1"], "gitlab_url": "https://gitlab.example.com"})
    validate_options(UpdatesPlugin, {**base, "backend": "github", "repositories": ["a/b"]})
