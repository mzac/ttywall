"""technitium plugin against the fake Technitium DNS Server (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.technitium import FakeTechnitium
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.technitium import TechnitiumPlugin

TOKEN = "synthetic-technitium-token-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def tn():
    f = FakeTechnitium()
    await f.start()
    yield f
    await f.stop()


def mk(tn, token=TOKEN, now=lambda: NOW, **config):
    return Harness(TechnitiumPlugin(now=lambda: now()), {"url": tn.url, **config}, {"token": token})


async def poll(tn, token=TOKEN, **config):
    h = mk(tn, token, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def logs(caplog) -> str:
    """Our logs; the fake server's own access log (it sees the query string by design) is not ours."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(TechnitiumPlugin.config_schema)
    validate_options(TechnitiumPlugin, {"id": "t", "type": "technitium", "url": "https://dns.example.com:53443",
                                        "token_file": "/run/secrets/t", "interval": 60})
    for bad in ({"id": "t", "type": "technitium"}, {"id": "t", "type": "technitium", "url": "https://x", "token": "c"},
                {"id": "t", "type": "technitium", "url": "https://x", "stats_range": "Forever"},
                {"id": "t", "type": "technitium", "url": "https://x", "severity": {"zone_expired": "boom"}},
                {"id": "t", "type": "technitium", "url": "https://x", "severity": {"dns_down": "crit"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TechnitiumPlugin, bad)
    assert TechnitiumPlugin.api == 1 and set(TechnitiumPlugin.secrets) == {"token"}


async def test_healthy(tn):
    snap = await poll(tn)
    assert all(i.severity is Severity.OK for i in snap.items) and {i.key for i in snap.items} == {"dns", "protection"}
    f = snap.facts
    assert (f["queries"], f["blocked"], f["blocked_pct"], f["clients"], f["zones"]) == (12000, 3000, 25.0, 14, 2)
    assert f["running"] and f["protection"] and f["version"] == "13.0-synthetic" and "top_blocked" not in f
    assert tn.violations == [] and {m for m, _ in tn.requests} == {"GET"}
    assert any("type=LastHour" in q for _, q in tn.requests)


async def test_options_stats_range_top_blocked_and_zones_off(tn):
    snap = await poll(tn, top_blocked=True, stats_range="LastDay", check_zones=False)
    assert snap.facts["top_blocked"] == "ads.example.net" and "zones" not in snap.facts
    assert any("type=LastDay" in q for _, q in tn.requests) and not any("zones" in q for _, q in tn.requests)


async def test_blocking_disabled_warns_then_critical_and_clears(tn):
    t = [NOW]
    h = mk(tn, now=lambda: t[0])
    try:
        tn.settings["enableBlocking"] = False
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.WARN
        t[0] += 3700
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.CRIT
        tn.settings["enableBlocking"] = True
        assert by_key(await h.plugin.poll(h.ctx))["protection"].severity is Severity.OK
    finally:
        await h.sessions.close()


async def test_timed_pause_says_when_blocking_returns(tn):
    tn.settings.update(enableBlocking=False, temporaryDisableBlockingTill="2027-01-15T08:10:00Z")
    # NOW = 2027-01-15T08:00:00Z
    p = by_key(await poll(tn))["protection"]
    assert p.severity is Severity.WARN and "back on in 10m" in p.detail


async def test_zone_problems_appear_and_clear(tn):
    tn.zones.append({"name": "old.example.org", "type": "Secondary", "isExpired": True})
    tn.zones.append({"name": "sync.example.org", "type": "Secondary", "syncFailed": True})
    tn.zones.append({"name": "ntf.example.org", "type": "Primary", "notifyFailed": True})
    tn.zones.append({"name": "off.example.org", "type": "Secondary", "isExpired": True, "disabled": True})
    tn.zones.append({"name": "localhost", "type": "Primary", "internal": True, "notifyFailed": True})
    snap = await poll(tn)
    items = by_key(snap)
    assert items["zone:old.example.org"].severity is Severity.CRIT
    assert items["zone:sync.example.org"].severity is Severity.WARN
    assert items["zone:ntf.example.org"].severity is Severity.WARN
    assert "zone:off.example.org" not in items and "zone:localhost" not in items
    assert snap.facts["zones_problem"] == 3 and snap.facts["zones"] == 5
    snap = await poll(tn, severity={"zone_expired": "warn"})
    assert by_key(snap)["zone:old.example.org"].severity is Severity.WARN
    tn.zones[:] = tn.zones[:2]
    assert {i.key for i in (await poll(tn)).items} == {"dns", "protection"}


async def test_wrong_token_is_an_auth_error_without_the_secret(tn, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(tn, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + logs(caplog)


async def test_access_denied_is_an_auth_error(tn):
    tn.api_status, tn.error_message = "error", "Access was denied."
    with pytest.raises(AuthError):
        await poll(tn)


async def test_scheduler_shows_auth_failed(tn, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "tn", "type": "technitium", "url": tn.url, "token_env": "TN_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"TN_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "tn", SourceState.AUTH_FAILED)
        assert "wrong-marker-token-9999" not in (store.view("tn").status.last_error or "") + logs(caplog)


async def test_unreachable_is_failed_and_the_token_is_not_in_the_error(tn):
    url = tn.url
    await tn.stop()
    cfg = {"id": "tn", "type": "technitium", "url": url, "token_env": "TN_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"TN_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "tn", SourceState.FAILED)
        err = store.view("tn").status.last_error or ""
        assert err and TOKEN not in err and not store.view("tn").items


async def test_malformed_answer_raises_nothing_invented(tn):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"status": "ok"}', '{"status": "ok", "response": {}}'):
        tn.raw = raw
        with pytest.raises(ValueError):
            await poll(tn)
    tn.raw = None
    tn.api_status = "error"
    with pytest.raises(ValueError):
        await poll(tn)
    tn.api_status = None
    tn.stats["stats"]["totalQueries"] = "many"
    with pytest.raises(ValueError):
        await poll(tn)


async def test_http_error_is_a_connection_failure(tn):
    tn.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(tn)


async def test_only_reads_and_secret_never_leaks(tn, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-tn-4242"
    tn.token = marker
    snap = await poll(tn, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + logs(caplog)
    assert marker not in blob
    assert tn.violations == [] and {m for m, _ in tn.requests} == {"GET"}


async def test_test_method(tn):
    h = mk(tn)
    try:
        assert await h.plugin.test(h.ctx) == "connected; Technitium DNS 13.0-synthetic"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(tn):
    tn.settings["enableBlocking"] = False
    tn.zones.append({"name": "old.example.org", "type": "Secondary", "isExpired": True})
    view = view_of(await poll(tn, top_blocked=True), now=NOW)
    for name in ("summary", "redundancy", "problems"):
        check_golden(f"technitium_{name}", TechnitiumPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(tn):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(await poll(tn), state=SourceState.STALE, age=300), view_of(await poll(tn), now=NOW)):
        for w in TechnitiumPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
