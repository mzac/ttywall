"""frigate plugin against the fake Frigate API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.frigate import FakeFrigate, cam
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.frigate import FrigatePlugin

TOKEN = "synthetic-frigate-token-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def fr():
    f = FakeFrigate()
    await f.start()
    yield f
    await f.stop()


class Timed(FrigatePlugin):
    t = NOW

    def _now(self) -> float:
        return self.t


async def poll(fr: FakeFrigate, token: str | None = None, plugin: FrigatePlugin | None = None, **config):
    h = Harness(plugin or FrigatePlugin(), {"url": fr.url, **config}, {"token": token} if token else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(FrigatePlugin.config_schema)
    validate_options(FrigatePlugin, {"id": "f", "type": "frigate", "url": "http://node1.example.net:5000",
                                     "token_env": "FR", "offline_after": 60, "interval": 30})
    for bad in ({"id": "f", "type": "frigate"}, {"id": "f", "type": "frigate", "url": "http://x", "token": "clear"},
                {"id": "f", "type": "frigate", "url": "http://x", "severity": {"storage": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(FrigatePlugin, bad)
    assert FrigatePlugin.api == 1 and set(FrigatePlugin.secrets) == {"token"}


async def test_healthy(fr):
    snap = await poll(fr)
    k = by_key(snap)
    assert set(k) == {"camera/front", "camera/garage", "detector/coral", "storage//media/frigate/recordings"}
    assert all(i.severity is Severity.OK for i in snap.items)
    assert snap.facts["camera_count"] == 2 and snap.facts["version"] == "0.14.1-synthetic"
    assert snap.facts["inference_max"] == 8.5 and snap.facts["storage_max_pct"] == 40


async def test_dead_camera_is_crit_only_after_the_grace_time(fr):
    p = Timed()
    fr.cameras["front"] = cam(0.0)
    k = by_key(await poll(fr, plugin=p))
    assert k["camera/front"].severity is Severity.OK  # just seen at 0 fps
    p.t = NOW + 60
    assert by_key(await poll(fr, plugin=p))["camera/front"].severity is Severity.OK
    p.t = NOW + 125
    k = by_key(await poll(fr, plugin=p))
    assert k["camera/front"].severity is Severity.CRIT and "2 min" in k["camera/front"].detail
    assert k["camera/garage"].severity is Severity.OK
    fr.cameras["front"] = cam(5.0)  # recovers, the clock restarts
    assert by_key(await poll(fr, plugin=p))["camera/front"].severity is Severity.OK
    fr.cameras["front"] = cam(0.0)
    p.t = NOW + 200
    assert by_key(await poll(fr, plugin=p))["camera/front"].severity is Severity.OK


async def test_offline_after_zero_never_alerts_and_severity_mapping(fr):
    p = Timed()
    fr.cameras["front"] = cam(0.0)
    await poll(fr, plugin=p, offline_after=0)
    p.t = NOW + 9999
    assert by_key(await poll(fr, plugin=p, offline_after=0))["camera/front"].severity is Severity.OK
    assert by_key(await poll(fr, plugin=p, severity={"camera_offline": "warn"}))["camera/front"].severity is Severity.WARN


async def test_disabled_and_ignored_cameras_are_not_problems(fr):
    p = Timed()
    fr.cameras["front"] = cam(0.0)
    fr.cameras["garage"] = cam(0.0)
    fr.disabled = {"front"}
    await poll(fr, plugin=p)
    p.t = NOW + 500
    k = by_key(await poll(fr, plugin=p, ignore=["", "x"]))
    assert "camera/front" not in k and k["camera/garage"].severity is Severity.CRIT
    assert "camera/garage" not in by_key(await poll(fr, plugin=p, ignore=["GARAGE"]))


async def test_config_unavailable_still_works(fr):
    for status in (404, 403):
        fr.config_status = status
        assert len((await poll(fr)).items) == 4


async def test_detector_and_storage_thresholds(fr):
    fr.detectors["coral"]["inference_speed"] = 150.0
    fr.storage["/media/frigate/recordings"]["used"] = 920_000.0
    k = by_key(await poll(fr))
    assert k["detector/coral"].severity is Severity.WARN
    assert k["storage//media/frigate/recordings"].severity is Severity.WARN
    fr.storage["/media/frigate/recordings"]["used"] = 990_000.0
    assert by_key(await poll(fr))["storage//media/frigate/recordings"].severity is Severity.CRIT
    k = by_key(await poll(fr, inference_warn=0, warn_usage=0, crit_usage=0))
    assert all(i.severity is Severity.OK for i in k.values())


async def test_bearer_token_custom_header_and_wrong_token(fr, caplog):
    caplog.set_level(logging.DEBUG)
    fr.token = TOKEN
    assert (await poll(fr, token=TOKEN)).facts["camera_count"] == 2
    with pytest.raises(AuthError) as e:
        await poll(fr, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)
    fr.header = "X-Api-Key"
    assert (await poll(fr, token=TOKEN, auth_header="X-Api-Key")).facts["camera_count"] == 2
    with pytest.raises(ValueError):
        await poll(fr, token=TOKEN, auth_header="Bad: header")


async def test_scheduler_shows_auth_failed(fr, caplog):
    caplog.set_level(logging.DEBUG)
    fr.token = TOKEN
    cfg = {"id": "fr", "type": "frigate", "url": fr.url, "token_env": "FR_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"FR_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "fr", SourceState.AUTH_FAILED)
        assert "wrong-marker-token-9999" not in (store.view("fr").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(fr):
    url = fr.url
    await fr.stop()
    async with scheduled(Clock(), {"id": "fr", "type": "frigate", "url": url}, {}) as store:
        await wait_state(store, "fr", SourceState.FAILED)
        assert store.view("fr").status.last_error and not store.view("fr").items


async def test_malformed_answer_raises_nothing_invented(fr):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"cameras": []}', '{"cameras": {"a": 5}}',
                '{"cameras": {"a": {"camera_fps": "x"}}}', '{"cameras": {}, "detectors": {"d": 1}}'):
        fr.raw = raw
        with pytest.raises(ValueError):
            await poll(fr)
    fr.raw = None
    fr.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(fr)


async def test_only_reads_the_three_paths_and_secret_never_leaks(fr, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-fr-4242"
    fr.token = marker
    snap = await poll(fr, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert fr.violations == [] and {m for m, _ in fr.requests} == {"GET"}
    assert {p for _, p in fr.requests} == {"/api/stats", "/api/config", "/api/version"}


async def test_test_method(fr):
    h = Harness(FrigatePlugin(), {"url": fr.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 2 cameras, 1 detector"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(fr):
    p = Timed()
    fr.cameras["porch"] = cam(0.0)
    fr.cameras["yard"] = cam(15.0, 2.0)
    fr.detectors["cpu1"] = {"inference_speed": 120.4}
    fr.storage["/media/frigate/clips"] = {"total": 500_000.0, "used": 470_000.0, "free": 30_000.0}
    await poll(fr, plugin=p)
    p.t = NOW + 300
    view = view_of(await poll(fr, plugin=p), now=NOW)
    for name in ("cameras", "detectors", "problems"):
        check_golden(f"frigate_{name}", FrigatePlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(fr):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(fr)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in FrigatePlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
