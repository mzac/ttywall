"""glances plugin against the fake Glances REST API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.glances import FakeGlances, alert
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.glances import GlancesPlugin

PW = "synthetic-glances-pw-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def gl():
    f = FakeGlances()
    await f.start()
    yield f
    await f.stop()


async def poll(gl: FakeGlances, password: str | None = None, **config):
    cfg = {"url": gl.url, **({"username": gl.user} if gl.user else {}), **config}
    h = Harness(GlancesPlugin(), cfg, {"password": password} if password else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(GlancesPlugin.config_schema)
    validate_options(GlancesPlugin, {"id": "g", "type": "glances", "url": "http://node1.example.net:61208",
                                     "username": "glances", "password_env": "GL", "interval": 30})
    for bad in ({"id": "g", "type": "glances"}, {"id": "g", "type": "glances", "url": "http://x", "password": "clear"},
                {"id": "g", "type": "glances", "url": "http://x", "severity": {"critical": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(GlancesPlugin, bad)
    assert GlancesPlugin.api == 1 and set(GlancesPlugin.secrets) == {"password"}


async def test_healthy_facts_and_no_problem(gl):
    snap = await poll(gl)
    assert [(i.key, i.severity) for i in snap.items] == [("host", Severity.OK)]
    f = snap.facts
    assert (f["host"], f["cpu"], f["mem"], f["swap"], f["load"], f["cores"], f["alerts"]) == ("node1", 12.5, 41.0, 2.0, 9.5, 2, 0)


async def test_alert_appears_maps_levels_and_clears(gl):
    gl.alerts = [alert("CPU_USER", "CRITICAL"), alert("MEM", "WARNING"), alert("LOAD", "CAREFUL"),
                 alert("SWAP", "WARNING", end=1_799_995_000), alert("CPU_USER", "WARNING")]
    snap = await poll(gl)
    k = by_key(snap)
    assert k["alert/CPU_USER"].severity is Severity.CRIT  # the worst of two alerts of one type
    assert k["alert/MEM"].severity is Severity.WARN and k["alert/LOAD"].severity is Severity.INFO
    assert "alert/SWAP" not in k  # ended
    assert k["alert/CPU_USER"].since == 1_799_990_000 and "avg 88" in k["alert/CPU_USER"].detail
    assert snap.facts["alerts"] == 3
    gl.alerts = []
    assert all(i.severity is Severity.OK for i in (await poll(gl)).items)  # cleared


async def test_ignore_and_severity_map(gl):
    gl.alerts = [alert("CPU_USER", "CRITICAL"), alert("MEM", "CRITICAL")]
    k = by_key(await poll(gl, ignore=["cpu_user"], severity={"critical": "warn"}))
    assert "alert/CPU_USER" not in k and k["alert/MEM"].severity is Severity.WARN


async def test_basic_auth_and_wrong_password_is_auth_error_without_the_secret(gl, caplog):
    caplog.set_level(logging.DEBUG)
    gl.user = "glances"
    assert (await poll(gl, password=PW)).facts["host"] == "node1"
    with pytest.raises(AuthError) as e:
        await poll(gl, password="wrong-marker-pw-9999")
    assert "wrong-marker-pw-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(gl, caplog):
    caplog.set_level(logging.DEBUG)
    gl.user = "glances"
    cfg = {"id": "gl", "type": "glances", "url": gl.url, "username": "glances", "password_env": "GL_TEST_PW"}
    async with scheduled(Clock(), cfg, {"GL_TEST_PW": "wrong-marker-pw-9999"}) as store:
        await wait_state(store, "gl", SourceState.AUTH_FAILED)
        assert "wrong-marker-pw-9999" not in (store.view("gl").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(gl):
    url = gl.url
    await gl.stop()
    cfg = {"id": "gl", "type": "glances", "url": url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "gl", SourceState.FAILED)
        assert store.view("gl").status.last_error and not store.view("gl").items


async def test_malformed_answer_raises_nothing_invented(gl):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", "null"):
        gl.raw = raw
        with pytest.raises(ValueError):
            await poll(gl)
    gl.raw = None
    gl.quicklook["cpu"] = "lots"
    with pytest.raises(ValueError):
        await poll(gl)
    gl.quicklook["cpu"] = 1.0
    gl.alerts = ["x"]
    with pytest.raises(ValueError):
        await poll(gl)
    gl.alerts, gl.status_override = [], 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(gl)


async def test_api_version_3_option(gl):
    with pytest.raises(ConnectionError, match="404"):
        await poll(gl, api_version="3")  # a Glances 4 server has no /api/3
    gl.version = "3"  # Glances 3.x: /api/3, alerts are lists
    gl.alerts = [alert("MEM", "CRITICAL"), alert("LOAD", "WARNING", end=1_799_999_000)]
    snap = await poll(gl, api_version="3")
    k = by_key(snap)
    assert k["alert/MEM"].severity is Severity.CRIT and k["alert/MEM"].detail == "critical, avg 88, max 95"
    assert "alert/LOAD" not in k and snap.facts["alerts"] == 1  # ended


async def test_password_without_user_name_uses_the_default_user(gl):
    gl.user = "glances"
    h = Harness(GlancesPlugin(), {"url": gl.url}, {"password": PW})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert snap.facts["host"] == "node1"


async def test_only_reads_and_secret_never_leaks(gl, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-gl-4242"
    gl.user, gl.password = "glances", marker
    gl.alerts = [alert("MEM", "WARNING")]
    snap = await poll(gl, password=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert gl.violations == [] and {m for m, _ in gl.requests} == {"GET"}


async def test_test_method(gl):
    h = Harness(GlancesPlugin(), {"url": gl.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Glances on node1"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(gl):
    gl.quicklook.update(cpu=93.2, mem=74.0, swap=0.0, load=55.0)
    gl.alerts = [alert("CPU_USER", "CRITICAL", avg=91.0, mx=97.5), alert("MEM", "WARNING", 1_799_999_000, avg=72.0, mx=75.0),
                 alert("LOAD", "CAREFUL", 1_799_999_500, avg=52.0, mx=55.0)]
    view = view_of(await poll(gl), now=NOW)
    for name in ("summary", "alerts", "problems"):
        check_golden(f"glances_{name}", GlancesPlugin.widgets[name]({}), view)


SENSORS = [
    {"label": "Package id 0", "value": 84, "unit": "C", "type": "temperature_core", "warning": 80, "critical": 100},
    {"label": "nvme0", "value": 41, "unit": "C", "type": "temperature_core", "warning": 70, "critical": 85},
    {"label": "fan1", "value": 1260, "unit": "R", "type": "fan_speed"},
    {"label": "BAT0", "value": 90, "unit": "%", "type": "battery"},
    {"label": "bad", "value": "hot", "type": "temperature_core"},
]


async def test_sensors_become_ok_items_with_levels(gl):
    gl.sensors = SENSORS
    snap = await poll(gl)
    k = by_key(snap)
    assert snap.facts["temperatures"] == 2 and snap.facts["fans"] == 1
    assert k["sensor/Package id 0"].labels["level"] == "warn" and k["sensor/fan1"].detail == "1260 rpm"
    assert all(i.severity is Severity.OK for i in snap.items) and "sensor/BAT0" not in k


async def test_no_sensors_plugin_is_not_an_error(gl):
    snap = await poll(gl)  # /sensors answers 404
    assert snap.facts["temperatures"] == 0 and snap.facts["fans"] == 0


async def test_sensors_widget_golden(gl):
    gl.sensors = SENSORS
    check_golden("glances_sensors", GlancesPlugin.widgets["sensors"]({}), view_of(await poll(gl), now=NOW))


async def test_widgets_survive_tiny_empty_and_stale_views(gl):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    gl.alerts = [alert("MEM", "WARNING")]
    snap = await poll(gl)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in GlancesPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_sensors_duplicate_labels_and_fahrenheit(gl):
    gl.sensors = [{"label": "Composite", "value": 40, "unit": "C", "type": "temperature_hdd"},
                  {"label": "Composite", "value": 45, "unit": "C", "type": "temperature_hdd"},
                  {"label": "cpu", "value": 150, "unit": "F", "type": "temperature_core"}]
    k = by_key(await poll(gl))
    assert k["sensor/Composite"].detail == "40 \u00b0C" and k["sensor/Composite (2)"].detail == "45 \u00b0C"
    assert k["sensor/cpu"].detail == "150 \u00b0F"
