"""pihole plugin against the fake Pi-hole (v6 sessions, v5 summary; synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.pihole import FakePihole
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.pihole import PiholePlugin

PW = "synthetic-pihole-pw-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def ph():
    f = FakePihole()
    await f.start()
    yield f
    await f.stop()


def mk(ph: FakePihole, password: str | None = PW, now=lambda: NOW, **config):
    sec = {} if password is None else {"password": password}
    return Harness(PiholePlugin(now=lambda: now()), {"url": ph.url, **config}, sec)


async def poll(ph: FakePihole, password: str | None = PW, **config):
    h = mk(ph, password, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.plugin._logout(h.ctx)  # like the scheduler does at shutdown: the fake has a seat limit
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(PiholePlugin.config_schema)
    validate_options(PiholePlugin, {"id": "p", "type": "pihole", "url": "https://pihole.example.com",
                                    "password_env": "PIHOLE_PW", "api_version": "5"})
    for bad in ({"id": "p", "type": "pihole"}, {"id": "p", "type": "pihole", "url": "https://x", "password": "clear"},
                {"id": "p", "type": "pihole", "url": "https://x", "api_version": "7"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PiholePlugin, bad)
    assert PiholePlugin.api == 1 and set(PiholePlugin.secrets) == {"password"}


async def test_healthy(ph):
    snap = await poll(ph)
    assert all(i.severity is Severity.OK for i in snap.items) and {i.key for i in snap.items} == {"dns", "protection", "gravity"}
    f = snap.facts
    assert (f["queries"], f["blocked"], f["blocked_pct"], f["clients"], f["gravity_domains"]) == (20000, 5000, 25.0, 14, 150000)
    assert f["gravity_age"] == 3 * 86400 and f["running"] and f["protection"]
    assert ph.violations == []


async def test_one_session_is_reused_and_logged_out_on_stop(ph):
    h = mk(ph)
    try:
        for _ in range(3):
            await h.plugin.poll(h.ctx)
        assert ph.logins == 1 and len(ph.sessions) == 1  # one login for three polls
    finally:
        await h.plugin._logout(h.ctx)
        await h.sessions.close()
    assert ph.logouts == 1 and not ph.sessions
    assert ph.violations == []


async def test_run_logs_out_when_cancelled(ph):
    h = Harness(PiholePlugin(now=lambda: NOW), {"url": ph.url}, {"password": PW}, interval=0.05)
    h.start()
    try:
        await h.until(lambda: ph.logins == 1 and len(h.snaps) >= 2)
        assert ph.logins == 1 and len(ph.sessions) == 1
    finally:
        h.task.cancel()
        import asyncio
        await asyncio.gather(h.task, return_exceptions=True)
        assert ph.logouts == 1 and not ph.sessions
        await h.sessions.close()


async def test_session_renewed_once_on_401(ph):
    h = mk(ph)
    try:
        await h.plugin.poll(h.ctx)
        ph.expire_sessions()  # Pi-hole dropped it
        snap = await h.plugin.poll(h.ctx)
        assert snap.facts["queries"] == 20000 and ph.logins == 2
    finally:
        await h.sessions.close()


async def test_session_limit_is_a_connection_failure_not_auth(ph):
    ph.sessions.update({"a", "b"})  # other clients hold every seat
    with pytest.raises(ConnectionError, match="429"):
        await poll(ph)


async def test_open_api_without_password(ph):
    ph.password = ""
    snap = await poll(ph, password=None)
    assert snap.facts["queries"] == 20000 and ph.logouts == 0


async def test_blocking_disabled_warns_then_crit_and_clears(ph):
    t = [NOW]
    h = mk(ph, now=lambda: t[0])
    try:
        ph.blocking = "disabled"
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.WARN
        t[0] += 4000
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.CRIT
        ph.blocking = "enabled"
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.OK
    finally:
        await h.sessions.close()


async def test_blocking_failed_is_dns_critical(ph):
    ph.blocking = "failed"
    dns = by_key(await poll(ph))["dns"]
    assert dns.severity is Severity.CRIT and "blocking failed" in dns.detail


async def test_timed_disable_says_when_blocking_returns(ph):
    ph.blocking, ph.timer = "disabled", 300.0
    p = by_key(await poll(ph))["protection"]
    assert p.severity is Severity.WARN and "back on in 5m" in p.detail


async def test_old_gravity_warns_and_clears(ph):
    ph.summary["gravity"]["last_update"] = NOW - 15 * 86400
    g = by_key(await poll(ph))["gravity"]
    assert g.severity is Severity.WARN and "15d" in g.detail
    ph.summary["gravity"]["last_update"] = NOW - 3600
    assert by_key(await poll(ph))["gravity"].severity is Severity.OK
    assert by_key(await poll(ph, gravity_max_age_days=1))["gravity"].severity is Severity.OK
    ph.summary["gravity"]["last_update"] = NOW - 2 * 86400
    assert by_key(await poll(ph, gravity_max_age_days=1))["gravity"].severity is Severity.WARN


async def test_wrong_password_is_an_auth_error_without_the_secret(ph, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(ph, password="wrong-marker-pw-9999")
    assert "wrong-marker-pw-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(ph, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "ph", "type": "pihole", "url": ph.url, "password_env": "PH_TEST_PW"}
    async with scheduled(Clock(), cfg, {"PH_TEST_PW": "wrong-marker-pw-9999"}) as store:
        await wait_state(store, "ph", SourceState.AUTH_FAILED)
        assert "wrong-marker-pw-9999" not in (store.view("ph").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(ph):
    url = ph.url
    await ph.stop()
    cfg = {"id": "ph", "type": "pihole", "url": url, "password_env": "PH_TEST_PW2"}
    async with scheduled(Clock(), cfg, {"PH_TEST_PW2": PW}) as store:
        await wait_state(store, "ph", SourceState.FAILED)
        assert store.view("ph").status.last_error and not store.view("ph").items


async def test_malformed_answer_raises_nothing_invented(ph):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"queries": {}}'):
        ph.raw = raw
        with pytest.raises(ValueError):
            await poll(ph)
    ph.raw = None
    ph.summary["queries"]["total"] = "many"
    with pytest.raises(ValueError):
        await poll(ph)


async def test_http_error_is_a_connection_failure(ph):
    ph.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(ph)


async def test_only_reads_and_secret_never_leaks(ph, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-ph-4242"
    ph.password = marker
    snap = await poll(ph, password=marker)
    plugin_log = "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + plugin_log
    assert marker not in blob
    assert ph.violations == [] and {m for m, _ in ph.requests} <= {"GET", "POST", "DELETE"}
    assert [p for m, p in ph.requests if m != "GET"] == ["/api/auth", "/api/auth"]  # login, logout


async def test_test_method_logs_out_again(ph):
    h = mk(ph)
    try:
        assert await h.plugin.test(h.ctx) == "connected; Pi-hole FTL v6.0-synthetic"
    finally:
        await h.sessions.close()
    assert ph.logouts == 1 and not ph.sessions


# ---- v5 ----------------------------------------------------------------------------------------------------------


async def test_v5_healthy_disabled_and_key_never_leaks(ph, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(ph, password=ph.v5_key, api_version="5")
    assert snap.facts["queries"] == 20000 and snap.facts["clients"] == 14 and snap.facts["gravity_age"] == 3 * 86400
    ph.v5["status"] = "disabled"
    assert by_key(await poll(ph, password=ph.v5_key, api_version="5"))["protection"].severity is Severity.WARN
    plugin_log = "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")  # not the fake's log
    assert ph.v5_key not in plugin_log and ph.violations == []
    assert all(p.startswith("/admin/api.php") for _, p in ph.requests)  # no session login for v5


async def test_v5_errors_do_not_quote_the_key(ph):
    await ph.stop()
    with pytest.raises(ConnectionError) as e:
        await poll(ph, password=ph.v5_key, api_version="5")
    assert ph.v5_key not in str(e.value)


async def test_v5_malformed(ph):
    for raw in ("[1]", '{"no_status": 1}', "<html>"):
        ph.raw = raw
        with pytest.raises(ValueError):
            await poll(ph, password=ph.v5_key, api_version="5")


async def test_v5_missing_or_wrong_key_is_an_auth_error(ph):
    for key in (None, "wrong-marker-key-9999"):
        with pytest.raises(AuthError) as e:
            await poll(ph, password=key, api_version="5")
        assert "wrong-marker-key-9999" not in str(e.value)


# ---- widgets -----------------------------------------------------------------------------------------------------


async def test_widget_golden_frames(ph):
    ph.blocking = "disabled"
    ph.summary["gravity"]["last_update"] = NOW - 15 * 86400
    view = view_of(await poll(ph), now=NOW)
    for name in ("summary", "redundancy", "problems"):
        check_golden(f"pihole_{name}", PiholePlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(ph):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(ph)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in PiholePlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_blocking_off_clock_survives_a_restart(ph):
    t = [NOW]
    h = mk(ph, now=lambda: t[0])
    ph.blocking = "disabled"
    try:
        await h.plugin.poll(h.ctx)
        saved = h.ctx.load_state()
    finally:
        await h.sessions.close()
    assert saved == {"off_since": NOW}
    t[0] += 4000
    h2 = mk(ph, now=lambda: t[0])
    h2.ctx.save_state(saved)
    try:
        assert by_key(await h2.plugin.poll(h2.ctx))["protection"].severity is Severity.CRIT
    finally:
        await h2.sessions.close()
