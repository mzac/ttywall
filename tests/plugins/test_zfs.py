"""zfs plugin against fake exporter pages (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.promtext import FakeMetrics, node_exporter_page, zfs_exporter_page
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.zfs import ZfsPlugin

NOW = 1_800_000_000.0
T = 1e12


@pytest.fixture
async def fake():
    f = FakeMetrics(zfs_exporter_page({"tank": (0, 10 * T, 4 * T), "backup": (0, 20 * T, 5 * T)}))
    await f.start()
    yield f
    await f.stop()


async def poll(f: FakeMetrics, token: str | None = None, **config):
    h = Harness(ZfsPlugin(), {"url": f.url + "/metrics", **config}, {"token": token} if token else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(ZfsPlugin.config_schema)
    validate_options(ZfsPlugin, {"id": "z", "type": "zfs", "url": "http://node1.example.net:9134/metrics", "token_env": "T"})
    for bad in ({"id": "z", "type": "zfs"}, {"id": "z", "type": "zfs", "url": "http://x", "token": "clear"},
                {"id": "z", "type": "zfs", "url": "http://x", "severity": {"degraded": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ZfsPlugin, bad)


async def test_healthy_pools(fake):
    snap = await poll(fake)
    assert all(i.severity is Severity.OK for i in snap.items) and snap.facts["pool_count"] == 2
    assert by_key(snap)["pool/tank"].detail == "ONLINE, 40% used"


async def test_states_capacity_and_options(fake):
    fake.text = zfs_exporter_page({"tank": (1, 10 * T, 4 * T), "backup": (0, 20 * T, 18.5 * T), "scratch": (2, T, 0),
                                   "old": (3, T, 0), "full": (0, 10 * T, 8.5 * T)})
    k = by_key(await poll(fake))
    assert k["pool/tank"].severity is Severity.CRIT and k["pool/tank"].detail.startswith("DEGRADED")
    assert k["pool/backup"].severity is Severity.CRIT and "92% full" in k["pool/backup"].detail
    assert k["pool/scratch"].severity is Severity.CRIT and k["pool/old"].severity is Severity.CRIT
    assert k["pool/full"].severity is Severity.WARN
    k = by_key(await poll(fake, ignore=["old"], capacity_warn=0, capacity_crit=0,
                          severity={"degraded": "warn", "faulted": "warn"}))
    assert "pool/old" not in k and k["pool/tank"].severity is Severity.WARN and k["pool/backup"].severity is Severity.OK
    assert k["pool/scratch"].severity is Severity.WARN


async def test_readonly_pool_warns(fake):
    fake.text = fake.text.replace('zfs_pool_readonly{pool="tank"} 0', 'zfs_pool_readonly{pool="tank"} 1')
    k = by_key(await poll(fake))
    assert k["pool/tank"].severity is Severity.WARN and "read-only" in k["pool/tank"].detail


async def test_node_exporter_states(fake):
    fake.text = node_exporter_page({"tank": "online", "mirror": "degraded", "x": "suspended"})
    snap = await poll(fake)
    k = by_key(snap)
    assert k["pool/tank"].severity is Severity.OK and k["pool/mirror"].severity is Severity.CRIT
    assert k["pool/x"].severity is Severity.CRIT and snap.facts["unhealthy"] == 2
    assert snap.facts["pools"][0]["used_pct"] is None


async def test_token_and_wrong_token_without_leak(fake, caplog):
    caplog.set_level(logging.DEBUG)
    fake.token = "synthetic-zfs-token-0001"
    assert (await poll(fake, token=fake.token)).facts["pool_count"] == 2
    with pytest.raises(AuthError) as e:
        await poll(fake, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text


async def test_scheduler_unreachable_is_failed(fake):
    url = fake.url + "/metrics"
    await fake.stop()
    async with scheduled(Clock(), {"id": "z", "type": "zfs", "url": url}, {}) as store:
        await wait_state(store, "z", SourceState.FAILED)
        assert not store.view("z").items


async def test_malformed_answers_raise(fake):
    for raw in ("<html>oops</html>", "", "node_cpu 1\n", "zfs_pool_health{pool=tank} 1\n"):
        fake.text = raw
        with pytest.raises(ValueError):
            await poll(fake)
    fake.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(fake)


async def test_only_one_get_and_secret_never_leaks(fake, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-zfs-4242"
    fake.token = marker
    snap = await poll(fake, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob and fake.violations == [] and fake.requests == [("GET", "/metrics")]


async def test_test_method(fake):
    h = Harness(ZfsPlugin(), {"url": fake.url + "/metrics"})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 2 pools"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(fake):
    fake.text = zfs_exporter_page({"tank": (1, 10 * T, 4 * T), "backup": (0, 20 * T, 18.5 * T), "fast": (0, 2 * T, 0.5 * T)})
    view = view_of(await poll(fake), now=NOW)
    for name in ("pools", "problems"):
        check_golden(f"zfs_{name}", ZfsPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(fake):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(fake)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in ZfsPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_capacity_severity_kept_apart_from_state(fake):
    fake.text = zfs_exporter_page({"tank": (1, 10 * T, 9.5 * T), "fast": (1, 10 * T, 1 * T)})
    pools = {p["name"]: p for p in (await poll(fake)).facts["pools"]}
    assert pools["tank"]["cap_severity"] == "crit" and pools["fast"]["cap_severity"] == "ok"
    assert pools["tank"]["severity"] == pools["fast"]["severity"] == "crit"
