"""protect plugin against a fake Protect console (shapes from Ubiquiti's published OpenAPI document)."""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path

import pytest

from tests.plugins.fakes.protect import FakeProtect
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.core.cameras import decode
from ttywall.core.state import Item, Severity, Snapshot
from ttywall.plugin_api import AuthError
from ttywall.plugins.protect import ProtectPlugin

KEY = "synthetic-protect-key-0001"


@pytest.fixture
async def pr():
    f = FakeProtect(KEY)
    await f.start()
    yield f
    await f.stop()


def mk(pr, key=KEY, **cfg):
    return Harness(ProtectPlugin(now=lambda: 1_800_000_000.0), {"url": pr.url, **cfg}, {"api_key": key}, interval=0.05)


async def pic(h, camera, interval=1.0):
    gen = h.plugin.frames(h.ctx, camera, interval=interval)
    try:
        return await asyncio.wait_for(gen.__anext__(), 10)
    finally:
        await gen.aclose()
        await h.sessions.close()


async def test_run_lists_cameras_and_offline_items(pr):
    h = mk(pr)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        s = h.last
        assert s.facts["camera/cam0001/name"] == "Front" and s.facts["camera/cam0002/state"] == "disconnected"
        assert {i.key: i.severity.label for i in s.items if i.key.startswith("camera/")} == {"camera/cam0001": "ok", "camera/cam0002": "warn"}
    finally:
        await h.stop()
    assert pr.violations == []


async def test_only_selected_cameras_and_severity(pr):
    h = mk(pr, cameras=["rear"], severity={"camera_offline": "crit"})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert [(i.key, i.severity.label) for i in h.last.items if i.key.startswith("camera/")] == [("camera/cam0002", "crit")]
    finally:
        await h.stop()


async def test_snapshot_query_and_header(pr):
    assert decode(await pic(mk(pr), "cam0001")).size == (320, 180)
    assert any("highQuality=false" in q for _m, q in pr.requests)
    assert decode(await pic(mk(pr, high_quality=True), "cam0001")).size == (320, 180)
    assert any("highQuality=true" in q for _m, q in pr.requests)
    assert decode(await pic(mk(pr), "Front")).size == (320, 180)     # by name: resolved through the camera list
    assert pr.violations == []


async def test_offline_camera_bad_key_and_unknown_id(pr):
    with pytest.raises(ConnectionError, match="offline"):
        await pic(mk(pr), "cam0002")
    with pytest.raises(AuthError):
        await pic(mk(pr, key="wrong-key-0000"), "cam0001")
    with pytest.raises(ConnectionError, match="HTTP 404"):
        await pic(mk(pr), "cam9999")
    with pytest.raises(ValueError, match="no such camera"):
        await pic(mk(pr), "Nothing here")


async def test_test_reports_version_count_and_size(pr):
    h = mk(pr)
    out = await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert "Protect 7.2.105" in out and "2 cameras" in out and "320x180 JPEG" in out and KEY not in out
    assert pr.violations == []


async def test_a_path_outside_the_allow_list_is_never_sent(pr):
    h = mk(pr)
    for path in ("/v1/cameras/abc/ptz/move", "/v1/liveviews", "/v1/cameras/abc/rtsps-stream/extra", "/v1/cameras/a b/snapshot"):
        with pytest.raises(ValueError, match="not allowed"):
            await h.plugin._get(h.ctx, path)
    assert pr.requests == []
    await h.sessions.close()


@pytest.fixture
def fake_ffmpeg(tmp_path, monkeypatch):
    exe = tmp_path / "ffmpeg"
    shutil.copy(Path(__file__).parent / "fakes" / "ffmpeg", exe)
    exe.chmod(0o755)
    log = tmp_path / "log"
    (tmp_path / "ffmpeg.conf").write_text(json.dumps({"log": str(log), "count": 0}))
    monkeypatch.setenv("TTYWALL_FFMPEG", str(exe))
    return log


async def test_stream_url_is_used_and_is_a_secret(pr, fake_ffmpeg, caplog):
    secret_url = "rtsps://192.0.2.1:7441/synthetic-stream-token-123?enableSrtp"
    pr.streams["cam0001"] = {"high": secret_url, "medium": None, "low": None, "package": None}
    h = mk(pr, stream="high")
    got = await asyncio.wait_for(pic(h, "cam0001", 0.1), 20)
    assert decode(got).size == (64, 36)
    call = json.loads(fake_ffmpeg.read_text().splitlines()[0])
    assert call["argv"][call["argv"].index("-i") + 1] == secret_url
    # the stream is asked for with a GET only
    assert pr.violations == [] and any(p.endswith("/rtsps-stream") for _m, p in pr.requests)
    assert "synthetic-stream-token" not in caplog.text


async def test_stream_null_url_falls_back_to_snapshots(pr, fake_ffmpeg):
    h = mk(pr, stream="high")
    assert decode(await pic(h, "cam0001")).size == (320, 180)
    assert not fake_ffmpeg.exists()


async def test_leak_marker_key_is_not_in_logs_or_errors(pr, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "MARKER-key-leak-check-0001"
    with pytest.raises(AuthError) as ei:
        await pic(mk(pr, key=marker), "cam0001")
    assert marker not in str(ei.value) and marker not in caplog.text


async def test_unreachable_console_and_malformed_answer(pr):
    h = mk(pr)
    pr.cameras = {"not": "a list"}                      # a malformed camera list
    with pytest.raises(ConnectionError, match="unexpected"):
        await h.plugin._cameras(h.ctx)
    await h.sessions.close()


async def test_offline_problem_appears_and_clears(pr):
    h = mk(pr)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert h.item("camera/cam0002").severity.label == "warn"
        pr.cameras[1]["state"] = "CONNECTED"
        n = len(h.snaps)
        await h.until(lambda: len(h.snaps) > n + 1)
        assert h.item("camera/cam0002").severity.label == "ok"
    finally:
        await h.stop()


async def test_sensors_lights_and_nvr(pr):
    h = mk(pr, lights=True)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        s = h.last
        by = {i.key: i for i in s.items}
        assert by["sensor/sen0001"].severity.label == "ok" and "open" in by["sensor/sen0001"].detail
        assert s.facts["sensor/sen0001/temperature"] == 18.5 and s.facts["sensor/sen0001/battery"] == 80
        assert by["sensor/sen0002"].severity.label == "crit" and "battery low" in by["sensor/sen0002"].detail
        assert by["light/lig0001"].detail == "off"
        assert s.facts["nvr/version"] == "7.2.105" and s.facts["nvr/name"] == "Console"
    finally:
        await h.stop()
    assert pr.violations == []


async def test_extras_can_be_off_and_a_404_is_skipped(pr):
    h = mk(pr, sensors=False, nvr=False)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert not [i for i in h.last.items if i.key.startswith("sensor/")] and "nvr/version" not in h.last.facts
    finally:
        await h.stop()
    assert not any(p.endswith(("/sensors", "/nvrs")) for _m, p in pr.requests)
    pr.missing = {"sensors", "nvrs"}
    h = mk(pr)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert {i.key for i in h.last.items} == {"camera/cam0001", "camera/cam0002"}
    finally:
        await h.stop()


async def test_camera_selection_keeps_the_sensors(pr):
    h = mk(pr, cameras=["Front"])
    h.start()
    try:
        await h.until(lambda: h.snaps)
        keys = {i.key for i in h.last.items}
        assert "camera/cam0002" not in keys and {"sensor/sen0001", "sensor/sen0002"} <= keys
    finally:
        await h.stop()


def test_nvr_widget_meters_when_the_console_reports_load():
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    facts = {"nvr/name": "Console", "nvr/version": "7.2.105", "nvr/cpu": 42.0, "nvr/mem": 95.0,
             "nvr/storage_used": 70.0, "nvr/retention_days": 21.0, "nvr/uptime": 90000.0}
    v = view_of(Snapshot(items=(), facts=facts))
    out = render(ProtectPlugin.widgets["nvr"]({}), v, 40, 8, LINUX)
    assert "42%" in out and "95%" in out and "retention 21 days" in out and "Console 7.2.105" in out
    for w, hh in ((160, 45), (240, 67), (28, 6), (10, 2)):
        render(ProtectPlugin.widgets["nvr"]({}), v, w, hh, LINUX)


async def test_sensor_severity_overrides_and_offline(pr):
    pr.sensors[0]["state"] = "DISCONNECTED"
    h = mk(pr, severity={"leak": "info", "sensor_offline": "crit"})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        by = {i.key: i for i in h.last.items}
        assert by["sensor/sen0001"].severity.label == "crit" and by["sensor/sen0002"].severity.label == "warn"
    finally:
        await h.stop()


async def test_new_paths_are_get_only_and_exact(pr):
    h = mk(pr)
    for path in ("/v1/sensors/abc", "/v1/nvrs/x/restart", "/v1/lights/abc"):
        with pytest.raises(ValueError, match="not allowed"):
            await h.plugin._get(h.ctx, path)
    await h.sessions.close()


async def test_widgets_render_and_survive_tiny_and_empty(pr):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    h = mk(pr, lights=True)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        view = view_of(h.last)
    finally:
        await h.stop()
    check_golden("protect_nvr", ProtectPlugin.widgets["nvr"]({}), view)
    check_golden("protect_sensors", ProtectPlugin.widgets["sensors"]({}), view)
    check_golden("protect_cameras", ProtectPlugin.widgets["cameras"]({}), view)
    for name in ("nvr", "sensors", "cameras"):
        for v in (view, view_of(Snapshot(items=(), facts={}))):
            for w, hh in ((40, 8), (20, 3), (1, 1)):
                render(ProtectPlugin.widgets[name]({}), v, w, hh, LINUX)


def test_widget_golden_frames():
    """The camera box's text version (a pixel box, #149): a placeholder, never an error."""
    w = ProtectPlugin.widgets["camera"]({"camera": "Driveway"})
    check_golden("protect_camera", w, view_of(Snapshot(items=(), facts={"camera/Driveway/name": "Driveway"})))


async def test_concurrent_streams_each_keep_their_token_secret(pr, monkeypatch):
    from ttywall.plugins import protect as mod
    seen = {}

    async def fake_pictures(url, *, interval, secrets, **kw):
        seen[url] = secrets
        yield b"x"
        await asyncio.sleep(30)

    monkeypatch.setattr(mod._ffmpeg, "pictures", fake_pictures)
    ua, ub = "rtsps://192.0.2.1:7441/token-aaa", "rtsps://192.0.2.1:7441/token-bbb"
    pr.streams["cam0001"] = {"high": ua, "medium": None, "low": None, "package": None}
    pr.streams["cam0002"] = {"high": ub, "medium": None, "low": None, "package": None}
    h = mk(pr, stream="high")
    ga, gb = h.plugin.frames(h.ctx, "cam0001", interval=1.0), h.plugin.frames(h.ctx, "cam0002", interval=1.0)
    await asyncio.wait_for(ga.__anext__(), 10)
    await asyncio.wait_for(gb.__anext__(), 10)
    assert set(seen[ua]()) == {ua, ub}  # A's redaction still knows A's token
    await ga.aclose()
    assert seen[ub]() == [ub]
    await gb.aclose()
    assert h.plugin._stream_urls == []
    await h.sessions.close()


async def test_a_500_is_retried_once_then_reported(pr, monkeypatch):
    monkeypatch.setattr("ttywall.plugins.protect.RETRY_WAIT", 0.01)
    pr.fail_next = 1
    assert decode(await pic(mk(pr), "cam0001")).size == (320, 180)     # one 500 (console busy): the retry works
    pr.fail_next = 2
    with pytest.raises(ConnectionError, match="HTTP 500"):
        await pic(mk(pr), "cam0001")


async def test_snapshots_go_to_the_console_one_at_a_time(pr):
    pr.snap_delay = 0.05
    h = mk(pr)
    try:
        pics = await asyncio.gather(*(h.plugin._snapshot(h.ctx, "cam0001") for _ in range(4)))
    finally:
        await h.sessions.close()
    assert len(pics) == 4 and pr.max_in_flight == 1


async def test_offline_grace_delays_the_problem(pr):
    clock = [1_800_000_000.0]
    h = Harness(ProtectPlugin(now=lambda: clock[0]), {"url": pr.url, "offline_grace": 120}, {"api_key": KEY}, interval=0.05)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert h.item("camera/cam0002").severity.label == "ok" and "grace" in h.item("camera/cam0002").detail
        clock[0] += 121
        n = len(h.snaps)
        await h.until(lambda: len(h.snaps) > n + 1)
        assert h.item("camera/cam0002").severity.label == "warn"
    finally:
        await h.stop()


async def test_not_recording_update_and_nvr_health(pr):
    pr.cameras[0].update(isRecording=False, updateAvailable=True, recordingSettings={"mode": "always"})
    pr.cameras.append({"id": "cam0003", "name": "Side", "state": "CONNECTED", "modelKey": "camera",
                       "isRecording": False, "recordingSettings": {"mode": "detections"}})
    pr.nvrs[0].update(storageUsedPercent=96, retentionDays=3,
                      disks=[{"name": "HDD 1", "state": "healthy"}, {"name": "HDD 2", "state": "failed"}])
    h = mk(pr, retention_warn_days=7)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        by = {i.key: i for i in h.last.items}
        assert by["camera/cam0001"].detail.startswith("not recording") and "update available" in by["camera/cam0001"].detail
        assert by["camera/cam0001"].severity.label == "info"
        assert by["camera/cam0003"].severity.label == "ok" and by["camera/cam0003"].detail == "connected"
        assert by["nvr/storage"].severity.label == "crit" and by["nvr/retention"].severity.label == "warn"
        assert by["nvr/disk/0"].severity.label == "ok" and by["nvr/disk/1"].severity.label == "crit"
    finally:
        await h.stop()
    assert pr.violations == []


async def test_cameras_widget_renders():
    from tests.plugins.harness import render
    from ttywall.plugin_api import Item, Severity
    from ttywall.render.term import LINUX
    v = view_of(Snapshot(items=(Item("camera/a", "Front", Severity.OK, "connected"), Item("camera/b", "Rear", Severity.WARN, "offline")), facts={}))
    out = render(ProtectPlugin.widgets["cameras"]({}), v, 40, 8, LINUX)
    assert out.index("Rear") < out.index("Front")
    for w, hh in ((20, 3), (1, 1)):
        render(ProtectPlugin.widgets["cameras"]({}), v, w, hh, LINUX)


async def test_locks_chimes_doorbell_message_and_recent_motion(pr):
    pr.cameras[0]["lastMotion"] = (1_800_000_000 - 120) * 1000
    pr.cameras[0]["lcdMessage"] = {"type": "CUSTOM_MESSAGE", "text": "LEAVE\x1b[2J AT DOOR"}
    h = mk(pr, locks=True, chimes=True, motion_info_minutes=10)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        by = {i.key: i for i in h.last.items}
        f = h.last.facts
        assert by["lock/loc0001"].detail == "locked" and by["lock/loc0001"].severity.label == "ok" and f["lock/loc0001/locked"] is True
        assert by["lock/loc0002"].detail == "jammed" and by["lock/loc0002"].severity.label == "warn"
        assert f["lock/loc0002/status"] == "jammed_while_closing" and "lock/loc0002/locked" not in f
        assert by["chime/chi0001"].severity.label == "ok" and by["chime/chi0002"].severity.label == "warn"
        assert f["nvr/doorbell_default_message"] == "WELCOME" and f["nvr/doorbell_custom_messages"] == 2
        assert by["camera/cam0001"].severity.label == "info" and "motion" in by["camera/cam0001"].detail
        assert f["camera/cam0001/doorbell_message"] == "LEAVE[2J AT DOOR"
    finally:
        await h.stop()
    assert pr.violations == []


async def test_locks_and_chimes_are_off_by_default_and_a_404_is_skipped(pr):
    h = mk(pr)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert not [i for i in h.last.items if i.key.startswith(("lock/", "chime/"))]
        assert "nvr/doorbell_default_message" in h.last.facts
    finally:
        await h.stop()
    assert not any(p.endswith(("/locks", "/chimes")) for _m, p in pr.requests)
    pr.missing = {"locks", "chimes"}
    h = mk(pr, locks=True, chimes=True)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert not [i for i in h.last.items if i.key.startswith(("lock/", "chime/"))]
    finally:
        await h.stop()


def test_lock_status_mapping():
    p = ProtectPlugin(now=lambda: 1_800_000_000.0)
    ctx = type("C", (), {"config": {"severity": {"lock_jammed": "crit"}}})()
    rows = [{"id": "a", "state": "CONNECTED", "lockStatus": "OPEN"},
            {"id": "b", "state": "CONNECTED", "lockStatus": "FAILED_WHILE_OPENING"},
            {"id": "c", "state": "DISCONNECTED", "lockStatus": "CLOSED"},
            {"id": "d", "state": "CONNECTED", "lockStatus": "NOT_CALIBRATED"}]
    facts: dict = {}
    by = {i.key: i for i in p._lock_items(ctx, rows, facts)}
    assert (by["lock/a"].detail, by["lock/a"].severity.label, facts["lock/a/locked"]) == ("unlocked", "ok", False)
    assert (by["lock/b"].detail, by["lock/b"].severity.label) == ("failed to unlock", "crit")
    assert (by["lock/c"].detail, by["lock/c"].severity.label) == ("offline", "warn")
    assert (by["lock/d"].detail, by["lock/d"].severity.label) == ("not calibrated", "ok")
    assert facts["locks"] == 4


def _ev(eid, etype, device="cam0001", start=(1_800_000_000 - 90) * 1000, **kw):
    return {"type": "add", "item": {"id": eid, "modelKey": "event", "type": etype, "start": start, "end": None, "device": device, **kw}}


async def test_events_ring_and_detections_over_the_websocket(pr):
    h = mk(pr, events=True)
    h.start()
    try:
        await h.until(lambda: pr.ws)
        await pr.push(_ev("ev0001", "ring"))
        await pr.push(_ev("ev0002", "cameraSmartDetectZone", smartDetectTypes=["person", "vehicle"], start=(1_800_000_000 - 30) * 1000))
        await pr.push(_ev("ev0003", "cameraMotion"))                  # not a default kind
        await pr.push(_ev("ev0004", "cameraSmartDetectZone", start=1_700_000_000_000, smartDetectTypes=["person"]))  # too old
        await pr.push("not json")
        await pr.push({"type": "add", "item": {"id": "bad id!", "type": "ring", "device": "cam0001"}})
        await h.until(lambda: h.snaps and len([i for i in h.last.items if i.key.startswith("event/")]) == 2)
        by = {i.key: i for i in h.last.items}
        assert by["event/ev0001"].title == "Front" and by["event/ev0001"].detail == "doorbell ring"
        assert by["event/ev0002"].detail == "detected person, vehicle" and by["event/ev0002"].severity.label == "info"
        assert h.last.facts["events"] == 2 and h.last.facts["event/ev0001/at"] == 1_800_000_000 - 90
        # an update of the same id does not add a row
        await pr.push({**_ev("ev0001", "ring"), "type": "update"})
        await asyncio.sleep(1.3)
        assert len([i for i in h.last.items if i.key.startswith("event/")]) == 2
        from tests.plugins.harness import render
        from ttywall.render.term import LINUX
        out = render(ProtectPlugin.widgets["events"]({}), view_of(h.last), 60, 8, LINUX)
        assert out.index("person") < out.index("doorbell") and "Front" in out
    finally:
        await h.stop()
    assert pr.violations == [] and pr.ws_received == []


async def test_events_off_by_default_and_kinds_and_severity(pr):
    h = mk(pr)
    h.start()
    try:
        await h.until(lambda: h.snaps)
    finally:
        await h.stop()
    assert pr.ws_connects == 0 and not any("subscribe" in p for _m, p in pr.requests)
    h = mk(pr, events=True, event_kinds=["motion"], severity={"event": "warn"}, events_max=1)
    h.start()
    try:
        await h.until(lambda: pr.ws)
        await pr.push(_ev("ev0005", "ring"))
        await pr.push(_ev("ev0006", "cameraMotion"))
        await h.until(lambda: h.snaps and any(i.key == "event/ev0006" for i in h.last.items))
        ev = [i for i in h.last.items if i.key.startswith("event/")]
        assert [i.key for i in ev] == ["event/ev0006"] and ev[0].severity.label == "warn"
    finally:
        await h.stop()


async def test_events_stream_rejected_is_auth_failed_and_close_restarts(pr):
    h = mk(pr, key="wrong", events=True)
    h.start()
    with pytest.raises(AuthError):
        await h.until(lambda: False)
    await h.sessions.close()
    h = mk(pr, events=True)
    h.start()
    try:
        await h.until(lambda: pr.ws)
        await pr.drop_ws()
        with pytest.raises(ConnectionError):
            await h.until(lambda: False, timeout=5)
    finally:
        await h.stop()


async def test_events_do_not_reread_the_lists_and_a_closed_stream_is_noticed_at_once(pr):
    h = Harness(ProtectPlugin(now=lambda: 1_800_000_000.0), {"url": pr.url, "events": True}, {"api_key": KEY}, interval=3600)
    h.start()
    try:
        await h.until(lambda: pr.ws and h.snaps)
        reads = len([p for _m, p in pr.requests if p.endswith("/v1/cameras")])
        for n in range(3):
            await pr.push(_ev(f"ev01{n}", "ring", start=float("nan") if n == 0 else 9_999_999_999_999))
        await h.until(lambda: len([i for i in h.last.items if i.key.startswith("event/")]) == 3)
        assert len([p for _m, p in pr.requests if p.endswith("/v1/cameras")]) == reads   # lists keep their interval
        assert all(h.last.facts[f"event/ev01{n}/at"] == 1_800_000_000.0 for n in range(3))   # NaN / future: now
        assert any(i.key == "camera/cam0001" for i in h.last.items)                         # list items stay
        await pr.drop_ws()
        with pytest.raises(ConnectionError):
            await h.until(lambda: False, timeout=5)
    finally:
        await h.stop()


@pytest.mark.parametrize("size", [(40, 8), (160, 45), (240, 67)])
def test_events_widget_sizes(size):
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    items = tuple(Item(f"event/ev{n:04d}", f"Camera {n} with a long name", Severity.INFO, "detected person, vehicle")
                  for n in range(30))
    facts = {f"event/ev{n:04d}/at": 1_800_000_000 - n * 60 for n in range(30)} | {"events": 30}
    out = render(ProtectPlugin.widgets["events"]({}), view_of(Snapshot(items=items, facts=facts)), *size, LINUX)
    assert "Camera 0" in out
    empty = render(ProtectPlugin.widgets["events"]({}), view_of(Snapshot(items=(), facts={"events": 0})), *size, LINUX)
    assert "no recent events" in empty


def test_events_widget_golden():
    items = (Item("event/ev0001", "Front", Severity.INFO, "doorbell ring"),
             Item("event/ev0002", "Driveway", Severity.INFO, "detected person, vehicle"),
             Item("event/ev0003", "Garden", Severity.WARN, "motion"))
    facts = {"event/ev0001/at": 1_800_000_000 - 90, "event/ev0002/at": 1_800_000_000 - 30,
             "event/ev0003/at": 1_800_000_000 - 1800, "events": 3}
    check_golden("protect_events", ProtectPlugin.widgets["events"]({}), view_of(Snapshot(items=items, facts=facts), now=1_800_000_000))


def test_event_update_with_only_the_changed_fields_keeps_the_event():
    p = ProtectPlugin(now=lambda: 1_800_000_000.0)
    ctx = Harness(p, {"url": "https://protect.example.com", "events": True}, {"api_key": KEY}).ctx
    p._on_event(ctx, _ev("ev0007", "cameraSmartDetectZone", start=(1_800_000_000 - 120) * 1000))
    p._on_event(ctx, {"type": "update", "item": {"id": "ev0007", "modelKey": "event", "smartDetectTypes": ["package"]}})
    p._on_event(ctx, {"type": "update", "item": {"id": "ev0007", "modelKey": "event", "end": 1_800_000_000_000}})
    assert p._events["ev0007"] == {"type": "cameraSmartDetectZone", "kind": "smart", "device": "cam0001",
                                   "at": 1_800_000_000 - 120, "smart": ["package"]}
    p._on_event(ctx, {"type": "update", "item": {"id": "ev0099", "modelKey": "event", "end": 1}})   # unknown, no type
    assert "ev0099" not in p._events


def test_event_untrusted_type_is_cleaned_and_bad_numbers_skip_the_message():
    p = ProtectPlugin(now=lambda: 1_800_000_000.0)
    ctx = Harness(p, {"url": "https://protect.example.com", "events": True, "event_kinds": ["sensor"]}, {"api_key": KEY}).ctx
    p._on_event(ctx, _ev("ev0008", "sensor\x1b[2JOpened\x07"))
    assert p._events["ev0008"]["type"] == "sensor[2JOpened"
    p._on_event(ctx, _ev("ev0009", "sensorOpened", start=10 ** 400))     # too big for a float: taken as now
    assert p._events["ev0009"]["at"] == 1_800_000_000.0
