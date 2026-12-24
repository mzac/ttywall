"""printer3d plugin against fake Moonraker and OctoPrint servers (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.printer3d import FakeMoonraker, FakeOctoPrint
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import printer3d
from ttywall.plugins.base import validate_options
from ttywall.plugins.printer3d import Printer3dPlugin

KEY = "synthetic-octoprint-key-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def mr():
    f = FakeMoonraker()
    await f.start()
    yield f
    await f.stop()


@pytest.fixture
async def op():
    f = FakeOctoPrint()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, backend="moonraker", key=None, **config):
    h = Harness(Printer3dPlugin(lambda: NOW), {"url": fake.url, "backend": backend, **config},
                {"api_key": key} if key else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(Printer3dPlugin.config_schema)
    validate_options(Printer3dPlugin, {"id": "p", "type": "printer3d", "url": "http://printer.example.com",
                                       "backend": "octoprint", "api_key_env": "K", "severity": {"paused": "info"}})
    for bad in ({"id": "p", "type": "printer3d"}, {"id": "p", "type": "printer3d", "url": "http://x", "backend": "marlin"},
                {"id": "p", "type": "printer3d", "url": "http://x", "api_key": "clear"},
                {"id": "p", "type": "printer3d", "url": "http://x", "severity": {"error": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(Printer3dPlugin, bad)
    assert Printer3dPlugin.api == 1 and set(Printer3dPlugin.secrets) == {"api_key"}


async def test_moonraker_printing_facts(mr):
    snap = await poll(mr)
    f = snap.facts
    assert (f["state"], f["progress"], f["layer"], f["layers"]) == ("printing", 25.0, 40, 160)
    assert f["time_left"] == 5400 and f["eta"] == NOW + 5400 and f["elapsed"] == 1800
    assert (f["nozzle"], f["nozzle_target"], f["bed"], f["bed_target"]) == (214.8, 215.0, 60.1, 60.0)
    assert f["file"] == "benchy_0.2mm.gcode" and f["strip"] == "25% 1h30m left"
    assert [i.severity for i in snap.items] == [Severity.OK]
    assert mr.violations == []


@pytest.mark.parametrize("raw,state,sev", [("standby", "idle", Severity.OK), ("paused", "paused", Severity.WARN),
                                           ("complete", "finished", Severity.INFO), ("cancelled", "cancelled", Severity.OK),
                                           ("error", "error", Severity.WARN)])
async def test_moonraker_states_and_clearing(mr, raw, state, sev):
    mr.print_stats = {**mr.print_stats, "state": raw, "message": "Heater extruder not heating"}
    item = (await poll(mr)).items[0]
    assert item.severity is sev and item.labels["state"] == state
    mr.print_stats = {**mr.print_stats, "state": "printing"}  # cleared
    assert (await poll(mr)).items[0].severity is Severity.OK


async def test_moonraker_shutdown_is_critical_with_message(mr):
    mr.webhooks, mr.webhooks_message = "shutdown", "Heater extruder: thermal runaway\x1b[31m"
    item = (await poll(mr)).items[0]
    assert item.severity is Severity.CRIT and "thermal runaway" in item.detail and "\x1b" not in item.detail
    mr.webhooks = "ready"
    assert (await poll(mr)).items[0].severity is Severity.OK
    mr.klippy = "shutdown"
    assert (await poll(mr)).items[0].severity is Severity.CRIT
    mr.klippy = "disconnected"
    assert (await poll(mr)).items[0].severity is Severity.INFO


async def test_severity_mapping_is_applied(mr):
    mr.print_stats = {**mr.print_stats, "state": "paused"}
    assert (await poll(mr, severity={"paused": "crit"})).items[0].severity is Severity.CRIT
    assert (await poll(mr, severity={"paused": "ok"})).items[0].severity is Severity.OK


async def test_moonraker_with_key():
    f = FakeMoonraker(key="synthetic-moonraker-key-1")
    await f.start()
    try:
        with pytest.raises(AuthError, match="api_key"):
            await poll(f)
        with pytest.raises(AuthError, match="rejected"):
            await poll(f, key="wrong-marker-key-1234")
        assert (await poll(f, key="synthetic-moonraker-key-1")).facts["state"] == "printing"
    finally:
        await f.stop()


async def test_octoprint_printing_and_states(op):
    snap = await poll(op, "octoprint", KEY)
    f = snap.facts
    assert (f["state"], f["progress"], f["time_left"], f["nozzle"], f["bed_target"]) == ("printing", 42.0, 1650, 209.7, 55.0)
    assert f["layer"] is None and snap.items[0].severity is Severity.OK and f["strip"] == "42% 27m left"
    op.job_state, op.flags = "Paused", {**op.flags, "printing": False, "paused": True}
    assert (await poll(op, "octoprint", KEY)).items[0].severity is Severity.WARN
    op.job_state, op.flags = "Operational", {**op.flags, "paused": False, "printing": False}
    op.completion, op.time_left = 100.0, 0.0
    done = await poll(op, "octoprint", KEY)
    assert done.items[0].severity is Severity.INFO and done.facts["state"] == "finished"
    op.job_state, op.flags, op.completion = "Error", {**op.flags, "error": True, "operational": False}, None
    assert (await poll(op, "octoprint", KEY)).items[0].severity is Severity.WARN
    op.job_state, op.flags = "Operational", {**op.flags, "error": False}
    idle = await poll(op, "octoprint", KEY)
    assert idle.items[0].severity is Severity.OK and idle.facts["state"] == "idle" and idle.facts["progress"] is None


async def test_octoprint_not_connected_is_offline(op):
    op.connected, op.job_state, op.completion, op.time_left = False, "Offline", None, None
    snap = await poll(op, "octoprint", KEY)
    assert snap.facts["state"] == "offline" and snap.items[0].severity is Severity.INFO
    assert snap.facts["nozzle"] is None


async def test_octoprint_wrong_key_and_missing_key(op, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(op, "octoprint", "wrong-marker-key-9999")
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text and "403" in str(e.value)
    from ttywall.config import ConfigError
    with pytest.raises(ConfigError):
        await poll(op, "octoprint")


async def test_scheduler_shows_auth_failed(op, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "p", "type": "printer3d", "backend": "octoprint", "url": op.url, "api_key_env": "P3D_TEST_KEY"}
    async with scheduled(Clock(), cfg, {"P3D_TEST_KEY": "wrong-marker-key-9999"}) as store:
        await wait_state(store, "p", SourceState.AUTH_FAILED)
        assert "wrong-marker-key-9999" not in (store.view("p").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(mr):
    url = mr.url
    await mr.stop()
    cfg = {"id": "p", "type": "printer3d", "url": url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "p", SourceState.FAILED)
        assert store.view("p").status.last_error and not store.view("p").items


@pytest.mark.parametrize("which", ["moonraker", "octoprint"])
async def test_malformed_answer_raises_nothing_invented(mr, op, which):
    fake, key = (mr, None) if which == "moonraker" else (op, KEY)
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"result": 5}', '{"result": {"status": []}}', '{"progress": 3}'):
        fake.raw = raw
        with pytest.raises(ValueError):
            await poll(fake, which, key)
    fake.raw = None
    fake.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(fake, which, key)
    fake.status_override = None
    if which == "moonraker":
        mr.progress = "half"
    else:
        op.completion = "half"
    with pytest.raises(ValueError):
        await poll(fake, which, key)


async def test_only_reads_and_secret_never_leaks(op, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-p3d-4242"
    op.key = marker
    snap = await poll(op, "octoprint", marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert op.violations == [] and {m for m, _ in op.requests} == {"GET"}


async def test_filename_is_sanitised_and_can_be_hidden(mr):
    mr.print_stats = {**mr.print_stats, "filename": "a\x1b[2Jb" + "x" * 100}
    snap = await poll(mr, show_filename=False)
    assert "\x1b" not in snap.facts["file"] and len(snap.facts["file"]) <= 60 and snap.facts["show_filename"] is False


async def test_test_method(mr):
    h = Harness(Printer3dPlugin(), {"url": mr.url}, {})
    try:
        assert await h.plugin.test(h.ctx) == "connected; moonraker, state printing, 25%"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(mr, op):
    printing = view_of(await poll(mr), now=NOW + 600)
    mr.print_stats = {**mr.print_stats, "state": "error", "message": "Heater not heating"}
    mr.extruder = {"temperature": 24.0, "target": 0.0}
    errored = view_of(await poll(mr), now=NOW)
    op.job_state, op.completion, op.time_left, op.flags = "Operational", 100.0, 0.0, {**op.flags, "printing": False}
    finished = view_of(await poll(op, "octoprint", KEY), now=NOW)
    for name in ("job", "tile"):
        w = Printer3dPlugin.widgets[name]
        check_golden(f"printer3d_{name}", w({}), printing)
        check_golden(f"printer3d_{name}_error", w({}), errored)
        check_golden(f"printer3d_{name}_finished", w({}), finished)
    check_golden("printer3d_problems", Printer3dPlugin.widgets["problems"]({}), errored)


async def test_widgets_survive_tiny_empty_and_stale_views(mr):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(mr)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in Printer3dPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67), (10, 2)):
                render(w({}), view, *size, LINUX)


async def test_answer_too_large_is_refused(mr):
    mr.raw = '{"result": {"pad": "' + "x" * 1_100_000 + '"}}'
    with pytest.raises(ValueError, match="too large"):
        await poll(mr)
    mr.raw = "<html>oops</html>"
    with pytest.raises(ValueError, match="non-JSON"):
        await poll(mr)


async def test_moonraker_idle_has_no_stale_progress(mr):
    mr.print_stats = {**mr.print_stats, "state": "standby"}
    f = (await poll(mr)).facts
    assert f["state"] == "idle" and f["progress"] is None and f["time_left"] is None


# ---- websocket (#540) ------------------------------------------------------------------------------------------------

def live(fake, key=None, interval=0.2, **config):
    h = Harness(Printer3dPlugin(lambda: NOW), {"url": fake.url, **config}, {"api_key": key} if key else {},
                interval=interval)
    h.start()
    return h


async def test_live_subscribes_merges_updates_and_sends_only_reads(mr, monkeypatch):
    monkeypatch.setattr(printer3d, "LIVE_MIN_GAP", 0.0)
    mr.websocket = True
    h = live(mr)
    try:
        await h.until(lambda: h.snaps)
        assert h.last.facts["live"] is True and h.last.facts["progress"] == 25.0
        await mr.notify("notify_status_update", [{"display_status": {"progress": 0.5}, "toolhead": {"x": 1}}, 2.0])
        await h.until(lambda: h.last.facts["progress"] == 50.0)
        assert h.last.facts["nozzle"] == 214.8 and h.last.facts["file"] == "benchy_0.2mm.gcode"  # merged, not replaced
        await mr.notify("notify_status_update", [{"print_stats": {"state": "paused"}}, 3.0])
        await h.until(lambda: h.item("printer").severity is Severity.WARN)
        await mr.notify("notify_gcode_response", ["ok"])   # ignored
        n = len(h.snaps)
        await h.until(lambda: len(h.snaps) > n)           # nothing changed: still published each interval
        assert set(mr.sent) == {"server.info", "printer.objects.subscribe"}
        assert mr.sent.count("printer.objects.subscribe") == 1
        assert [p for _, p in mr.requests] == ["/websocket"] and mr.violations == []
    finally:
        await h.stop()


async def test_live_resubscribes_after_klipper_restarts(mr, monkeypatch):
    monkeypatch.setattr(printer3d, "LIVE_MIN_GAP", 0.0)
    mr.websocket = True
    h = live(mr)
    try:
        await h.until(lambda: h.snaps)
        mr.klippy = "shutdown"
        await mr.notify("notify_klippy_shutdown")
        await h.until(lambda: h.last.facts["state"] == "shutdown")
        mr.klippy = "ready"
        await mr.notify("notify_klippy_ready")
        await h.until(lambda: h.last.facts["state"] == "printing")
        assert mr.sent.count("printer.objects.subscribe") == 2
    finally:
        await h.stop()


@pytest.mark.parametrize("how", ["no websocket", "dropped", "silent"])
async def test_live_falls_back_to_polling(mr, monkeypatch, how):
    monkeypatch.setattr(printer3d, "WS_TIMEOUT", 0.5)
    mr.websocket = how != "no websocket"
    mr.silent = how == "silent"
    h = live(mr)
    try:
        if how == "dropped":
            await h.until(lambda: h.snaps and h.last.facts["live"])
            await mr.drop()
        await h.until(lambda: h.snaps and h.last.facts["live"] is False)
        assert ("GET", "/printer/objects/query") in [(m, p.split("?")[0]) for m, p in mr.requests]
        n = len(h.snaps)
        await h.until(lambda: len(h.snaps) > n + 1)
        assert sum(p == "/websocket" for _, p in mr.requests) == 1  # not retried within LIVE_RETRY
    finally:
        await h.stop()


async def test_live_off_and_octoprint_open_no_websocket(mr, op):
    mr.websocket = True
    for h in (live(mr, live=False), live(op, key=KEY, backend="octoprint")):
        try:
            await h.until(lambda: h.snaps)
            assert h.last.facts["live"] is False
        finally:
            await h.stop()
    assert mr.sent == [] and not any(p == "/websocket" for _, p in mr.requests + op.requests)


async def test_live_wrong_key_is_auth_failed():
    fake = FakeMoonraker(key="synthetic-moonraker-key-0001")
    await fake.start()
    fake.websocket = True
    h = live(fake, key="synthetic-wrong-key-0002")
    try:
        with pytest.raises(AuthError):
            await asyncio.wait_for(h.task, 5)
    finally:
        await h.stop()
        await fake.stop()


async def test_only_read_methods_can_be_sent():
    for method in ("printer.gcode.script", "printer.print.pause", "printer.emergency_stop", "machine.reboot"):
        with pytest.raises(RuntimeError):
            await Printer3dPlugin._send(None, 1, method)  # type: ignore[arg-type]
