"""camera plugin: snapshot inputs (none/basic/digest/bearer) against a fake camera, RTSP through a fake ffmpeg,
credential handling. Synthetic pictures only."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import types
from pathlib import Path

import jsonschema
import pytest

from tests.plugins.fakes.camera_http import PASSWORD, TOKEN, USER, FakeCamera
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.core.cameras import decode
from ttywall.core.state import Snapshot
from ttywall.plugin_api import AuthError
from ttywall.plugins import _ffmpeg
from ttywall.plugins.base import describe_invalid, validate_options
from ttywall.plugins.camera import CameraPlugin, parse_line

FAKE_FFMPEG = Path(__file__).parent / "fakes" / "ffmpeg"


@pytest.fixture
async def cam():
    f = FakeCamera()
    await f.start()
    yield f
    await f.stop()


def harness(cfg, secrets=None, now=None):
    return Harness(CameraPlugin(**({"now": now} if now else {})), cfg, secrets or {}, interval=0.05)


async def first(h, name, interval=1.0):
    gen = h.plugin.frames(h.ctx, name, interval=interval)
    try:
        return await asyncio.wait_for(gen.__anext__(), 10)
    finally:
        await gen.aclose()
        await h.sessions.close()


async def test_snapshot_without_auth(cam):
    h = harness({"cameras": [f"Gate = {cam.url}/snap.jpg"]})
    img = decode(await first(h, "Gate"))
    assert img.size == (160, 90)
    assert cam.violations == []


@pytest.mark.parametrize("mode", ["basic", "digest", "bearer"])
async def test_authenticated_snapshots(cam, mode):
    cam.mode = mode
    cfg = {"cameras": [f"Gate = {cam.url}/snap.jpg"], "auth": mode, "username": USER}
    h = harness(cfg, {"password": PASSWORD, "token": TOKEN})
    assert decode(await first(h, "Gate")).size == (160, 90)
    bad = harness(cfg, {"password": "wrong-password", "token": "wrong-token"})
    with pytest.raises(AuthError):
        await first(bad, "Gate")


async def test_auth_needs_its_secrets(cam):
    h = harness({"cameras": [f"Gate = {cam.url}/snap.jpg"], "auth": "basic"})
    with pytest.raises(AuthError, match="needs a username"):
        await first(h, "Gate")


async def test_placeholders_are_filled_and_encoded(cam):
    cam.mode = "none"
    pw = "p@ss w/rd&1"
    cam_pw = PASSWORD

    async def check():
        h = harness({"cameras": [f"Gate = {cam.url}/q?pw={{password}}"]}, {"password": cam_pw})
        return await first(h, "Gate")

    assert decode(await check()).size == (160, 90)
    h = harness({"cameras": [f"Gate = {cam.url}/q?pw={{password}}"]}, {"password": pw})
    with pytest.raises(AuthError):
        await first(h, "Gate")
    assert cam.seen_pw == pw                  # one value, not split at "&" or "/"


async def test_errors_redirect_size_and_unknown_camera(cam):
    h = harness({"cameras": [f"A = {cam.url}/missing", f"B = {cam.url}/redirect", f"C = {cam.url}/big"]})
    with pytest.raises(ConnectionError, match="HTTP 404"):
        await first(h, "A")
    with pytest.raises(ConnectionError, match="redirect"):
        await first(h, "B")
    with pytest.raises(ValueError, match="too large"):
        await first(h, "C")
    with pytest.raises(ValueError, match="no such camera"):
        await first(h, "D")


async def test_response_error_does_not_quote_a_password_in_the_query():
    """aiohttp's error for an unparsable answer quotes the request URL, in an encoding the scheduler does not redact."""

    async def garbage(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"this is not HTTP\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(garbage, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        h = harness({"cameras": [f"Gate = http://127.0.0.1:{port}/q?pw={{password}}"]}, {"password": "p@ss w!rd"})
        with pytest.raises(ConnectionError, match="ClientResponseError") as e:
            await first(h, "Gate")
        assert "ss" not in str(e.value).replace("ClientResponseError", "") and "rd" not in str(e.value)
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize("line,rule", [
    ("Gate = http://user:pw@cam.example.net/s.jpg", "credentials-in-url"),
    ("Gate = rtsp://u:p@cam.example.net/s", "credentials-in-url"),
    ("Gate = http://cam.example.net/s.jpg?password=hunter2hunter2", "credentials-in-url"),
    ("Gate = http://cam.example.net/s.jpg?token=abc", "credentials-in-url"),
    ("Gate = ftp://cam.example.net/s.jpg", "bad-url"),
    ("Gate http://cam.example.net/s.jpg", "camera-name"),
    ("Gate = http://cam.example.net/s.jpg mode=turbo", "camera-option"),
])
def test_bad_camera_lines_are_refused_without_quoting(line, rule):
    with pytest.raises(ValueError, match=rule):
        parse_line(line)
    with pytest.raises(jsonschema.ValidationError) as ei:
        validate_options(CameraPlugin, {"id": "c", "type": "camera", "cameras": [line]})
    msg = describe_invalid(ei.value)
    assert rule in msg and "hunter2" not in msg and "user:pw" not in msg and "cam.example.net" not in msg


def test_good_lines_and_placeholders_pass_validation():
    validate_options(CameraPlugin, {"id": "c", "cameras": [
        "Front door = https://cam1.example.net/snap.jpg", "Rack = rtsp://cam2.example.net:554/s2 transport=udp mode=grab",
        "Pwd = http://cam3.example.net/s?pwd={password}"], "auth": "digest", "username": "viewer"})
    c = parse_line("Rack = rtsp://cam2.example.net:554/s2 transport=udp mode=grab")
    assert (c.kind, c.transport, c.mode) == ("rtsp", "udp", "grab")
    with pytest.raises(jsonschema.ValidationError):
        validate_options(CameraPlugin, {"id": "c", "cameras": ["A = http://a.example.net/x", "A = http://b.example.net/x"]})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(CameraPlugin, {"id": "c", "cameras": []})


async def test_test_reports_sizes_only(cam):
    cam.mode = "basic"
    h = harness({"cameras": [f"Gate = {cam.url}/snap.jpg", f"Bad = {cam.url}/missing"], "auth": "basic", "username": USER},
                {"password": PASSWORD})
    out = await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert "Gate: 160x90 JPEG" in out and "Bad: failed" in out
    assert PASSWORD not in out and USER not in out and "127.0.0.1" not in out


async def test_run_publishes_names_and_monitors(cam):
    now = [1_800_000_000.0]
    h = harness({"cameras": [f"Gate = {cam.url}/snap.jpg", f"Dead = {cam.url}/missing"], "monitor": True},
                now=lambda: now[0])
    h.start()
    try:
        await h.until(lambda: h.snaps)
        s = h.last
        assert s.facts["camera/Gate/name"] == "Gate" and s.facts["camera/Dead/input"] == "snapshot"
        assert {i.key: i.severity.label for i in s.items} == {"camera/Gate": "ok", "camera/Dead": "ok"}   # not yet 3 minutes
        now[0] += 200
        n = len(h.snaps)
        await h.until(lambda: len(h.snaps) > n)
        assert {i.key: i.severity.label for i in h.last.items} == {"camera/Gate": "ok", "camera/Dead": "warn"}
    finally:
        await h.stop()


async def test_no_monitor_means_no_requests(cam):
    h = harness({"cameras": [f"Gate = {cam.url}/snap.jpg"]})
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert h.last.items == () and cam.requests == []
    finally:
        await h.stop()


# ---- RTSP through a fake ffmpeg ---------------------------------------------------------------------------------

@pytest.fixture
def fake_ffmpeg(tmp_path, monkeypatch):
    exe = tmp_path / "ffmpeg"
    shutil.copy(FAKE_FFMPEG, exe)
    exe.chmod(0o755)
    log = tmp_path / "log"

    def conf(**kw):
        (tmp_path / "ffmpeg.conf").write_text(json.dumps({"log": str(log), **kw}))

    conf()
    monkeypatch.setenv("TTYWALL_FFMPEG", str(exe))
    return types.SimpleNamespace(
        parent=tmp_path, conf=conf,
        log=lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else [])


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:    # a zombie counts as gone
        return Path(f"/proc/{pid}/stat").read_text().split(")")[1].split()[0] != "Z"
    except OSError:
        return False


async def collect(h, name, n, interval):
    gen = h.plugin.frames(h.ctx, name, interval=interval)
    out = []
    try:
        async for pic in gen:
            out.append(pic)
            if len(out) == n:
                break
    finally:
        await gen.aclose()
    return out


async def test_rtsp_stream_reads_pictures_and_kills_ffmpeg(fake_ffmpeg):
    h = harness({"cameras": ["Rack = rtsp://cam2.example.net:554/s2 transport=udp"], "username": "viewer"},
                {"password": "synthetic-rtsp-pass"})
    pics = await asyncio.wait_for(collect(h, "Rack", 3, 0.1), 20)
    assert len(pics) == 3 and decode(pics[0]).size == (64, 36)
    (call,) = fake_ffmpeg.log()
    a = call["argv"]
    assert a[a.index("-rtsp_transport") + 1] == "udp"
    assert a[a.index("-i") + 1] == "rtsp://viewer:synthetic-rtsp-pass@cam2.example.net:554/s2"
    assert "-frames:v" not in a and a[a.index("-vf") + 1].startswith("fps=10,")
    await asyncio.sleep(0.2)
    assert not alive(call["pid"])
    await h.sessions.close()


async def test_rtsp_placeholder_url_and_grab_mode(fake_ffmpeg):
    h = harness({"cameras": ["Rack = rtsp://{username}:{password}@cam2.example.net/s mode=grab"], "username": "vie wer"},
                {"password": "p@ss"})
    # a placeholder URL is refused as stored (userinfo): the login goes in with the plain form instead
    with pytest.raises(ValueError):
        h.plugin._cams(h.ctx)
    h = harness({"cameras": ["Rack = rtsp://cam2.example.net/s?u={username} mode=grab"], "username": "vie wer"},
                {"password": "p@ss"})
    pics = await asyncio.wait_for(collect(h, "Rack", 2, 0.2), 20)
    assert len(pics) == 2
    calls = fake_ffmpeg.log()
    assert len(calls) == 2 and "-frames:v" in calls[0]["argv"]
    assert calls[0]["argv"][calls[0]["argv"].index("-i") + 1] == "rtsp://cam2.example.net/s?u=vie%20wer"
    await h.sessions.close()


async def test_rtsp_failures_are_redacted(fake_ffmpeg):
    url_in_stderr = "Connection to rtsp://viewer:synthetic-rtsp-pass@cam2.example.net/s failed: password synthetic-rtsp-pass"
    fake_ffmpeg.conf(mode="die", stderr=url_in_stderr, log=str(fake_ffmpeg.parent / "log"))
    h = harness({"cameras": ["Rack = rtsp://cam2.example.net/s"], "username": "viewer"}, {"password": "synthetic-rtsp-pass"})
    with pytest.raises(ConnectionError) as ei:
        await asyncio.wait_for(collect(h, "Rack", 1, 1.0), 20)
    m = str(ei.value)
    assert "synthetic-rtsp-pass" not in m and "cam2.example.net" not in m and "ffmpeg ended" in m
    await h.sessions.close()


async def test_rtsp_garbage_cut_and_hang(fake_ffmpeg, monkeypatch):
    h = harness({"cameras": ["Rack = rtsp://cam2.example.net/s"]})
    fake_ffmpeg.conf(mode="garbage")
    with pytest.raises(ConnectionError, match="not a PPM"):
        await asyncio.wait_for(collect(h, "Rack", 1, 1.0), 20)
    fake_ffmpeg.conf(mode="cut", log=str(fake_ffmpeg.parent / "log"))
    with pytest.raises(ConnectionError, match="cut off"):
        await asyncio.wait_for(collect(h, "Rack", 1, 1.0), 20)
    monkeypatch.setattr(_ffmpeg, "MIN_WATCHDOG", 0.3)
    fake_ffmpeg.conf(mode="hang", log=str(fake_ffmpeg.parent / "log"))
    with pytest.raises(ConnectionError, match="too long"):
        await asyncio.wait_for(collect(h, "Rack", 1, 0.05), 20)
    pid = fake_ffmpeg.log()[-1]["pid"]
    await asyncio.sleep(0.3)
    assert not alive(pid)                      # killed by the watchdog path
    await h.sessions.close()


async def test_rtsp_without_ffmpeg(monkeypatch):
    monkeypatch.setenv("TTYWALL_FFMPEG", "/nonexistent/ffmpeg")
    h = harness({"cameras": ["Rack = rtsp://cam2.example.net/s"]})
    with pytest.raises(ConnectionError, match="ffmpeg is not installed"):
        await asyncio.wait_for(collect(h, "Rack", 1, 1.0), 5)
    await h.sessions.close()


async def test_real_ffmpeg_through_read_ppm():
    ff = shutil.which("ffmpeg")
    if ff is None:
        pytest.skip("no ffmpeg")
    proc = await asyncio.create_subprocess_exec(
        ff, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=5", "-frames:v", "3",
        "-f", "image2pipe", "-c:v", "ppm", "pipe:1", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    pics = [p async for p in _ffmpeg.read_ppm(proc.stdout)]
    await proc.wait()
    assert len(pics) == 3 and decode(pics[0]).size == (160, 90)
    # and the argv the plugin builds is accepted by the real ffmpeg (a lavfi input instead of the camera)
    a = _ffmpeg.argv(ff, "x", interval=0.5, grab=True)
    assert a[0] == ff and "pipe:1" in a and a[a.index("-vf") + 1].startswith("scale=")


# ---- malformed answers, leaks, problem appears and clears ---------------------------------------------------------

async def test_malformed_answer_is_passed_on_and_the_hub_refuses_it(cam):
    """A bad answer (HTML instead of a picture) is not the plugin's business: the hub's decoder refuses it."""
    from ttywall.core.cameras import DecodeError
    h = harness({"cameras": [f"Gate = {cam.url}/text"]})
    body = await first(h, "Gate")
    with pytest.raises(DecodeError):
        decode(body)


async def test_leak_marker_password_never_reaches_logs_or_errors(cam, caplog):
    marker = "MARKER-pw-leak-check-0001"
    caplog.set_level(logging.DEBUG)
    cam.mode = "basic"
    cfg = {"cameras": [f"Gate = {cam.url}/snap.jpg"], "auth": "basic", "username": USER}
    with pytest.raises(AuthError) as ei:
        await first(harness(cfg, {"password": marker}), "Gate")
    h = harness(cfg, {"password": marker})
    with pytest.raises(AuthError) as ei2:
        await h.plugin.test(h.ctx)
    await h.sessions.close()
    for text in (str(ei.value), str(ei2.value), caplog.text):
        assert marker not in text


def test_widget_golden_frames():
    """The camera box's text version (a pixel box, #149): a placeholder, never an error."""
    w = CameraPlugin.widgets["camera"]({"camera": "Driveway"})
    check_golden("camera_camera", w, view_of(Snapshot(items=(), facts={"camera/Driveway/name": "Driveway"})))


async def test_url_encoded_password_in_an_error_is_redacted(monkeypatch):
    """aiohttp quotes the whole URL in some errors ("Connection timeout to host <url>"); a {password} placeholder puts
    the password there percent-encoded, so the raw value alone would not be found."""
    import aiohttp

    from ttywall.core.scheduler import redact
    from ttywall.plugins._camera import fill

    pw = "MARKER p@ss/w0rd!"
    h = harness({"cameras": ["Gate = http://cam1.example.net/snap.cgi?user=viewer&pwd={password}",
                             "Yard = http://cam1.example.net/s.jpg?u=viewer&p={password}"]}, {"password": pw})

    def fetcher(self, ctx, cam):
        url = fill(cam.url, self._values(ctx))

        async def fetch():
            raise aiohttp.ConnectionTimeoutError(f"Connection timeout to host {url}")
        return fetch

    monkeypatch.setattr(CameraPlugin, "_snapshot_fetcher", fetcher)
    out = await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert "Connection timeout" in out
    encoded = ("p%40ss", "p%40ss%2Fw0rd", "MARKER+p", "MARKER%20p")
    for text in (out, redact(f"Connection timeout to host {fill('http://h/?a={password}', {'password': pw})}", [pw])):
        assert "MARKER" not in text and not any(e in text for e in encoded), text


async def test_ffmpeg_is_reaped_when_cancelled_twice(fake_ffmpeg):
    """A stop that lands while the stream is already being cleaned up still ends with ffmpeg gone (no orphan)."""
    fake_ffmpeg.conf(mode="stubborn")      # ffmpeg that never writes a picture and ignores SIGTERM
    h = harness({"cameras": ["Rack = rtsp://cam2.example.net/s"]}, {})
    gen = h.plugin.frames(h.ctx, "Rack", interval=1.0)
    task = asyncio.ensure_future(gen.__anext__())
    for _ in range(100):
        if fake_ffmpeg.log():
            break
        await asyncio.sleep(0.05)
    (call,) = fake_ffmpeg.log()
    await asyncio.sleep(0.3)               # its SIGTERM handler is in place
    task.cancel()
    await asyncio.sleep(0.2)               # the cleanup waits for the stubborn ffmpeg to exit...
    task.cancel()                          # ...and is cancelled again
    await asyncio.gather(task, return_exceptions=True)
    for _ in range(100):
        if not alive(call["pid"]):
            break
        await asyncio.sleep(0.05)
    assert not alive(call["pid"])
    await h.sessions.close()


async def test_ffmpeg_stop_with_unread_pictures(fake_ffmpeg):
    """A stream stopped while its pipe is full (nobody takes the pictures) is closed, not waited for for ever."""
    fake_ffmpeg.conf(mode="flood")
    h = harness({"cameras": ["Rack = rtsp://cam2.example.net/s"]}, {})
    gen = h.plugin.frames(h.ctx, "Rack", interval=1.0)
    await gen.__anext__()
    await asyncio.sleep(0.5)               # the reader's buffer is full and the pipe paused
    await asyncio.wait_for(gen.aclose(), 10.0)
    assert not alive(fake_ffmpeg.log()[0]["pid"])
    await h.sessions.close()
