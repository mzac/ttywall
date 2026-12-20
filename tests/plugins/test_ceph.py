"""ceph plugin against a fake Prometheus module page (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.promtext import FakeMetrics, ceph_page
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.ceph import CephPlugin

NOW = 1_800_000_000.0


@pytest.fixture
async def fake():
    f = FakeMetrics(ceph_page())
    await f.start()
    yield f
    await f.stop()


async def poll(f: FakeMetrics, token: str | None = None, **config):
    h = Harness(CephPlugin(), {"url": f.url + "/metrics", **config}, {"token": token} if token else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(CephPlugin.config_schema)
    validate_options(CephPlugin, {"id": "c", "type": "ceph", "url": "http://node1.example.net:9283/metrics",
                                  "token_env": "T", "capacity_warn": 70})
    for bad in ({"id": "c", "type": "ceph"}, {"id": "c", "type": "ceph", "url": "http://x", "token": "clear"},
                {"id": "c", "type": "ceph", "url": "http://x", "severity": {"pg": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(CephPlugin, bad)


async def test_healthy(fake):
    snap = await poll(fake)
    k = by_key(snap)
    assert k["health"].severity is Severity.OK and k["health"].detail == "HEALTH_OK"
    assert all(i.severity is Severity.OK for i in snap.items)
    f = snap.facts
    assert f["osd_total"] == 4 and f["osd_up"] == 4 and f["osd_in"] == 4 and f["used_pct"] == pytest.approx(33.33, abs=0.01)
    assert [p["name"] for p in f["pools"]] == ["cephfs_data", "rbd-pool"] and f["pools"][0]["used_pct"] == pytest.approx(80)


async def test_checks_osds_pgs_and_capacity(fake):
    fake.text = ceph_page(status=2, checks={"OSD_DOWN": "HEALTH_WARN", "PG_AVAILABILITY": "HEALTH_ERR"},
                          down=(1,), out=(2,), pgs={"degraded": 12, "inactive": 3, "clean": 100},
                          used=11e12)
    k = by_key(await poll(fake))
    assert k["health"].severity is Severity.CRIT and k["health"].detail == "HEALTH_ERR"
    assert k["check/OSD_DOWN"].severity is Severity.WARN and k["check/PG_AVAILABILITY"].severity is Severity.CRIT
    assert k["osd/osd.1"].severity is Severity.WARN and k["osd/osd.2"].severity is Severity.INFO
    assert k["pg/degraded"].severity is Severity.WARN and k["pg/degraded"].detail == "12 of 128"
    assert k["pg/inactive"].severity is Severity.CRIT
    assert k["capacity"].severity is Severity.CRIT
    snap = await poll(fake, severity={"osd_down": "crit", "pg": "info"}, capacity_crit=0, capacity_warn=0)
    k = by_key(snap)
    assert k["osd/osd.1"].severity is Severity.CRIT and k["pg/degraded"].severity is Severity.INFO
    assert k["capacity"].severity is Severity.OK
    # the capacity widget colours with the configured thresholds (off here)
    assert snap.facts["capacity_warn"] is None and snap.facts["capacity_crit"] is None


async def test_ignored_check_and_old_release_without_detail(fake):
    fake.text = ceph_page(status=1, checks={"OSD_SCRUB_ERRORS": "HEALTH_WARN"})
    k = by_key(await poll(fake, ignore_checks=["osd_scrub_errors"]))
    assert k["health"].severity is Severity.OK and "check/OSD_SCRUB_ERRORS" not in k
    fake.text = ceph_page(status=1)
    assert by_key(await poll(fake))["health"].severity is Severity.WARN


async def test_token_and_wrong_token_without_leak(fake, caplog):
    caplog.set_level(logging.DEBUG)
    fake.token = "synthetic-ceph-token-0001"
    assert (await poll(fake, token=fake.token)).facts["osd_total"] == 4
    with pytest.raises(AuthError) as e:
        await poll(fake, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_states(fake):
    url = fake.url + "/metrics"
    fake.token = "x"
    async with scheduled(Clock(), {"id": "c", "type": "ceph", "url": url, "token_env": "CE_T"}, {"CE_T": "bad"}) as store:
        await wait_state(store, "c", SourceState.AUTH_FAILED)
    await fake.stop()
    async with scheduled(Clock(), {"id": "c", "type": "ceph", "url": url}, {}) as store:
        await wait_state(store, "c", SourceState.FAILED)
        assert not store.view("c").items


async def test_malformed_answers_raise_nothing_invented(fake):
    for raw in ("<html>oops</html>", "", "node_cpu 1\n", 'ceph_health_status{ 1\n', "ceph_health_status abc\n"):
        fake.text = raw
        with pytest.raises(ValueError):
            await poll(fake)
    fake.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(fake)


async def test_only_one_get_and_secret_never_leaks(fake, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-ceph-4242"
    fake.token = marker
    snap = await poll(fake, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert fake.violations == [] and fake.requests == [("GET", "/metrics")]


async def test_test_method(fake):
    h = Harness(CephPlugin(), {"url": fake.url + "/metrics"})
    try:
        assert await h.plugin.test(h.ctx) == "connected; HEALTH_OK, 4 OSDs"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(fake):
    fake.text = ceph_page(status=1, checks={"OSD_DOWN": "HEALTH_WARN", "PG_DEGRADED": "HEALTH_WARN"}, down=(1,),
                          out=(2,), pgs={"degraded": 12, "clean": 116, "backfilling": 4}, used=9.5e12)
    view = view_of(await poll(fake), now=NOW)
    for name in ("health", "osds", "capacity", "problems"):
        check_golden(f"ceph_{name}", CephPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(fake):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(fake)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in CephPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
