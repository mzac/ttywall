"""gatus plugin against the fake Gatus API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.uptime import FakeGatus
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.gatus import GatusPlugin

NOW = 1_800_000_000.0
SEC = {}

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
async def gatus():
    f = FakeGatus()
    await f.start()
    yield f
    await f.stop()



def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(GatusPlugin.config_schema)
    validate_options(GatusPlugin, {"id": "a", "type": "gatus", "url": "https://x.example.com", "interval": 30})
    for bad in ({"id": "a", "type": "gatus"},
                {"id": "a", "type": "gatus", "url": "https://x", "severity": {"down": "boom"}},
                {"id": "a", "type": "gatus", "url": "https://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(GatusPlugin, bad)
    assert GatusPlugin.api == 1 and set(GatusPlugin.secrets) == {"token"}

async def test_gatus_down_and_failure_detail(gatus):
    gatus.endpoints[1] = gatus.ep("core", "web", False)
    snap = await poll(GatusPlugin(), gatus)
    k = by_key(snap)
    assert k["core/web"].severity is Severity.CRIT and "STATUS" in k["core/web"].detail
    assert k["core/dns"].severity is Severity.OK and k["core/dns"].detail == "12.5 ms"
    assert snap.facts["down"] == 1 and snap.facts["monitors"][0]["name"] == "core/web"
    assert by_key(await poll(GatusPlugin(), gatus, severity={"down": "warn"}))["core/web"].severity is Severity.WARN


async def test_gatus_groups_filter_new_endpoint_and_latest_result(gatus):
    snap = await poll(GatusPlugin(), gatus, groups=["back*"])
    assert set(by_key(snap)) == {"backup/nightly"}
    gatus.endpoints.append({"name": "fresh", "group": "core", "key": "core_fresh", "results": []})
    assert by_key(await poll(GatusPlugin(), gatus))["core/fresh"].severity is Severity.OK
    gatus.endpoints = [gatus.ep("g", f"e{n}", n != 250) for n in range(260)]
    snap = await poll(GatusPlugin(), gatus)
    assert snap.facts["total"] == 260 and snap.facts["down"] == 1
    assert "pageSize=1" in gatus.requests[-1][1] and len(gatus.requests) == 3  # one request per poll
    # the newest result decides: an endpoint that failed earlier but passes now is up, and the other way round
    older_bad = gatus.ep("g", "flappy", False)["results"][0]
    newer_ok = gatus.ep("g", "flappy", True)["results"][0]
    gatus.endpoints = [{"name": "flappy", "group": "g", "key": "g_flappy", "results": [older_bad, newer_ok]},
                       {"name": "broke", "group": "g", "key": "g_broke", "results": [newer_ok, older_bad]}]
    k = by_key(await poll(GatusPlugin(), gatus))
    assert k["g/flappy"].severity is Severity.OK and k["g/broke"].severity is Severity.CRIT


async def test_gatus_errors_and_auth(gatus, caplog):
    caplog.set_level(logging.DEBUG)
    for raw in ("<html>x</html>", '{"a": 1}', '[{"name": "x", "results": [{"success": "yes"}]}]'):
        gatus.raw = raw
        with pytest.raises(ValueError):
            await poll(GatusPlugin(), gatus)
    gatus.raw = None
    gatus.status_override = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(GatusPlugin(), gatus)
    gatus.status_override, gatus.token = None, "synthetic-token-1"
    with pytest.raises(AuthError):
        await poll(GatusPlugin(), gatus, {"token": "wrong-marker-token-9999"})
    assert "wrong-marker-token-9999" not in caplog.text
    assert (await poll(GatusPlugin(), gatus, {"token": "synthetic-token-1"})).facts["total"] == 3
    gatus.token = None
    assert gatus.violations == []


async def test_gatus_test_method(gatus):
    assert await run_test(GatusPlugin(), gatus) == "connected; 3 endpoints"


async def test_widget_golden_frames(gatus):
    gatus.endpoints[1] = gatus.ep("core", "web", False)
    view = view_of(await poll(GatusPlugin(), gatus, SEC), now=NOW)
    for wn in ("summary", "monitors", "problems"):
        check_golden(f"gatus_{wn}", GatusPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(gatus):
    from ttywall.render.term import LINUX

    snap = await poll(GatusPlugin(), gatus, SEC)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in GatusPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(GatusPlugin.widgets["monitors"]({"only_problems": True, "max": 2}), view, 80, 24, LINUX)


async def test_gatus_problem_clears_and_unreachable_raises(gatus):
    gatus.endpoints[0] = gatus.ep("core", "dns", False)
    assert by_key(await poll(GatusPlugin(), gatus))["core/dns"].severity is Severity.CRIT
    gatus.endpoints[0] = gatus.ep("core", "dns", True)
    assert by_key(await poll(GatusPlugin(), gatus))["core/dns"].severity is Severity.OK
    await gatus.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(GatusPlugin(), gatus)
