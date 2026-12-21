"""The camera hub: on-demand tasks, sharing, linger, back-off, limits, no data leaks (synthetic pictures only)."""
from __future__ import annotations

import asyncio
import os
import types

import pytest

from tests.camfakes import gradient, jpeg, png, ppm
from ttywall.control.metrics import Metrics
from ttywall.core.cameras import CameraHub, DecodeError, decode
from ttywall.plugin_api import AuthError, Plugin


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakePlugin(Plugin):
    api = 1
    name = "fakecam"

    def __init__(self, bodies=None, fail=None):
        self.started: list[tuple[str, float]] = []
        self.closed = 0
        self.bodies = bodies or [jpeg(gradient(64, 36))]
        self.fail = fail
        self.n = 0

    async def frames(self, ctx, camera, *, interval):
        self.started.append((camera, interval))
        try:
            while True:
                if self.fail is not None:
                    raise self.fail
                self.n += 1
                yield self.bodies[(self.n - 1) % len(self.bodies)]
                await asyncio.sleep(0.01)
        finally:
            self.closed += 1


class Src:
    def __init__(self, plugin, secrets=()):
        self.plugin, self.ctx, self._s = plugin, object(), secrets

    def redact(self, text):
        for s in self._s:
            text = text.replace(s, "***")
        return text


async def until(pred, timeout=3.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.005)


async def hub_of(plugin, **kw):
    clock = FakeClock()
    sleeps = []

    async def sleep(s):
        sleeps.append(s)
        await asyncio.sleep(0.001)

    m = Metrics()
    secrets = kw.pop("secrets", ())
    h = CameraHub(lambda sid: Src(plugin, secrets) if sid == "cam" else None, m, clock=clock, sleep=sleep, **kw)
    h.sleeps, h.fclock, h.metrics = sleeps, clock, m
    return h


async def test_starts_on_demand_shares_and_stops_after_linger():
    p = FakePlugin()
    h = await hub_of(p)
    try:
        assert h.active() == []
        s1 = h.want("cam", "a", 5)
        s2 = h.want("cam", "a", 5)
        assert s1 is s2 and h.active() == [("cam", "a")]
        await until(lambda: s1.frame is not None)
        assert len(p.started) == 1 and s1.frame.size == (64, 36) and s1.error == ""
        h.fclock.t += 29
        assert h.reap() == [] and s1.frame is not None
        h.fclock.t += 2
        assert h.reap() == [("cam", "a")]
        assert s1.frame is None and h.active() == [] and h.peek("cam", "a") is None
        await until(lambda: p.closed == 1)
    finally:
        await h.close()


async def test_smallest_interval_wins_and_restarts_the_generator():
    p = FakePlugin()
    h = await hub_of(p)
    try:
        h.want("cam", "a", 5)
        await until(lambda: len(p.started) == 1)
        h.want("cam", "a", 2)
        await until(lambda: len(p.started) == 2)
        assert p.started == [("a", 5.0), ("a", 2.0)]
        h.want("cam", "a", 100000)            # clamped; the smaller one still wins
        h.want("cam", "a", 0.0001)
        await until(lambda: p.started[-1][1] == 0.1)
        h.fclock.t += 31                       # the small wants lapse, a new one stays
        h.want("cam", "a", 4)
        h.reap()
        await until(lambda: p.started[-1][1] == 4.0)
    finally:
        await h.close()


async def test_errors_back_off_and_are_redacted_and_counted():
    p = FakePlugin(fail=RuntimeError("GET http://u:hunter2secret@cam.example.net/x failed with hunter2secret"))
    h = await hub_of(p, secrets=("hunter2secret",))
    try:
        st = h.want("cam", "a", 5)
        await until(lambda: len(h.sleeps) >= 3)
        assert st.frame is None and "hunter2secret" not in st.error and st.error
        assert h.sleeps[:3] == [1.0, 2.0, 4.0]
        text = h.metrics.exposition()
        assert "hunter2secret" not in text
        assert 'ttywall_camera_errors_total{source="cam",kind="other"}' in text
    finally:
        await h.close()


async def test_auth_failure_waits_fifteen_minutes():
    p = FakePlugin(fail=AuthError("bad key"))
    h = await hub_of(p)
    try:
        st = h.want("cam", "a", 5)
        await until(lambda: h.sleeps)
        assert h.sleeps[0] == 900.0 and st.error == "bad key"
    finally:
        await h.close()


async def test_last_good_frame_stays_through_an_error():
    class Flaky(FakePlugin):
        async def frames(self, ctx, camera, *, interval):
            yield self.bodies[0]
            raise ConnectionError("lost")

    p = Flaky()
    h = await hub_of(p)
    try:
        st = h.want("cam", "a", 5)
        await until(lambda: st.error)
        assert st.frame is not None
    finally:
        await h.close()


async def test_missing_source_and_stream_limit():
    h = await hub_of(FakePlugin(), max_streams=2)
    try:
        st = h.want("nope", "a", 5)
        await until(lambda: st.error)
        assert "not running" in st.error
        h.want("cam", "b", 5)
        over = h.want("cam", "c", 5)
        assert over.error == "too many cameras shown at once" and ("cam", "c") not in h.active()
    finally:
        await h.close()


async def test_replaced_plugin_instance_is_picked_up():
    p1, p2 = FakePlugin(), FakePlugin()
    cur = [p1]
    h = CameraHub(lambda sid: Src(cur[0]), None, sleep=lambda s: asyncio.sleep(0.001))
    try:
        st = h.want("cam", "a", 5)
        await until(lambda: p1.n)
        cur[0] = p2
        p1.fail = ConnectionError("stopped")
        await until(lambda: p2.n)
    finally:
        await h.close()


async def test_on_frame_callback_and_metrics_without_names():
    woke = []
    p = FakePlugin()
    h = await hub_of(p, on_frame=lambda: woke.append(1))
    try:
        h.want("cam", "Driveway", 5)
        await until(lambda: woke)
        text = h.metrics.exposition()
        assert "ttywall_camera_frames_total" in text and 'source="cam"' in text
        assert "Driveway" not in text and "ttywall_camera_bytes_total" in text
    finally:
        await h.close()


async def test_bad_pictures_are_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = FakePlugin(bodies=[b"<html>not a picture</html>"])
    h = await hub_of(p)
    try:
        st = h.want("cam", "a", 5)
        await until(lambda: st.error)
        assert st.frame is None and st.error == "not a JPEG, PNG or PPM picture"
        assert os.listdir(tmp_path) == []        # nothing is written anywhere
    finally:
        await h.close()


def test_decode_formats_sizes_and_limits(monkeypatch):
    img = gradient(40, 30)
    for body in (jpeg(img), png(img), ppm(img)):
        out = decode(body)
        assert out.mode == "RGB" and out.size == (40, 30)
    big = decode(png(gradient(2400, 1400)))
    assert big.size[0] <= 1920 and big.size[1] <= 1080
    with pytest.raises(DecodeError):
        decode(b"GIF89a" + b"\0" * 20)
    with pytest.raises(DecodeError):
        decode(b"x" * (16 * 1024 * 1024 + 1))
    import ttywall.core.cameras as c
    monkeypatch.setattr(c, "MAX_PIXELS", 100)
    with pytest.raises(DecodeError, match="too many pixels"):
        decode(png(gradient(40, 30)))


async def test_close_leaves_no_tasks():
    p = FakePlugin()
    h = await hub_of(p)
    h.want("cam", "a", 5)
    await until(lambda: p.n)
    await h.close()
    assert p.closed >= 1 and h.active() == []


async def test_a_stop_during_the_generator_cleanup_ends_the_task():
    """A picture is refused and the hub closes the camera's generator; the hub is stopped while that cleanup runs: the
    task must end (it once swallowed the cancellation there, kept retrying and made ``close`` wait forever)."""
    in_cleanup, release = asyncio.Event(), asyncio.Event()
    p = FakePlugin()

    async def frames(self, ctx, camera, *, interval):
        try:
            yield b"<html>not a picture</html>"
            await asyncio.sleep(3600)
        finally:
            in_cleanup.set()
            await release.wait()       # a slow cleanup (an ffmpeg that takes its time to exit)

    p.frames = types.MethodType(frames, p)
    h = await hub_of(p)
    try:
        h.want("cam", "a", 5)
        e = h._entries[("cam", "a")]
        await until(in_cleanup.is_set)      # the decoder refused the picture; aclose() waits in the generator
        e.task.cancel()
        await asyncio.wait({e.task}, timeout=2)     # (wait_for would hang too: it waits for the cancel to finish)
        assert e.task.cancelled()
    finally:
        release.set()
        if e.task.done():
            await asyncio.wait_for(h.close(), 5)
