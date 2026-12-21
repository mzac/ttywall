"""portainer plugin against the fake Portainer API (synthetic data only)."""

from __future__ import annotations

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.portainer import KEY, FakePortainer
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.portainer import PortainerPlugin


@pytest.fixture
async def pt():
    f = FakePortainer()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, key=KEY, **config):
    h = Harness(PortainerPlugin(), {"url": fake.url, **config}, {"api_key": key})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(PortainerPlugin.config_schema)
    validate_options(PortainerPlugin, {"id": "a", "type": "portainer", "url": "https://p.example.net:9443"})
    for bad in ({"id": "a", "type": "portainer"}, {"id": "a", "type": "portainer", "url": "http://x", "bogus": 1},
                {"id": "a", "type": "portainer", "url": "http://x", "exited": "loud"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PortainerPlugin, bad)
    assert set(PortainerPlugin.secrets) == {"api_key"}


async def test_severities(pt):
    it = by_key(await poll(pt))
    sev = {k: i.severity for k, i in it.items()}
    assert sev["environment/1"] == Severity.OK and sev["environment/3"] == Severity.CRIT
    assert "environment/4" not in sev  # Kubernetes environments are not read
    assert sev["container/1/web"] == Severity.OK and sev["container/1/api"] == Severity.WARN
    assert sev["container/1/worker"] == Severity.CRIT and sev["container/1/batch"] == Severity.WARN
    assert sev["container/1/migrate"] == Severity.OK and sev["container/1/held"] == Severity.WARN
    assert it["environment/3"].detail == "environment is down"
    assert "code 2" in it["container/1/batch"].detail


async def test_facts(pt):
    f = (await poll(pt)).facts
    assert (f["environments"], f["down"], f["running"], f["unhealthy"], f["restarting"], f["stopped"]) == (3, 1, 3, 1, 1, 3)
    assert f["containers"][0]["sev"] == int(Severity.CRIT)


async def test_problems_clear(pt):
    pt.envs[2]["Status"] = 1
    pt.containers[1] = [c for c in pt.containers[1] if c["Names"][0] in ("/web", "/migrate")]
    snap = await poll(pt)
    assert all(i.severity == Severity.OK for i in snap.items)


async def test_options(pt):
    it = by_key(await poll(pt, ignore=["work*", "ba?ch"], exited="info"))
    assert it["container/1/worker"].severity == Severity.OK and it["container/1/batch"].severity == Severity.OK
    it = by_key(await poll(pt, exited="info"))
    assert it["container/1/batch"].severity == Severity.INFO
    assert by_key(await poll(pt, exited="ignore"))["container/1/batch"].severity == Severity.OK
    snap = await poll(pt, environments=["node2"])
    assert set(by_key(snap)) == {"environment/2", "container/2/db"}


async def test_environment_without_access_does_not_fail_the_poll(pt):
    pt.forbidden_envs.add(2)
    it = by_key(await poll(pt))
    assert it["environment/2"].severity == Severity.WARN and it["container/1/worker"].severity == Severity.CRIT


async def test_read_only_and_paths(pt):
    await poll(pt)
    assert pt.requests and {m for m, _ in pt.requests} == {"GET"} and not pt.violations


async def test_wrong_credentials_is_auth_failed(pt):
    with pytest.raises(AuthError):
        await poll(pt, key="wrong")


async def test_http_error_and_garbage(pt):
    pt.status_override = 500
    with pytest.raises(ConnectionError):
        await poll(pt)
    pt.status_override = None
    pt.raw = "not json"
    with pytest.raises(ValueError):
        await poll(pt)
    pt.raw = '{"a": 1}'
    with pytest.raises(ValueError):
        await poll(pt)


async def test_malformed_entries_do_not_crash(pt):
    pt.envs = [{"Id": "x"}, 5, {"Id": 1, "Name": "n\x1b[1m", "Type": 1, "Status": 1}]
    pt.containers[1] = [{"Id": "zz", "Names": "x", "State": 5}, {"Id": "c1", "Names": ["/a\x1b[31mb"], "State": "running"}]
    snap = await poll(pt)
    assert any(i.title == "a[31mb" for i in snap.items)


async def test_unreachable_raises(pt):
    await pt.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(pt)


async def test_test_method(pt):
    h = Harness(PortainerPlugin(), {"url": pt.url}, {"api_key": KEY})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 3 Docker environments"
    finally:
        await h.sessions.close()


async def test_widgets_golden(pt):
    view = view_of(await poll(pt))
    for wn in ("summary", "containers", "problems"):
        check_golden(f"portainer_{wn}", PortainerPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(pt):
    from ttywall.render.term import LINUX
    snap = await poll(pt)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in PortainerPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (160, 45), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(PortainerPlugin.widgets["containers"]({"max": 2, "problems_only": True}), view, 80, 24, LINUX)


async def test_secret_leak(pt, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    snap = await poll(pt)
    with pytest.raises(AuthError):
        await poll(pt, key="ptr_other_marker")
    assert KEY not in repr(snap) and KEY not in caplog.text and "ptr_other_marker" not in caplog.text
