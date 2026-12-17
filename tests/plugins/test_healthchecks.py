"""healthchecks plugin against the fake Healthchecks API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.uptime import FakeHealthchecks
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.healthchecks import HealthchecksPlugin

NOW = 1_800_000_000.0
HC = "synthetic-hc-key-0001"
SEC = {"api_key": HC}

async def poll(plugin, fake, secrets=None, **config):
    h = Harness(plugin, {"url": fake.url, **config}, secrets or {})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def run_test(plugin, fake, secrets=None, **config):
    h = Harness(plugin, {"url": fake.url, **config}, secrets or {})
    try:
        return await plugin.test(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def hc():
    f = FakeHealthchecks()
    await f.start()
    yield f
    await f.stop()



def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(HealthchecksPlugin.config_schema)
    validate_options(HealthchecksPlugin, {"id": "a", "type": "healthchecks", "url": "https://x.example.com", "interval": 30})
    for bad in ({"id": "a", "type": "healthchecks"},
                {"id": "a", "type": "healthchecks", "url": "https://x", "severity": {"down": "boom"}},
                {"id": "a", "type": "healthchecks", "url": "https://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(HealthchecksPlugin, bad)
    validate_options(HealthchecksPlugin, {"id": "a", "type": "healthchecks", "url": "https://x", "api_key_file": "/k"})
    assert set(HealthchecksPlugin.secrets) == {"api_key"}

async def test_healthchecks_states(hc):
    hc.checks[0]["status"] = "down"
    hc.checks.append({"name": "late", "status": "grace", "last_ping": "2026-01-01T09:00:00Z", "tags": ""})
    hc.checks.append({"name": "off", "status": "paused", "last_ping": None, "tags": ""})
    hc.checks.append({"name": "fresh", "status": "new", "last_ping": None, "tags": ""})
    k = by_key(await poll(HealthchecksPlugin(now=lambda: 1_767_261_600.0 + 7200), hc, SEC))
    assert (k["backup"].severity, k["late"].severity, k["off"].severity, k["fresh"].severity,
            k["report"].severity) == (Severity.CRIT, Severity.WARN, Severity.INFO, Severity.OK, Severity.OK)
    assert "last ping 2h ago" in k["backup"].detail and k["off"].detail == "paused"
    k = by_key(await poll(HealthchecksPlugin(), hc, SEC, severity={"grace": "crit", "paused": "ok"}))
    assert k["late"].severity is Severity.CRIT and k["off"].severity is Severity.OK


async def test_healthchecks_tag_filter_and_test(hc):
    snap = await poll(HealthchecksPlugin(), hc, SEC, tags=["prod"])
    assert set(by_key(snap)) == {"backup"}
    hc.checks[1]["tags"] = "c++ r&d"  # tags are sent percent-encoded, not cut or turned into spaces
    assert set(by_key(await poll(HealthchecksPlugin(), hc, SEC, tags=["c++", "r&d"]))) == {"report"}
    hc.checks[1]["tags"] = ""
    assert await run_test(HealthchecksPlugin(), hc, SEC) == "connected; 2 checks"


async def test_healthchecks_wrong_key_malformed_and_read_only(hc, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(HealthchecksPlugin(), hc, {"api_key": "wrong-marker-key-9999"})
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text
    for raw in ("<html>x</html>", "[]", '{"checks": [{"name": "a", "status": "weird"}]}', '{"checks": 3}'):
        hc.raw = raw
        with pytest.raises(ValueError):
            await poll(HealthchecksPlugin(), hc, SEC)
    hc.raw, hc.status_override = None, 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(HealthchecksPlugin(), hc, SEC)
    with pytest.raises(Exception):  # the secret is required
        await poll(HealthchecksPlugin(), hc)
    assert hc.violations == [] and {m for m, _ in hc.requests} == {"GET"}


async def test_widget_golden_frames(hc):
    hc.checks[0].update(status="grace", last_ping="2027-01-15T07:20:00+00:00")
    hc.checks.append({"name": "off", "status": "paused", "last_ping": None, "tags": ""})
    view = view_of(await poll(HealthchecksPlugin(now=lambda: NOW), hc, SEC), now=NOW)
    for wn in ("summary", "monitors", "problems"):
        check_golden(f"healthchecks_{wn}", HealthchecksPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(hc):
    from ttywall.render.term import LINUX

    snap = await poll(HealthchecksPlugin(), hc, SEC)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in HealthchecksPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(HealthchecksPlugin.widgets["monitors"]({"only_problems": True, "max": 2}), view, 80, 24, LINUX)


async def test_healthchecks_problem_clears_and_unreachable_raises(hc):
    hc.checks[0]["status"] = "down"
    assert by_key(await poll(HealthchecksPlugin(), hc, SEC))["backup"].severity is Severity.CRIT
    hc.checks[0]["status"] = "up"
    assert by_key(await poll(HealthchecksPlugin(), hc, SEC))["backup"].severity is Severity.OK
    await hc.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(HealthchecksPlugin(), hc, SEC)
