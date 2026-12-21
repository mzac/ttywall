"""traefik plugin against the fake Traefik API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.traefik import FakeTraefik
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.traefik import TraefikPlugin

NOW = 1_800_000_000.0


async def poll(fake, secrets=None, **config):
    plugin = TraefikPlugin()
    h = Harness(plugin, {"url": fake.url, **config}, secrets or {})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def run_test(fake):
    plugin = TraefikPlugin()
    h = Harness(plugin, {"url": fake.url})
    try:
        return await plugin.test(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def traefik():
    f = FakeTraefik()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(TraefikPlugin.config_schema)
    validate_options(TraefikPlugin, {"id": "a", "type": "traefik", "url": "https://t.example.com", "interval": 60})
    for bad in ({"id": "a", "type": "traefik"},
                {"id": "a", "type": "traefik", "url": "https://x", "severity": {"error": "boom"}},
                {"id": "a", "type": "traefik", "url": "https://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TraefikPlugin, bad)
    assert TraefikPlugin.api == 1 and set(TraefikPlugin.secrets) == {"token", "password"}


async def test_healthy_has_no_items(traefik):
    snap = await poll(traefik)
    assert snap.items == () and snap.facts["routers_total"] == 2 and snap.facts["services_total"] == 2
    assert snap.facts["problems"] == 0 and traefik.violations == []


async def test_problems_appear_and_clear(traefik):
    traefik.data["routers"][1] = {"name": "api@docker", "status": "disabled",
                                  "error": ["the service \"gone@docker\" does not exist"]}
    traefik.data["routers"].append({"name": "old@file", "status": "warning"})
    traefik.data["services"][0]["serverStatus"] = {"http://192.0.2.10:80": "DOWN", "http://192.0.2.11:80": "UP"}
    traefik.data["middlewares"][0] = {"name": "auth@file", "status": "disabled", "error": ["bad config"]}
    snap = await poll(traefik)
    k = by_key(snap)
    assert set(k) == {"router:api@docker", "router:old@file", "service:web@docker", "middleware:auth@file"}
    assert k["router:api@docker"].severity is Severity.WARN and "gone@docker" in k["router:api@docker"].detail
    assert "1/2 servers down" in k["service:web@docker"].detail
    assert snap.facts["routers_problems"] == 2 and snap.facts["entries"][0]["state"] == "error"
    assert by_key(await poll(traefik, severity={"error": "crit"}))["router:api@docker"].severity is Severity.CRIT
    assert "router:old@file" not in by_key(await poll(traefik, ignore=["*@file"]))
    traefik.data["routers"][1] = {"name": "api@docker", "status": "enabled"}
    assert "router:api@docker" not in by_key(await poll(traefik))


async def test_pagination(traefik):
    traefik.data["routers"] = [{"name": f"r{n}@docker", "status": "warning" if n == 7 else "enabled"}
                               for n in range(12)]
    traefik.page_size = 5
    snap = await poll(traefik)
    assert snap.facts["routers_total"] == 12 and set(by_key(snap)) == {"router:r7@docker"}


async def test_errors_and_auth(traefik, caplog):
    caplog.set_level(logging.DEBUG)
    for raw in ("<html>x</html>", '{"a": 1}', '[1, 2]x'):
        traefik.raw = raw
        with pytest.raises(ValueError):
            await poll(traefik)
    traefik.raw = None
    traefik.status_override = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(traefik)
    traefik.status_override, traefik.token = None, "synthetic-token-1"
    with pytest.raises(AuthError):
        await poll(traefik, {"token": "wrong-marker-token-9999"})
    assert "wrong-marker-token-9999" not in caplog.text
    assert (await poll(traefik, {"token": "synthetic-token-1"})).facts["routers_total"] == 2
    assert traefik.violations == []


async def test_tcp_udp_and_server_url_credentials(traefik):
    traefik.tcp = {"routers": [{"name": "db@file", "status": "disabled", "error": ["bad rule"]}]}
    traefik.data["services"][0]["serverStatus"] = {"http://u:synthetic-pw@192.0.2.10:80": "DOWN"}
    snap = await poll(traefik, tcp_udp=True, severity={"error": "crit"})
    k = by_key(snap)
    assert set(k) == {"tcp router:db@file", "service:web@docker"}
    assert "synthetic-pw" not in k["service:web@docker"].detail and "192.0.2.10" in k["service:web@docker"].detail
    assert snap.facts["entries"][0]["name"] == "db@file" and snap.facts["entries"][0]["severity"] == "crit"
    assert not any(p.startswith("/api/udp/middlewares") for p in traefik.paths)
    assert "/api/tcp/middlewares" in traefik.paths  # 404 there (old Traefik) is not an error
    assert not any(p.startswith("/api/tcp") for p in traefik.paths[:3])
    traefik.paths.clear()
    await poll(traefik)
    assert all(p.startswith("/api/http/") for p in traefik.paths)


async def test_test_method(traefik):
    assert await run_test(traefik) == "connected; 2 routers"


async def test_widget_golden_frames(traefik):
    traefik.data["routers"][1] = {"name": "api@docker", "status": "disabled", "error": ["service gone"]}
    traefik.data["services"][0]["serverStatus"] = {"http://192.0.2.10:80": "DOWN"}
    view = view_of(await poll(traefik), now=NOW)
    for wn in ("summary", "entries", "problems"):
        check_golden(f"traefik_{wn}", TraefikPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(traefik):
    from ttywall.render.term import LINUX

    snap = await poll(traefik)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in TraefikPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_unreachable_raises(traefik):
    await traefik.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(traefik)
