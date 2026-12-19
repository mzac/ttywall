"""adguard plugin against the fake AdGuard Home (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.adguard import FakeAdGuard
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.adguard import AdGuardPlugin
from ttywall.plugins.base import validate_options

PW = "synthetic-adguard-pw-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def ag():
    f = FakeAdGuard()
    await f.start()
    yield f
    await f.stop()


def mk(ag: FakeAdGuard, password: str = PW, now=lambda: NOW, **config):
    return Harness(AdGuardPlugin(now=lambda: now()), {"url": ag.url, "username": ag.user, **config}, {"password": password})


async def poll(ag: FakeAdGuard, password: str = PW, **config):
    h = mk(ag, password, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(AdGuardPlugin.config_schema)
    validate_options(AdGuardPlugin, {"id": "a", "type": "adguard", "url": "https://dns.example.com",
                                     "username": "u", "password_file": "/run/secrets/ag", "interval": 30})
    for bad in ({"id": "a", "type": "adguard"}, {"id": "a", "type": "adguard", "url": "https://x", "password": "clear"},
                {"id": "a", "type": "adguard", "url": "https://x", "severity": {"dns_down": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AdGuardPlugin, bad)
    assert AdGuardPlugin.api == 1 and set(AdGuardPlugin.secrets) == {"password"}


async def test_healthy(ag):
    snap = await poll(ag)
    assert all(i.severity is Severity.OK for i in snap.items) and {i.key for i in snap.items} == {"dns", "protection"}
    f = snap.facts
    assert (f["queries"], f["blocked"], f["blocked_pct"], f["avg_ms"]) == (12000, 3000, 25.0, 12.3)
    assert f["running"] and f["protection"] and "top_blocked" not in f  # privacy: off by default
    assert ag.violations == [] and {m for m, _ in ag.requests} == {"GET"}


async def test_top_blocked_is_opt_in(ag):
    assert (await poll(ag, top_blocked=True)).facts["top_blocked"] == "ads.example.net"


async def test_protection_disabled_warns_then_is_critical_after_an_hour_and_clears(ag):
    t = [NOW]
    h = mk(ag, now=lambda: t[0])
    try:
        ag.status["protection_enabled"] = False
        s = by_key(await h.plugin.poll(h.ctx))["protection"]
        assert s.severity is Severity.WARN and s.detail.startswith("disabled")
        t[0] += 1800
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.WARN
        t[0] += 1900  # 3700 s in total
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.CRIT
        ag.status["protection_enabled"] = True
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.OK  # cleared
        ag.status["protection_enabled"] = False
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.WARN  # the clock restarted
    finally:
        await h.sessions.close()
    snap = await poll(ag, severity={"protection_off": "info"})
    assert by_key(snap)["protection"].severity is Severity.INFO  # mapped by the severity option


async def test_timed_pause_says_when_protection_returns(ag):
    ag.status.update(protection_enabled=False, protection_disabled_duration=600_000)
    p = by_key(await poll(ag))["protection"]
    assert p.severity is Severity.WARN and "back on in 10m" in p.detail


async def test_dns_not_running_is_critical_and_clears(ag):
    ag.status["running"] = False
    assert by_key(await poll(ag))["dns"].severity is Severity.CRIT
    ag.status["running"] = True
    assert by_key(await poll(ag))["dns"].severity is Severity.OK


async def test_no_queries_does_not_divide_by_zero(ag):
    ag.stats.update(num_dns_queries=0, num_blocked_filtering=0)
    assert (await poll(ag)).facts["blocked_pct"] == 0.0


async def test_wrong_password_is_an_auth_error_without_the_secret(ag, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(ag, password="wrong-marker-pw-9999")
    assert "wrong-marker-pw-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(ag, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "ag", "type": "adguard", "url": ag.url, "username": ag.user, "password_env": "AG_TEST_PW"}
    async with scheduled(Clock(), cfg, {"AG_TEST_PW": "wrong-marker-pw-9999"}) as store:
        await wait_state(store, "ag", SourceState.AUTH_FAILED)
        assert "wrong-marker-pw-9999" not in (store.view("ag").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(ag):
    url = ag.url
    await ag.stop()
    cfg = {"id": "ag", "type": "adguard", "url": url, "username": ag.user, "password_env": "AG_TEST_PW2"}
    async with scheduled(Clock(), cfg, {"AG_TEST_PW2": PW}) as store:
        await wait_state(store, "ag", SourceState.FAILED)
        assert store.view("ag").status.last_error and not store.view("ag").items


async def test_malformed_answer_raises_nothing_invented(ag):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"protection_enabled": true}'):
        ag.raw = raw
        with pytest.raises(ValueError):
            await poll(ag)
    ag.raw = None
    ag.stats["num_dns_queries"] = "many"
    with pytest.raises(ValueError):
        await poll(ag)


async def test_http_error_is_a_connection_failure(ag):
    ag.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(ag)


async def test_only_reads_and_secret_never_leaks(ag, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-ag-4242"
    ag.password = marker
    snap = await poll(ag, password=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert ag.violations == [] and {m for m, _ in ag.requests} == {"GET"}


async def test_test_method(ag):
    h = mk(ag)
    try:
        assert await h.plugin.test(h.ctx) == "connected; AdGuard Home v0.107.99-synthetic"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def test_widget_golden_frames(ag):
    ag.status["protection_enabled"] = False
    ag.status["running"] = True
    view = view_of(await poll(ag, top_blocked=True), now=NOW)
    for name in ("summary", "redundancy", "problems"):
        check_golden(f"adguard_{name}", AdGuardPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(ag):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(ag), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(await poll(ag), state=SourceState.STALE, age=300), healthy):
        for w in AdGuardPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_protection_off_clock_survives_a_restart(ag):
    t = [NOW]
    h = mk(ag, now=lambda: t[0])
    ag.status["protection_enabled"] = False
    try:
        await h.plugin.poll(h.ctx)
        saved = h.ctx.load_state()
    finally:
        await h.sessions.close()
    assert saved == {"off_since": NOW}
    t[0] += 4000  # ttywall restarted an hour later: the new object picks up the saved start
    h2 = mk(ag, now=lambda: t[0])
    h2.ctx.save_state(saved)
    try:
        assert by_key(await h2.plugin.poll(h2.ctx))["protection"].severity is Severity.CRIT
        ag.status["protection_enabled"] = True
        await h2.plugin.poll(h2.ctx)
        assert h2.ctx.load_state() == {"off_since": None}
    finally:
        await h2.sessions.close()


async def test_damaged_saved_off_clock_is_ignored(ag):
    ag.status["protection_enabled"] = False
    h = mk(ag)
    h.ctx.save_state({"off_since": "yesterday"})
    try:
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.WARN
    finally:
        await h.sessions.close()
