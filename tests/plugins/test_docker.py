"""docker plugin against the fake socket proxy (synthetic data only)."""

from __future__ import annotations

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.docker import NOW, FakeDocker, container
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.docker import DockerPlugin


@pytest.fixture
async def dk():
    f = FakeDocker()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, **config):
    h = Harness(DockerPlugin(now=lambda: NOW), {"url": fake.url, **config})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(DockerPlugin.config_schema)
    validate_options(DockerPlugin, {"id": "a", "type": "docker", "url": "http://p.example.net:2375"})
    for bad in ({"id": "a", "type": "docker"}, {"id": "a", "type": "docker", "url": "http://x", "bogus": 1},
                {"id": "a", "type": "docker", "url": "http://x", "restart_warn": -1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(DockerPlugin, bad)
    assert not DockerPlugin.secrets


async def test_severities(dk):
    snap = await poll(dk)
    it = by_key(snap)
    sev = {k.split("/", 1)[-1]: i.severity for k, i in it.items()}
    assert sev == {"host": Severity.OK, "web": Severity.OK, "db": Severity.OK, "api": Severity.WARN,
                   "worker": Severity.CRIT, "cache": Severity.CRIT, "batch": Severity.INFO, "migrate": Severity.OK,
                   "flappy": Severity.WARN}
    assert "restarting loop" in it["container/worker"].detail and "137" in it["container/cache"].detail
    assert "7 restarts" in it["container/flappy"].detail
    f = snap.facts
    assert (f["running"], f["unhealthy"], f["restarting"], f["stopped"]) == (4, 1, 1, 3)
    assert f["host"] == "node1" and f["version"] == "27.3.1" and f["cpus"] == 4
    assert f["containers"][0]["sev"] == int(Severity.CRIT)


async def test_problems_clear(dk):
    for c in dk.containers:
        if c["list"]["Names"][0] in ("/worker", "/cache", "/api", "/flappy"):
            c["list"]["State"] = c["inspect"]["State"]["Status"] = "running"
            c["inspect"]["State"]["Restarting"] = False
            c["inspect"]["State"].pop("Health", None)
            c["inspect"]["RestartCount"] = 0
    snap = await poll(dk)
    assert all(i.severity == Severity.OK for k, i in by_key(snap).items() if k != "container/batch")


async def test_restart_warn_zero_and_window(dk):
    assert by_key(await poll(dk, restart_warn=0))["container/flappy"].severity == Severity.OK
    assert by_key(await poll(dk, restart_window=60))["container/flappy"].severity == Severity.OK


async def test_ignore_patterns(dk):
    it = by_key(await poll(dk, ignore=["work*", "cache", "ba?ch"]))
    assert it["container/worker"].severity == Severity.OK and it["container/cache"].severity == Severity.OK
    assert it["container/batch"].severity == Severity.OK and it["container/api"].severity == Severity.WARN


async def test_on_failure_clean_exit_and_dead_and_paused(dk):
    dk.containers = [container("b1" * 32, "job", "exited", "Exited (0)", policy="on-failure", code=0),
                     container("b2" * 32, "gone", "dead", "Dead"),
                     container("b3" * 32, "held", "paused", "Up (Paused)")]
    sev = {k: i.severity for k, i in by_key(await poll(dk)).items()}
    assert sev["container/job"] == Severity.OK and sev["container/gone"] == Severity.CRIT
    assert sev["container/held"] == Severity.WARN


async def test_container_removed_before_inspect(dk):
    """A short-lived container listed but gone by its inspect (404) must not fail the poll."""
    real = dk.handle

    async def handle(request):
        if request.path == f"/containers/{'a7' * 32}/json":
            from aiohttp import web
            return web.json_response({"message": "no such container"}, status=404)
        return await real(request)
    dk.handle = handle
    it = by_key(await poll(dk))
    assert it["container/migrate"].severity == Severity.OK and it["container/worker"].severity == Severity.CRIT


async def test_no_containers(dk):
    dk.containers = []
    snap = await poll(dk)
    assert set(by_key(snap)) == {"host"} and snap.facts["running"] == 0


async def test_read_only_and_paths(dk):
    await poll(dk)
    assert dk.requests and {m for m, _ in dk.requests} == {"GET"} and not dk.violations
    assert not any("exec" in p or "logs" in p or "export" in p for _, p in dk.requests)


async def test_proxy_refusal_is_auth_failed(dk):
    dk.deny = True
    with pytest.raises(AuthError, match="CONTAINERS=1"):
        await poll(dk)


async def test_http_error_and_garbage(dk):
    dk.status_override = 500
    with pytest.raises(ConnectionError):
        await poll(dk)
    dk.status_override = None
    dk.raw = "not json"
    with pytest.raises(ValueError):
        await poll(dk)
    dk.raw = '{"a": 1}'
    with pytest.raises(ValueError):
        await poll(dk)


async def test_malformed_containers_do_not_crash(dk):
    dk.containers = [{"list": {"Id": "zz", "Names": "x", "State": 5}, "inspect": {"Id": "zz"}},
                     {"list": {"Id": "c1" * 32, "Names": ["/a\x1b[31mb"], "State": "running"},
                      "inspect": {"Id": "c1" * 32, "State": "weird", "RestartCount": "many"}}]
    snap = await poll(dk)
    assert any(i.title == "a[31mb" for i in snap.items)


async def test_unreachable_raises(dk):
    await dk.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(dk)


async def test_test_method(dk):
    h = Harness(DockerPlugin(now=lambda: NOW), {"url": dk.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Docker 27.3.1, 8 containers"
    finally:
        await h.sessions.close()


async def test_tls_client_certificate(tmp_path):
    import ssl
    from tests.plugins.fakes.base import self_signed
    sctx, cert = self_signed(tmp_path)
    sctx.verify_mode = ssl.CERT_REQUIRED
    sctx.load_verify_locations(cert)
    f = FakeDocker()
    await f.start(ssl_context=sctx)
    try:
        key = tmp_path / "key.pem"
        snap = await poll(f, ca_file=str(cert), client_cert=str(cert), client_key=str(key))
        assert snap.facts["host"] == "node1"
        with pytest.raises(aiohttp.ClientError):  # no client certificate: the handshake fails
            await poll(f, ca_file=str(cert))
    finally:
        await f.stop()


async def test_widgets_golden(dk):
    view = view_of(await poll(dk), now=NOW)
    for wn in ("summary", "containers", "problems"):
        check_golden(f"docker_{wn}", DockerPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(dk):
    from ttywall.render.term import LINUX
    snap = await poll(dk)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in DockerPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (160, 45), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(DockerPlugin.widgets["containers"]({"max": 2, "problems_only": True}), view, 80, 24, LINUX)


async def test_secret_leak(dk, caplog):
    """The inspect answer carries the container environment: it must reach neither the logs nor the snapshot."""
    import logging
    caplog.set_level(logging.DEBUG)
    snap = await poll(dk)
    dk.deny = True
    with pytest.raises(AuthError):
        await poll(dk)
    assert "must-not-be-read" not in repr(snap) and "must-not-be-read" not in caplog.text
    assert "SYNTHETIC_SECRET_ENV" not in repr(snap)
