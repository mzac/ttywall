"""The graphics pump (D26, docs/wire.md section 5): one task per display that shows a graphics page. Each tick it
renders the scene "now", diffs against the last picture SENT, and writes the changed rectangles as ``P`` frames.

* At most ONE picture is unacknowledged (the client acks each picture with ``A``). A tick that finds the window
  full, or the session's write queue not empty, is skipped and counted: nothing is ever queued, and because a scene
  is a closed form of time nothing goes stale.
* ``G on`` is sent before every key picture (first picture, ``R`` from the client, a screen that was switched
  off and on again, a palette change); a key picture covers everything.
* Rendering, diffing and zlib run in ONE shared worker thread (graphics cannot take more than one core; Pillow and
  zlib release the GIL). The scene may be fed from the event loop through ``with_scene`` (same lock).
* The rate follows the measured render time and ack latency (halves down to 5 fps, recovers slowly). Before it lowers the
  rate, a scene that animates (``LayerScene``, #562) is told to move less: ``motion_scale`` 1 -> 0.5 -> 0 (still frames);
  it goes back up one step after ``MOTION_CALM`` seconds of calm. Overload counts a spent bandwidth cap too.

Pillow is imported lazily (``ttywall.render.gfx``): without it nothing here runs and the server stays text-only.
"""
from __future__ import annotations

import asyncio
import logging
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from ttywall.render import night
from ttywall.transport import wire

log = logging.getLogger("ttywall.gfx")

ACK = struct.Struct("<IH")        # seq, milliseconds the client needed (u16, clipped)
MIN_FPS, MAX_FPS, FPS_FLOOR = 1.0, 30.0, 5.0
ACK_TIMEOUT = 10.0                # an ack that never comes (with an empty write queue) reopens the window with a key picture
ADAPT_EVERY = 2.0                 # seconds between rate decisions
MOTION_CALM = 60.0                # seconds without overload before animation steps back up (#562)
BUDGET = 0.4                      # share of one core the pump may use (render + diff + encode)
CHEAP_OFF = 0.6                    # the cheaper afterglow stays until the load is below this share of SLOW_LOAD
FAST_LEVEL = 1                    # zlib level of delta pictures while the server is short of CPU (#174)
SLOW_LOAD = 0.5 * BUDGET          # above this share of one core (a fifth) the deltas use FAST_LEVEL

_pool: ThreadPoolExecutor | None = None


def pool() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ttywall-gfx")
    return _pool


def rotate_picture(img: Any, quarter_turns: int) -> Any:
    """The upright picture as the framebuffer of a rotated console holds it: turned clockwise by ``quarter_turns``
    (fbcon ``rotate`` 1 = 90, 2 = 180, 3 = 270). Palette and mode are kept, so the encoders and the differ work on
    the rotated picture as on any other."""
    from PIL import Image

    op = {1: Image.Transpose.ROTATE_270, 2: Image.Transpose.ROTATE_180, 3: Image.Transpose.ROTATE_90}.get(quarter_turns % 4)
    return img if op is None else img.transpose(op)


def rotate_box(box: "tuple[int, int, int, int]", quarter_turns: int, w: int, h: int) -> "tuple[int, int, int, int]":
    """A box ``(x, y, w, h)`` of the upright picture as it lies in the framebuffer of size ``w`` x ``h`` of a
    console turned by ``quarter_turns`` (the same mapping as ``rotate_picture``)."""
    x, y, bw, bh = box
    q = quarter_turns % 4
    if q == 1:
        return w - y - bh, x, bh, bw
    if q == 2:
        return w - x - bw, h - y - bh, bw, bh
    if q == 3:
        return y, h - x - bw, bh, bw
    return x, y, bw, bh


def parse_ack(payload: bytes) -> tuple[int, int]:
    if len(payload) != ACK.size:
        raise wire.WireError("bad A frame")
    return ACK.unpack(payload)


class GfxPump:
    """``session`` needs: ``gfx`` (the client's validated capability dict), ``viewer`` (``screen_on``), ``dead``,
    ``queued`` and ``send_frame(type, payload, check=True)``. ``make_scene(w, h, fmt)`` returns a scene."""

    def __init__(self, session: Any, make_scene: Callable[[int, int, str], Any], *, fps: float = 15.0,
                 scale: int = 1, max_kbs: float = 0.0, level: int = 6, tolerance: int = 8,
                 layer: "list[tuple[int, int, int, int]] | None" = None, cell: "tuple[int, int] | None" = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        from ttywall.render.gfx.encoder import PictureEncoder, g_on

        caps = session.gfx
        if scale not in caps["scale"]:
            raise ValueError(f"the display cannot scale by {scale}")
        self.session, self._clock, self._wall = session, clock, wall
        self.scale = scale
        self.size = (caps["w"] // scale, caps["h"] // scale)    # what the client draws (the framebuffer)
        self.rotate = int(caps.get("rotate", 0)) % 4               # console rotation, quarter turns clockwise (#147)
        self.scene_size = self.size[::-1] if self.rotate % 2 else self.size   # what the scene draws: the upright picture
        self.cap = max(0.0, float(max_kbs)) * 1000.0     # bytes per second the display may use (0 = no cap)
        self._tokens = self.cap
        self._refill_at = clock()
        self.capped = 0                      # ticks skipped because the bandwidth cap was spent
        self.base_fps = max(MIN_FPS, min(MAX_FPS, float(fps), float(caps["fps"])))
        self.fps = self.base_fps
        # pixel boxes over the text console (#149): the caller's boxes are of the upright picture; G, the encoder and the
        # client work with where they lie in the framebuffer (a turned console, #543)
        self.layer = [rotate_box(tuple(b), self.rotate, *self.size) for b in layer] if layer else None
        self.cell = tuple(cell) if cell else None
        if self.layer is not None and (scale != 1 or self.cell is None or not caps.get("layer")):
            raise ValueError("the display cannot show a pixel layer")
        self.scene = make_scene(self.scene_size[0], self.scene_size[1], caps["fmt"])
        self.lock = threading.Lock()
        self._pending: list[Callable[[Any], Any]] = []  # feeds from the event loop, applied by the worker (with_scene_async)
        self._pending_lock = threading.Lock()
        self.truecolour = bool(getattr(self.scene, "truecolour", False))
        if self.truecolour:      # camera pictures: the client's own pixel format, tolerant differ (docs/wire.md 5.1)
            from ttywall.render.gfx.truecolour import TrueColourEncoder, truecolour_format

            name = truecolour_format(caps["fmt"])
            if name is None or name not in caps.get("enc", ()):
                raise ValueError("the display offers no true-colour encoding")
            self._tolerance = tolerance      # for camera pictures; a drawn scene is compared exactly (``exact``, #774)
            self._enc = TrueColourEncoder(caps["fmt"], tolerance, clip=self.layer)
            self._g_enc: str | None = name
        else:
            self._enc = PictureEncoder(level)
            self._g_enc = None
        self.look = night.PLAIN              # night look and brightness (#799), applied to what is sent
        self._g_on = g_on
        self.need_key = True
        self._last_img: Any = None           # the picture of the last render, to spot a scene that returned it again
        self.status: tuple | None = None     # the line of a page shown as screensaver (render/gfx/status.py), #905
        self._last_status: tuple | None = None
        self.inflight: int | None = None
        self.sent_at = 0.0
        self._idle = False
        self._task: asyncio.Future | None = None
        self.on = False                      # G on sent and no G off since
        # counters (docs/wire.md, metrics in the web layer)
        self.frames = self.skipped = self.keys = self.bytes = 0
        self.render_seconds = 0.0
        self.last_render_ms = 0.0
        self.last_ack_ms = 0.0               # client side time reported in the ack
        self.last_rtt_ms = 0.0               # send -> ack
        self._load = self._rtt = 0.0         # smoothed: render seconds per second, ack round trip
        self._adapt_at = clock()
        self._calm_since = clock()
        self._motion_calm_since = clock()
        self._capped_seen = 0
        self._hinted = False                 # the "turn the sweep off" hint is logged once (and shown as stats "slow")
        self.motion = 1.0                    # animation step the pump allows (the scene's motion_scale)
        self._set_motion(1.0, log_it=False)

    # ---- control ---------------------------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self._task is None:
            if self.layer is not None and not self.session.dead:
                # S2 (docs/design/cameras.md): G goes out NOW, before the text paint of the same render pass, so that
                # the client has dropped the boxes it had before the page's text is repainted over them
                self.session.send_frame("G", self._g_payload())
                self.on, self._g_early = True, True
            self._task = asyncio.ensure_future(self._run())

    _g_early = False

    def _g_payload(self) -> bytes:
        w, h = self.size
        if self._g_enc:
            return self._g_on(w, h, self.scale, enc=self._g_enc, layer=self.layer, cell=self.cell)
        return b""

    def stop(self, *, send_off: bool = True) -> None:
        """End the pump. ``G off`` is sent when graphics was on; the caller has already sent the text paint of the
        page that follows (the console keeps it in the VT's text buffer, KD_TEXT then shows it at once)."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.on and send_off and not self.session.dead:
            self.session.send_frame("G", self._g_off())
        self.on = False

    @staticmethod
    def _g_off() -> bytes:
        from ttywall.render.gfx.encoder import g_off
        return g_off()

    def request_key(self) -> None:
        """``R`` from the client (it left graphics by itself): G on + a key picture at the next free tick."""
        self.need_key = True

    @property
    def night(self) -> bool:
        return self.look.red

    def set_look(self, lk: night.Look) -> None:
        """The night look / brightness changed: one key picture (with its palette) shows it; no cost afterwards for
        the indexed encoding, a filter over the changed rectangles for true colour."""
        if lk == self.look:
            return
        self.look = lk
        self.with_scene_async(lambda sc, _n=lk.red: setattr(sc, "night", _n))
        self.need_key = True

    def ack(self, seq: int, ms: int) -> None:
        if seq != self.inflight:
            return                           # late or unknown: ignore
        self.inflight = None
        self.last_ack_ms = float(ms)
        self.last_rtt_ms = (self._clock() - self.sent_at) * 1000.0
        self._rtt = self.last_rtt_ms if not self._rtt else 0.7 * self._rtt + 0.3 * self.last_rtt_ms

    def set_status(self, status: "tuple[str, bool, bool, int] | None") -> None:
        """``(text, alert, at the top, shift)`` to draw over every picture, or None."""
        self.status = status

    def with_scene(self, fn: Callable[[Any], Any]) -> Any:
        """Run ``fn(scene)`` while no render is going on (alerts, facts)."""
        with self.lock:
            self._apply_pending()          # what was fed before is in the scene before this reads or writes
            return fn(self.scene)

    def with_scene_async(self, fn: Callable[[Any], Any]) -> None:
        """Feed the scene without waiting: ``fn(scene)`` runs in the worker before the next render (or before the
        next ``with_scene``), in the order given. For callers on the event loop that need no return value, so the
        loop never waits for a render that is in progress."""
        with self._pending_lock:
            self._pending.append(fn)
        # no render in progress (or the worker is not running at all: screen off, a picture waiting for its ack): apply
        # now, so the queue never grows while nothing would drain it
        if self.lock.acquire(blocking=False):
            try:
                self._apply_pending()
            finally:
                self.lock.release()

    def _apply_pending(self) -> None:
        """With ``self.lock`` held."""
        with self._pending_lock:
            todo, self._pending = self._pending, []
        for fn in todo:
            try:
                fn(self.scene)
            except Exception:  # noqa: BLE001 - one bad feed must not stop the pictures
                log.exception("scene feed failed")

    # ---- the loop --------------------------------------------------------------------------------------------

    async def _run(self) -> None:
        try:
            nxt = self._clock()
            while not self.session.dead:
                now = self._clock()
                if now < nxt:
                    await asyncio.sleep(nxt - now)
                await self.tick()
                nxt = max(nxt + 1.0 / self.fps, self._clock())  # never catch up: a late tick is just a later picture
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a scene bug must not take the session down
            log.exception("graphics pump of display %s stopped", getattr(getattr(self.session, "row", None), "id", "?"))
            self.stop()

    async def tick(self) -> bool:
        """One tick; True when a picture was sent."""
        v = self.session.viewer
        if v is None or not v.screen_on:
            self._idle = True                # screen off: nothing is rendered; the client left graphics itself
            return False
        if self._idle:
            self._idle, self.need_key, self._g_early = False, True, False
        if self.inflight is not None:
            if self._clock() - self.sent_at > ACK_TIMEOUT and self.session.queued == 0:
                self.inflight, self.need_key = None, True
            else:
                self.skipped += 1
                return False
        if self.session.queued > 0:
            self.skipped += 1
            return False
        if self.cap:
            now = self._clock()
            self._tokens = min(self.cap, self._tokens + (now - self._refill_at) * self.cap)
            self._refill_at = now
            if self._tokens < 0:             # the last picture(s) used more than the cap allows: wait for the balance
                self.skipped += 1
                self.capped += 1
                return False
        key, self.need_key = self.need_key, False
        loop = asyncio.get_running_loop()
        try:
            msgs, pal, render_s = await loop.run_in_executor(pool(), self._work, self._wall(), key)
        except BaseException:
            if key:
                self.need_key = True
            raise
        if self.session.dead:
            return False
        if key:
            if not msgs:                     # cannot happen (a key picture is never empty), but never send a bare G on
                self.need_key = True
                return False
            w, h = self.size
            if self._g_early:
                self._g_early = False        # a layer's G went out at start(), before the text of that pass
            elif self._g_enc:
                self.session.send_frame("G", self._g_payload())
            else:
                self.session.send_frame("G", self._g_on(w, h, self.scale, pal))
            self.on = True
            self.keys += 1
        if not msgs:
            self._account(render_s, 0)
            return False
        for m in msgs:
            self.session.send_frame("P", m, check=False)
        self.inflight, self.sent_at = self._enc.seq, self._clock()
        n = sum(len(m) for m in msgs)
        self.frames += 1
        self.bytes += n
        self._tokens -= n
        self._account(render_s, n)
        self._adapt()
        return True

    def _work(self, t: float, key: bool) -> tuple[list[bytes], bytes, float]:
        t0 = time.perf_counter()
        lk = self.look
        if self.truecolour:
            self._enc.post = (lambda im, _l=lk: night.image(im, _l)) if lk.active else None
        with self.lock:
            self._apply_pending()
            if hasattr(self.scene, "cheap_fade"):
                self._set_cheap_fade()
            if hasattr(self.scene, "max_fps"):
                self.scene.max_fps = self.fps          # a box never moves faster than the pictures go out
            img = self.scene.render(t)
            status = self.status
            if img is self._last_img and status == self._last_status and not key:
                return [], b"", time.perf_counter() - t0       # the very same picture (a steady scene): nothing to diff
            self._last_img, self._last_status = img, status
            if status is not None:
                from ttywall.render.gfx.status import draw_status

                img = draw_status(img, *status)
            if self.rotate:
                img = rotate_picture(img, self.rotate)
            pal = night.palette(self.scene.palette(), lk) if key and not self.truecolour else b""
        # the lock is let go before diffing and zlib: only this worker touches the encoder, and the feeders of the
        # event loop only change the scene, so they wait for the render but not for the encoding
        if key:
            self._enc.reset()
        if key:
            msgs = self._enc.key(img)
        elif self.truecolour:
            self._enc.tol = 0 if getattr(self.scene, "exact", False) else self._tolerance
            msgs = self._enc.delta(img)
        else:
            # a server short of CPU trades bandwidth for time: level 1 is about 2.3 times faster than 6 (#174)
            msgs = self._enc.delta(img, FAST_LEVEL if self._load > SLOW_LOAD else None)
        return msgs, pal, time.perf_counter() - t0

    # ---- rate ------------------------------------------------------------------------------------------------

    def _set_cheap_fade(self) -> None:
        """The radar's afterglow in 256 steps instead of 65536 while the server is short of CPU (the zlib rule, #174), with
        some hysteresis so that the saving does not switch it straight back; the exact afterglow is the default."""
        on = self._load > SLOW_LOAD or (self.scene.cheap_fade and self._load > SLOW_LOAD * CHEAP_OFF)
        if on != self.scene.cheap_fade:
            self.scene.cheap_fade = on
            self._last_img = None                    # the next picture differs a little: never skip it as "the same"
            log.info("graphics of display %s: %s afterglow", getattr(getattr(self.session, "row", None), "id", "?"),
                     "cheaper (stepped)" if on else "exact")

    def _account(self, render_s: float, nbytes: int) -> None:
        self.render_seconds += render_s
        self.last_render_ms = render_s * 1000.0
        # smoothed cost of one tick, as a share of a core at the current rate
        self._load = (0.7 * self._load + 0.3 * render_s * self.fps) if self._load else render_s * self.fps

    def _set_motion(self, scale: float, *, log_it: bool = True) -> None:
        """Tell an animating scene how much to move (1, 0.5, 0); a scene that cannot animate is left alone."""
        if not hasattr(self.scene, "set_motion_scale"):
            return
        self.motion_before, self.motion = getattr(self, "motion", 1.0), scale
        self.with_scene_async(lambda sc, _s=scale: (sc.set_motion_scale(_s), setattr(sc, "max_fps", self.fps)))
        if log_it:
            did = getattr(getattr(self.session, "row", None), "id", "?")
            if scale < self.motion_before:
                log.warning("graphics link of display %s is overloaded or capped: pixel motion %s", did,
                            "slowed to half" if scale > 0 else "stopped (still frames)")
            else:
                log.info("graphics link of display %s is calm again: pixel motion %s", did,
                         "back to full" if scale >= 1 else "at half")

    def _adapt(self) -> None:
        now = self._clock()
        if now - self._adapt_at < ADAPT_EVERY:
            return
        self._adapt_at = now
        period_ms = 1000.0 / self.fps
        capped_now, self._capped_seen = self.capped > self._capped_seen, self.capped
        overloaded = self._load > BUDGET or self._rtt > 2 * period_ms
        floor = min(FPS_FLOOR, self.base_fps)
        # only a scene in which some box asks for motion (and the display allows it): a layer of camera boxes alone
        # goes straight to a lower rate, without a word about motion
        animating = hasattr(self.scene, "set_motion_scale") and bool(getattr(self.scene, "wants_motion", False))
        if (overloaded or capped_now) and animating and self.motion > 0:
            # motion goes first: it is the first thing to give up, before data updates slow down
            self._calm_since = self._motion_calm_since = now
            self._set_motion(0.5 if self.motion > 0.5 else 0.0)
            return
        if overloaded or capped_now:
            self._motion_calm_since = now
        elif animating and self.motion < 1.0 and now - self._motion_calm_since > MOTION_CALM and self.fps >= self.base_fps:
            self._motion_calm_since = now
            self._set_motion(1.0 if self.motion >= 0.5 else 0.5)
        if overloaded:
            self._calm_since = now
            cost = self._load / self.fps                     # smoothed seconds of work per picture
            self.fps = max(floor, self.fps / 2)
            if self.fps < self.base_fps and not self._hinted and self._load > BUDGET and getattr(self.scene, "sweeping", False):
                self._hinted = True          # only for CPU: a slow link is not helped by turning the sweep off
                log.warning("graphics of display %s: the server needs %.0f ms per picture, the sweep runs at %.1f fps; "
                            "turning the sweep off ('s' on the display, or 'sweep: false' on the radar page) or a lower fps "
                            "for the display saves CPU", getattr(getattr(self.session, "row", None), "id", "?"),
                            cost * 1000.0, self.fps)
        elif now - self._calm_since > 10.0 and self.fps < self.base_fps and self._load < BUDGET / 2 \
                and self._rtt < period_ms:
            self._calm_since = now
            self.fps = min(self.base_fps, self.fps * 1.25)

    def stats(self) -> dict[str, Any]:
        return {"fps": round(self.fps, 1), "frames": self.frames, "skipped": self.skipped, "capped": self.capped, "keys": self.keys,
                "bytes": self.bytes, "render_seconds": round(self.render_seconds, 3),
                "motion": self.motion, "ack_ms": self.last_ack_ms, "rtt_ms": round(self.last_rtt_ms, 1), "scale": self.scale,
                "slow": self._hinted}
