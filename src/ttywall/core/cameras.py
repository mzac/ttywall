"""Camera pictures for graphics pages (docs/design/cameras.md): one background task per (source, camera), started on
demand, stopped ``linger`` seconds after the last display wanted it. The last good picture is kept in MEMORY ONLY:
never on disk, in the database, in a backup or export, in the state API, in MQTT, in a log or in a metric.

``want()`` is called by every render pass that shows the camera; it returns the shared ``CameraState`` (the scene
reads ``state.frame`` itself, so a new picture is on the screen at the pump's next tick). Plugins deliver encoded
pictures through ``Plugin.frames``; this module decodes them (Pillow, in a small thread pool), limits sizes and
back-offs on failures. Metrics are labelled by source id only, never by camera name or URL."""
from __future__ import annotations

import asyncio
import io
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from ttywall.core.pictures import PICTURE_SOURCE
from ttywall.plugins.base import AuthError

log = logging.getLogger(__name__)

MAX_BYTES = 16 * 1024 * 1024         # one encoded picture
MAX_PIXELS = 40_000_000              # decoded size limit (a decompression bomb is refused before it is decoded)
MAX_SIDE = (1920, 1080)              # pictures are shrunk to fit this
MIN_INTERVAL, MAX_INTERVAL = 0.1, 3600.0   # below 0.5 only for a page with "video: true" (core/camentry.py)
BACKOFF_START, BACKOFF_MAX, AUTH_WAIT = 1.0, 60.0, 900.0
FETCH_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0)
FORMATS = ("JPEG", "PNG", "PPM")

_pool: ThreadPoolExecutor | None = None


def _decoder_pool() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ttywall-cam")
    return _pool


class DecodeError(ValueError):
    """The bytes are not a picture we accept (the message never quotes them)."""


def decode(data: bytes) -> Any:
    """An RGB ``PIL.Image`` of at most ``MAX_SIDE`` from JPEG, PNG or PPM bytes. Raises ``DecodeError``."""
    from PIL import Image

    if len(data) > MAX_BYTES:
        raise DecodeError("picture too large")
    try:
        img = Image.open(io.BytesIO(data), formats=FORMATS)
        if img.size[0] * img.size[1] > MAX_PIXELS:
            raise DecodeError("picture has too many pixels")
        if img.format == "JPEG":
            img.draft("RGB", MAX_SIDE)
        img = img.convert("RGB")
    except DecodeError:
        raise
    except Exception:  # noqa: BLE001 Pillow raises many things; none of their messages are worth showing
        raise DecodeError("not a JPEG, PNG or PPM picture") from None
    if img.size[0] > MAX_SIDE[0] or img.size[1] > MAX_SIDE[1]:
        img.thumbnail(MAX_SIDE, Image.Resampling.BILINEAR, reducing_gap=2.0)
    return img


@dataclass(frozen=True)
class CameraFrame:
    image: Any                       # PIL.Image, RGB, never modified after it is made
    t: float                         # wall-clock time it arrived
    size: tuple[int, int]            # decoded size (after the shrink to MAX_SIDE)
    seq: int
    nbytes: int = 0
    still: bool = False              # an uploaded picture (core/pictures.py): never stale, no time of day
    thumbs: dict = field(default_factory=dict, compare=False, repr=False)   # text thumbnails (render/thumbnail.py)


@dataclass
class CameraState:
    frame: CameraFrame | None = None
    error: str = ""
    last_try: float = 0.0
    interval: float = 5.0
    wanted: bool = True              # False once the task was stopped (the state object stays valid, empty)


@dataclass
class _Entry:
    source: str
    camera: str
    state: CameraState
    wants: dict[float, float] = field(default_factory=dict)   # interval -> last time wanted
    task: asyncio.Task | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    last_want: float = 0.0


def _kind(e: BaseException) -> str:
    import aiohttp

    if isinstance(e, AuthError):
        return "auth"
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    if isinstance(e, DecodeError):
        return "decode"
    if isinstance(e, aiohttp.ClientError):
        return "http"
    if isinstance(e, (EOFError, BrokenPipeError, ConnectionError)):
        return "stream"
    return "other"


class CameraHub:
    """``provider(source_id)`` returns a ``scheduler.FrameSource`` (plugin, ctx, redact) or None."""

    def __init__(self, provider: Callable[[str], Any], metrics: Any = None, *, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, linger: float = 30.0, max_streams: int = 8,
                 on_frame: Callable[[], None] | None = None, sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        self.provider, self.clock, self.wall, self.linger = provider, clock, wall, linger
        self.max_streams, self.on_frame, self._sleep = max_streams, on_frame, sleep
        self._entries: dict[tuple[str, str], _Entry] = {}
        self._reaper: asyncio.Task | None = None
        self._seq = 0
        self._m = None
        if metrics is not None:
            self._m = (metrics.histogram("ttywall_camera_fetch_seconds", "Seconds from request to a decoded camera picture",
                                         ["source"], buckets=FETCH_BUCKETS),
                       metrics.counter("ttywall_camera_frames_total", "Camera pictures received", ["source"]),
                       metrics.counter("ttywall_camera_bytes_total", "Encoded camera picture bytes received", ["source"]),
                       metrics.counter("ttywall_camera_errors_total", "Camera fetch errors", ["source", "kind"]),
                       metrics.gauge("ttywall_camera_active", "Cameras being fetched", []))

    # ---- demand ------------------------------------------------------------------------------------------

    def want(self, source: str, camera: str, interval: float) -> CameraState:
        """Demand for one camera (call on every render pass that shows it). Never blocks."""
        interval = max(MIN_INTERVAL, min(MAX_INTERVAL, float(interval)))
        now = self.clock()
        key = (source, camera)
        e = self._entries.get(key)
        if e is None:
            # uploaded pictures are no stream: they do not take a camera's place
            if source != PICTURE_SOURCE and sum(s != PICTURE_SOURCE for s, _c in self._entries) >= self.max_streams:
                return CameraState(error="too many cameras shown at once", interval=interval)
            e = _Entry(source, camera, CameraState(interval=interval))
            self._entries[key] = e
            e.wants[interval] = now
            e.task = asyncio.get_running_loop().create_task(self._run(e), name=f"camera:{source}")
            self._gauge()
        else:
            if interval not in e.wants:
                e.wants[interval] = now
                self._retarget(e, now)
            e.wants[interval] = now
        e.last_want = now
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.get_running_loop().create_task(self._reap_loop(), name="camera-reaper")
        return e.state

    def peek(self, source: str, camera: str) -> CameraState | None:
        e = self._entries.get((source, camera))
        return e.state if e else None

    def active(self) -> list[tuple[str, str]]:
        return list(self._entries)

    def _interval(self, e: _Entry, now: float) -> float:
        live = [i for i, t in e.wants.items() if now - t <= self.linger]
        return min(live) if live else e.state.interval

    def _retarget(self, e: _Entry, now: float) -> None:
        for i in [i for i, t in e.wants.items() if now - t > self.linger]:
            del e.wants[i]
        iv = self._interval(e, now)
        if iv != e.state.interval:
            e.state.interval = iv
            e.changed.set()

    def reap(self) -> list[tuple[str, str]]:
        """Stop what nobody wanted for ``linger`` seconds (the frame goes with it). Returns the stopped cameras."""
        now = self.clock()
        gone = []
        for key, e in list(self._entries.items()):
            if now - e.last_want > self.linger:
                self._stop(key)
                gone.append(key)
            else:
                self._retarget(e, now)
        return gone

    async def _reap_loop(self) -> None:
        while self._entries:
            await asyncio.sleep(max(0.2, min(2.0, self.linger / 3)))
            self.reap()

    def forget(self, source: str, camera: str) -> None:
        """Drop one camera and its frame now (a changed or deleted picture); the next ``want`` starts it again."""
        self._stop((source, camera))

    def _stop(self, key: tuple[str, str]) -> None:
        e = self._entries.pop(key, None)
        if e is None:
            return
        if e.task is not None:
            e.task.cancel()
        e.state.frame, e.state.wanted = None, False
        self._gauge()

    async def close(self) -> None:
        tasks = []
        for key in list(self._entries):
            t = self._entries[key].task
            self._stop(key)
            if t is not None:
                tasks.append(t)
        if self._reaper is not None:
            self._reaper.cancel()
            tasks.append(self._reaper)
        await asyncio.gather(*tasks, return_exceptions=True)

    def _gauge(self) -> None:
        if self._m is not None:
            self._m[4].set(len(self._entries))

    # ---- the task of one camera ------------------------------------------------------------------------------

    async def _run(self, e: _Entry) -> None:
        backoff = BACKOFF_START
        st = e.state
        while True:
            src = self.provider(e.source)
            redact: Callable[[str], str] = (lambda s: s[:120])
            gen = None
            try:
                if src is None:
                    raise RuntimeError("camera source is not running")
                redact = src.redact
                st.last_try = self.wall()
                e.changed.clear()
                st.interval = self._interval(e, self.clock())
                gen = src.plugin.frames(src.ctx, e.camera, interval=st.interval)
                t_req = time.perf_counter()
                while True:
                    nxt = asyncio.ensure_future(gen.__anext__())
                    chg = asyncio.ensure_future(e.changed.wait())
                    try:
                        await asyncio.wait({nxt, chg}, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        chg.cancel()
                        if not nxt.done():
                            nxt.cancel()
                            # the generator's own cleanup (ffmpeg killed) runs before a new one starts
                            await asyncio.gather(nxt, return_exceptions=True)
                    if not nxt.done() or nxt.cancelled():
                        break                         # the interval changed: a new generator
                    try:
                        data = nxt.result()
                    except StopAsyncIteration:
                        raise EOFError("camera stream ended") from None
                    img = await asyncio.get_running_loop().run_in_executor(_decoder_pool(), decode, data)
                    self._seq += 1
                    st.frame = CameraFrame(img, self.wall(), img.size, self._seq, len(data),
                                           still=e.source == PICTURE_SOURCE)
                    st.error, st.last_try = "", self.wall()
                    backoff = BACKOFF_START
                    if self._m is not None:
                        self._m[0].observe(time.perf_counter() - t_req, source=e.source)
                        self._m[1].inc(source=e.source)
                        self._m[2].inc(len(data), source=e.source)
                    t_req = time.perf_counter()
                    if self.on_frame is not None:
                        self.on_frame()
                    if e.changed.is_set():
                        break
                continue                              # interval changed
            except asyncio.CancelledError:
                raise
            except BaseException as ex:  # noqa: BLE001 anything a camera does is a failure of that camera only
                if isinstance(ex, (KeyboardInterrupt, SystemExit)):
                    raise
                kind = _kind(ex)
                msg = str(ex) or type(ex).__name__
                before, st.error = st.error, redact(msg)[:120]
                st.last_try = self.wall()
                if self._m is not None:
                    self._m[3].inc(source=e.source, kind=kind)
                if st.error != before:    # once per distinct failure, not once per retry
                    log.warning("camera of source %s: %s (%s)", e.source, kind, st.error)   # never the camera name or a URL
                wait = AUTH_WAIT if kind == "auth" else backoff
                backoff = min(backoff * 2, BACKOFF_MAX)
                if self.on_frame is not None:
                    self.on_frame()
            finally:
                if gen is not None:
                    try:
                        await asyncio.shield(gen.aclose())
                    except asyncio.CancelledError:
                        raise          # a stop that lands here must end the task (aclose goes on, shielded)
                    except BaseException:  # noqa: BLE001 closing must not fail the task
                        pass
            await self._sleep(wait)
