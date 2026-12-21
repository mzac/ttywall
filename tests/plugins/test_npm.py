"""npm plugin against the fake Nginx Proxy Manager (synthetic data only)."""

from __future__ import annotations

import datetime
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.npm import FakeNpm
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.npm import NpmPlugin

PW = "synthetic-npm-pw-0001"
NOW = datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc).timestamp()


@pytest.fixture
async def npm():
    f = FakeNpm()
    await f.start()
    yield f
    await f.stop()


def mk(npm: FakeNpm, password: str = PW, **config):
    return Harness(NpmPlugin(now=lambda: NOW), {"url": npm.url, "email": npm.email, **config}, {"password": password})


async def poll(npm: FakeNpm, password: str = PW, **config):
    h = mk(npm, password, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(NpmPlugin.config_schema)
    validate_options(NpmPlugin, {"id": "n", "type": "npm", "url": "https://npm.example.com",
                                 "email": "a@example.com", "password_env": "X", "interval": 120})
    for bad in ({"id": "n", "type": "npm", "url": "https://x"},
                {"id": "n", "type": "npm", "url": "https://x", "email": "a", "password": "clear"},
                {"id": "n", "type": "npm", "url": "https://x", "email": "a", "severity": {"host_offline": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(NpmPlugin, bad)
    assert NpmPlugin.api == 1 and set(NpmPlugin.secrets) == {"password"}


async def test_healthy(npm):
    snap = await poll(npm)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert set(by_key(snap)) == {"host:1", "host:2", "host:3", "cert:1"}
    f = snap.facts
    assert (f["hosts_total"], f["hosts_online"], f["hosts_offline"], f["hosts_disabled"]) == (3, 2, 0, 1)
    assert f["certs_total"] == 1 and f["certs_expiring"] == 0
    assert by_key(snap)["host:3"].detail == "disabled"
    assert npm.violations == [] and npm.logins == 1


async def test_offline_host_warns_and_clears(npm):
    npm.hosts[0]["meta"] = {"nginx_online": False, "nginx_err": "connection refused"}
    snap = await poll(npm)
    h = by_key(snap)["host:1"]
    assert h.severity is Severity.WARN and "connection refused" in h.detail and snap.facts["hosts_offline"] == 1
    assert by_key(await poll(npm, severity={"host_offline": "crit"}))["host:1"].severity is Severity.CRIT
    npm.hosts[0]["meta"] = {"nginx_online": True}
    assert by_key(await poll(npm))["host:1"].severity is Severity.OK
    npm.hosts[2]["meta"] = {"nginx_online": False}  # a disabled host is not a problem
    assert by_key(await poll(npm))["host:3"].severity is Severity.OK


@pytest.mark.parametrize("days,sev", [(60, Severity.OK), (14, Severity.OK), (13, Severity.WARN), (3, Severity.WARN),
                                      (2, Severity.CRIT), (0, Severity.CRIT), (-1, Severity.CRIT)])
async def test_certificate_thresholds(npm, days, sev):
    exp = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc) + datetime.timedelta(days=days, hours=1)
    npm.certs[0]["expires_on"] = exp.strftime("%Y-%m-%d %H:%M:%S")
    c = by_key(await poll(npm))["cert:1"]
    assert c.severity is sev
    if days < 0:
        assert c.detail == "expired"


async def test_certificate_thresholds_are_options(npm):
    exp = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc) + datetime.timedelta(days=20, hours=1)
    npm.certs[0]["expires_on"] = exp.strftime("%Y-%m-%d %H:%M:%S")
    assert by_key(await poll(npm))["cert:1"].severity is Severity.OK
    assert by_key(await poll(npm, cert_warn_days=30))["cert:1"].severity is Severity.WARN
    assert by_key(await poll(npm, cert_warn_days=30, cert_crit_days=25))["cert:1"].severity is Severity.CRIT


async def test_certificate_without_expiry_is_not_invented(npm):
    npm.certs[0]["expires_on"] = None
    c = by_key(await poll(npm))["cert:1"]
    assert c.severity is Severity.OK and c.detail == "no expiry date"


async def test_expired_token_signs_in_again(npm):
    h = mk(npm)
    try:
        await h.plugin.poll(h.ctx)
        npm.token = "rotated-elsewhere"  # the cached token is no longer valid
        await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert npm.logins == 2


async def test_wrong_password_is_an_auth_error_without_the_secret(npm, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(npm, password="wrong-marker-pw-9999")
    assert "wrong-marker-pw-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_token_rejected_after_login_is_an_auth_error(npm):
    npm.expire_tokens = True
    with pytest.raises(AuthError):
        await poll(npm)


async def test_missing_view_permission_is_an_auth_error(npm):
    npm.status_override = 403
    with pytest.raises(AuthError, match="View Only"):
        await poll(npm)
    assert npm.logins == 1  # a 403 is not an expired token: no second sign-in


async def test_scheduler_shows_auth_failed(npm, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "np", "type": "npm", "url": npm.url, "email": npm.email, "password_env": "NPM_TEST_PW"}
    async with scheduled(Clock(), cfg, {"NPM_TEST_PW": "wrong-marker-pw-9999"}) as store:
        await wait_state(store, "np", SourceState.AUTH_FAILED)
        assert "wrong-marker-pw-9999" not in (store.view("np").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(npm):
    url = npm.url
    await npm.stop()
    cfg = {"id": "np", "type": "npm", "url": url, "email": npm.email, "password_env": "NPM_TEST_PW2"}
    async with scheduled(Clock(), cfg, {"NPM_TEST_PW2": PW}) as store:
        await wait_state(store, "np", SourceState.FAILED)
        assert store.view("np").status.last_error and not store.view("np").items


async def test_malformed_answer_raises_nothing_invented(npm):
    for raw in ("<html>oops</html>", '{"a": 1}', "null"):
        npm.raw = raw
        with pytest.raises(ValueError):
            await poll(npm)
    npm.raw = None
    npm.hosts = [{"id": 1}]  # no domain_names
    with pytest.raises(ValueError):
        await poll(npm)
    npm.hosts = []
    npm.certs = [{"nice_name": "x"}]  # no id
    with pytest.raises(ValueError):
        await poll(npm)


async def test_http_error_is_a_connection_failure(npm):
    npm.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(npm)


async def test_only_reads_and_secret_never_leaks(npm, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-npm-4242"
    npm.password = marker
    snap = await poll(npm, password=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob and npm.token not in blob
    assert npm.violations == []
    assert [m for m, p in npm.requests if m != "GET"] == ["POST"]
    assert [p for m, p in npm.requests if m == "POST"] == ["/api/tokens"]


async def test_test_method(npm):
    h = mk(npm)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 3 proxy hosts"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def test_widget_golden_frames(npm):
    npm.hosts[0]["meta"] = {"nginx_online": False, "nginx_err": "connection refused"}
    npm.certs.append({"id": 2, "nice_name": "wiki.example.com", "domain_names": ["wiki.example.com"],
                      "provider": "letsencrypt", "expires_on": "2027-01-10 00:00:00"})
    npm.certs.append({"id": 3, "nice_name": "old.example.com", "domain_names": [], "provider": "other",
                      "expires_on": "2027-01-02 12:00:00"})
    view = view_of(await poll(npm), now=NOW)
    for name in ("summary", "hosts", "certs", "problems"):
        check_golden(f"npm_{name}", NpmPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(npm):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(npm), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(await poll(npm), state=SourceState.STALE, age=300), healthy):
        for w in NpmPlugin.widgets.values():
            for opts in ({}, {"only_problems": True, "max": 2}):
                for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                    render(w(opts), view, *size, LINUX)
