"""The display stream: ``GET /api/v1/display/ws`` (docs/wire.md v2).

One WebSocket per display. Each binary message is one frame. The key is checked before the upgrade; after it
the first frame must be ``J`` within 5 s. The viewer registry (render loop, pages, screen state) is shared with
the SSH pty viewer. The session re-checks the key against the database every 2 s, so a revoke made by another
process (the CLI) also ends the stream within 2 s.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any

from aiohttp import WSMsgType, web

from ttywall.core.screensaver import PIXEL_SAVERS
from ttywall.core import clientver
from ttywall.core.dashboards import FONT_NAME
from ttywall.render.term import BORDER_STYLES, profile_for_term
from ttywall.transport import wire
from ttywall.transport.viewers import Viewer
from ttywall.web.auth import ApiError

log = logging.getLogger("ttywall.display")

HELLO_TIMEOUT = 5.0
TICK = 2.0  # heartbeat interval and key re-check interval
WRITE_BUFFER_LIMIT = 256 * 1024
MAX_DIM = 1000
DATA_CHUNK = 64 * 1024
FONT_WAIT = 2.0  # seconds to wait for the client to report a font change before the first paint
RECORD_EVERY = 5.0  # at most one database write per display every few seconds
CLOCK_SAMPLES = 8  # clock check (#391): the skew comes from the shortest round trip among the last few status frames
CLOCK_SAMPLE_AGE = 300.0  # ... not older than five minutes, so a real step of the clock shows within that time

CLOSE_SHUTDOWN, CLOSE_PROTOCOL, CLOSE_REVOKED, CLOSE_DISABLED, CLOSE_REPLACED = 1001, 4400, 4401, 4403, 4409
CLOSE_OVERLOAD = 1013
CLOSE_RFC_PROTOCOL = 1002  # RFC 6455: an unmasked frame from a client


class MaskGuard:
    """RFC 6455 5.1: a server MUST close the connection when a client frame is not masked. aiohttp's reader
    accepts such frames, so this sits in front of it: a header-only state machine that checks the mask bit of
    every frame and hands the bytes on unchanged; on the first unmasked frame it drops the data and calls
    ``on_violation``. Payload bytes are skipped in bulk, only frame headers are looked at."""

    def __init__(self, inner: Any, on_violation: Any) -> None:
        self.inner, self.on_violation = inner, on_violation
        self._hdr = bytearray()
        self._skip = 0
        self.bad = False

    def feed_eof(self) -> None:
        self.inner.feed_eof()

    def feed_data(self, data: Any) -> Any:
        if self.bad:
            return False, b""
        data = bytes(data)
        i, n = 0, len(data)
        while i < n:
            if self._skip:
                k = min(self._skip, n - i)
                self._skip -= k
                i += k
                continue
            self._hdr.append(data[i])
            i += 1
            h = self._hdr
            if len(h) < 2:
                continue
            if not h[1] & 0x80:
                self.bad = True
                self.on_violation()
                return False, b""
            ln7 = h[1] & 0x7F
            if len(h) < 2 + (2 if ln7 == 126 else 8 if ln7 == 127 else 0) + 4:
                continue
            self._skip = int.from_bytes(h[2:4], "big") if ln7 == 126 else (
                int.from_bytes(h[2:10], "big") if ln7 == 127 else ln7)
            self._hdr = bytearray()
        return self.inner.feed_data(data)


def install_mask_guard(request: web.Request, on_violation: Any) -> bool:
    """Put a ``MaskGuard`` in front of the WebSocket reader of this (just upgraded) connection."""
    proto = request.protocol
    inner = getattr(proto, "_payload_parser", None)
    if inner is None or not hasattr(inner, "feed_data"):
        log.debug("cannot check frame masking with this aiohttp version")
        return False
    proto._payload_parser = MaskGuard(inner, on_violation)
    return True


class DisplayHub:
    """The live sessions, by display id."""

    def __init__(self) -> None:
        self.sessions: dict[str, "DisplaySession"] = {}
        self.announced_pin: str = ""  # a staged certificate's pin (3.7), sent to every session, now and later
        self.announced_to: set[str] = set()  # display ids it was sent to
        self.pins_seen: dict[str, set[str]] = {}  # display id -> the extra pins its client reports as stored (S "pins")

    def announce_pin(self, pin: str) -> int:
        """Send ``C {"pin": ...}`` to every connected display and to each one that connects while it is staged.
        An empty pin ends the announcement. Returns the number of displays told now."""
        self.announced_pin = pin
        self.announced_to = set()
        self.pins_seen = {}
        n = 0
        for s in list(self.sessions.values()):
            if pin and s.send_pin(pin):
                n += 1
        return n

    def connected(self, display_id: str) -> bool:
        return display_id in self.sessions

    def close_display(self, display_id: str, code: int, message: str) -> bool:
        s = self.sessions.get(display_id)
        if s is None:
            return False
        s.close(code, message)
        return True

    def send_control(self, display_id: str, obj: dict) -> bool:
        s = self.sessions.get(display_id)
        if s is None:
            return False
        s.send_control(obj)
        return True

    def rekey(self, display_id: str, key: str) -> bool:
        """Send a replacement key inside the live stream. The session switches the hash it re-checks every
        2 s to the new key once the client confirms it (S frame with the new key id); otherwise retiring the
        old key would end this very session as "revoked"."""
        s = self.sessions.get(display_id)
        if s is None:
            return False
        s.pending_key = (key.split("_")[1], hashlib.sha256(key.encode()).hexdigest())
        s.send_control({"rekey": {"api_key": key}})
        return True

    def start_graphics(self, display_id: str, make_scene: Any, **kw: Any) -> Any:
        s = self.sessions.get(display_id)
        return s.start_graphics(make_scene, **kw) if s else None

    def stop_graphics(self, display_id: str) -> None:
        s = self.sessions.get(display_id)
        if s is not None:
            s.stop_graphics()

    def caps(self, display_id: str) -> list[str]:
        s = self.sessions.get(display_id)
        return list(s.caps) if s else []


def bearer(request: web.Request) -> str:
    h = request.headers.get("Authorization", "")
    return h[7:].strip() if h[:7].lower() == "bearer " else ""


class DisplaySession:
    def __init__(self, ctx: Any, ws: web.WebSocketResponse, row: Any, key_hash: str, address: str,
                 used_previous: bool, web_url: str = "") -> None:
        self.ctx, self.ws, self.row, self.key_hash, self.address = ctx, ws, row, key_hash, address
        self.web_url = web_url  # the address the display connected to: the web interface answers there too (no secret)
        self.used_previous = used_previous
        self.queue: asyncio.Queue[tuple[bytes, bool]] = asyncio.Queue()
        self.queued = 0  # all queued bytes (the pump asks whether anything is left)
        self.queued_text = 0  # queued bytes of checked frames only: the 256 KiB limit is theirs, not the pictures'
        self.dead = False
        self.viewer: Viewer | None = None
        self.caps: list[str] = []
        self.fonts: tuple[str, ...] = ()
        self.hello: dict[str, Any] = {}
        self.gfx: dict[str, Any] | None = None  # the client's framebuffer (validated), None = text only
        self.gfx_pump: Any = None
        self.close_code: int | None = None
        self.pending_key: tuple[str, str] | None = None  # (key id, hash) sent in a rekey, not yet confirmed
        self._last_record = 0.0
        self._recorded_update: dict | None = None
        self._clock_samples: list[tuple[float, float, float]] = []  # (monotonic, offset, round trip) of recent S frames (#391)
        self._close_task: asyncio.Future | None = None

    def send_pin(self, pin: str) -> bool:
        if self.dead:
            return False
        self.send_control({"pin": pin})
        self.ctx.hub.announced_to.add(self.row.id)
        return True

    # ---- output (sync callbacks of the registry -> a queue drained by the writer task) ---------------------------

    def _enqueue(self, data: bytes, check: bool = True) -> None:
        if self.dead:
            return
        if check:
            if self.queued_text + len(data) > WRITE_BUFFER_LIMIT:
                log.warning("display %s: write buffer over limit, closing", self.row.id)
                self.close(CLOSE_OVERLOAD, "too slow")
                return
            self.queued_text += len(data)
        self.queued += len(data)
        self.queue.put_nowait((data, check))

    def send_data(self, data: bytes) -> None:
        for i in range(0, len(data), DATA_CHUNK):
            self._enqueue(wire.encode_frame("D", data[i:i + DATA_CHUNK]))

    def send_control(self, obj: dict) -> None:
        self._enqueue(wire.encode_json("C", obj))

    def send_frame(self, ftype: str, payload: bytes, check: bool = True) -> None:
        """One frame of any type. ``P`` frames pass ``check=False``: the graphics pump keeps at most one picture
        in flight itself, so they are never queued behind each other and the 256 KiB limit (for ``D``) is not theirs."""
        self._enqueue(wire.encode_frame(ftype, payload), check)

    # ---- graphics (D26, docs/wire.md section 5) -------------------------------------------------------------------

    def start_graphics(self, make_scene: Any, *, fps: float = 15.0, scale: int = 1, max_kbs: float = 0.0,
                       tolerance: int = 8, layer: Any = None, cell: Any = None) -> Any:
        """Show a graphics page: ``make_scene(w, h, fmt)`` builds the scene for this display's framebuffer. Returns
        the pump, or None when the client cannot draw pixels (the text layout stays). The caller feeds the scene
        through ``pump.with_scene``."""
        if self.gfx is None or self.dead:
            return None
        was_on = self.gfx_pump is not None and self.gfx_pump.on
        self.stop_graphics(send_off=False)  # replaced in graphics: the console must not show the text in between
        from ttywall.transport.gfxpump import GfxPump

        scale = scale if scale in self.gfx["scale"] else 1
        try:
            self.gfx_pump = GfxPump(self, make_scene, fps=fps, scale=scale, max_kbs=max_kbs, tolerance=tolerance,
                                    layer=layer, cell=cell)
        except Exception:
            if was_on:  # the text that follows must be visible
                self.send_frame("G", GfxPump._g_off())
            raise
        self.gfx_pump.on = was_on  # the client is still in graphics: a stop before the first picture must send G off
        self.gfx_pump.start()
        return self.gfx_pump

    def stop_graphics(self, *, send_off: bool = True) -> None:
        """Leave graphics: the caller has already queued the text paint of the next page as ``D`` (the console
        keeps it invisibly), then ``G off`` makes the kernel show it."""
        pump, self.gfx_pump = self.gfx_pump, None
        if pump is not None:
            pump.stop(send_off=send_off)

    async def _writer(self) -> None:
        try:
            while True:
                data, checked = await self.queue.get()
                self.queued = max(0, self.queued - len(data))
                if checked:
                    self.queued_text = max(0, self.queued_text - len(data))
                await self.ws.send_bytes(data)
        except (ConnectionError, RuntimeError, asyncio.CancelledError):
            pass

    # ---- closing -------------------------------------------------------------------------------------------------

    def close(self, code: int, message: str) -> None:
        if self.close_code is None:
            self.close_code = code
            self._close_task = asyncio.ensure_future(self._close(code, message))  # keep a reference

    async def _close(self, code: int, message: str) -> None:
        self.dead = True
        try:
            await asyncio.wait_for(self.ws.close(code=code, message=message.encode()), 3.0)
        except Exception:  # noqa: BLE001 - the peer is gone or slow; the receive loop ends either way
            pass

    def _replaced(self) -> None:
        self.viewer = None  # the registry already dropped it
        self.close(CLOSE_REPLACED, "another device is using this display's key")

    # ---- the session ----------------------------------------------------------------------------------------------

    async def run(self) -> None:
        ctx = self.ctx
        writer = asyncio.ensure_future(self._writer())
        ticker: asyncio.Future | None = None
        try:
            hello = await self._read_hello()
            if hello is None:
                return
            ticker = asyncio.ensure_future(self._ticker())
            await self._receive_loop()
        finally:
            self.dead = True
            self.stop_graphics(send_off=False)
            for t in (ticker, writer):
                if t is not None:
                    t.cancel()
            if self.viewer is not None:
                ctx.registry.remove(self.viewer)
                self.viewer = None
            if ctx.hub.sessions.get(self.row.id) is self:
                del ctx.hub.sessions[self.row.id]
            try:
                ctx.displays.record_seen(self.row.id, self.address)
            except Exception:  # noqa: BLE001 - the database may be closing at shutdown
                pass

    async def _read_hello(self) -> dict | None:
        try:
            msg = await asyncio.wait_for(self.ws.receive(), HELLO_TIMEOUT)
        except asyncio.TimeoutError:
            await self._protocol_error("no hello within %.0f s" % HELLO_TIMEOUT)
            return None
        if msg.type != WSMsgType.BINARY:
            if msg.type == WSMsgType.TEXT:
                await self._protocol_error("text message")
            return None
        try:
            ftype, payload = wire.split_frame(msg.data)
            if ftype != b"J":
                raise wire.WireError("first frame must be J")
            hello = wire.parse_json(payload)
            if hello.get("proto") != wire.PROTO:
                raise wire.WireError("unsupported protocol version")
            cols, rows = hello.get("cols"), hello.get("rows")
            if not (isinstance(cols, int) and isinstance(rows, int) and not isinstance(cols, bool)
                    and 1 <= cols <= MAX_DIM and 1 <= rows <= MAX_DIM):
                raise wire.WireError("bad size in hello")
        except wire.WireError as e:
            await self._protocol_error(str(e))
            return None
        term = hello.get("term")
        caps = hello.get("caps")
        self.caps = [c for c in caps if isinstance(c, str)][:16] if isinstance(caps, list) else []
        self.hello = {k: hello[k] for k in ("client", "cols", "rows", "term", "hostname") if k in hello}
        self.hello.update(clientver.clean_hello(hello))   # sha256 + build id of the client (#154)
        if hello.get("glyphs") in ("blocks", "basic"):
            self.hello["glyphs"] = hello["glyphs"]
        if isinstance(hello.get("borders"), list):  # border glyphs in the client's font (#543)
            self.hello["borders"] = [s for s in BORDER_STYLES if s in hello["borders"]]
        if hello.get("rotate") in (1, 2, 3) and not isinstance(hello.get("rotate"), bool):
            self.hello["rotate"] = hello["rotate"]      # console rotation, quarter turns clockwise (#147)
        if isinstance(hello.get("font"), str) and FONT_NAME.match(hello["font"]):
            self.hello["font"] = hello["font"]
        fonts = hello.get("fonts")
        self.fonts = tuple(f for f in fonts[:200] if isinstance(f, str) and FONT_NAME.match(f)) \
            if isinstance(fonts, list) else ()
        if self.fonts:
            self.hello["fonts"] = [f for f in self.fonts if len(f) <= 40][:60]
        self.gfx = _clean_gfx(hello.get("gfx")) if "gfx" in self.caps else None
        if self.gfx is None:
            self.caps = [c for c in self.caps if c != "gfx"]
            why = hello.get("gfx_error")
            if isinstance(why, str) and why:
                self.hello["gfx_error"] = "".join(ch for ch in why if ch.isprintable())[:100]
        else:
            self.hello["gfx"] = {k: self.gfx[k] for k in ("w", "h", "bpp", "fmt")}
            self.hello["gfx"]["tc"] = len(self.gfx["enc"]) > 1
            self.hello["gfx"]["layer"] = bool(self.gfx.get("layer"))
            if self.gfx.get("rotate"):
                self.hello["gfx"]["rotate"] = self.gfx["rotate"]
        pixel_savers: frozenset[str] = frozenset()
        offered = hello.get("savers")
        if self.gfx is not None and "saver" in self.caps and isinstance(offered, list):  # #793
            pixel_savers = frozenset(n for n in offered[:32] if isinstance(n, str) and n in PIXEL_SAVERS)
        if self.caps:
            self.hello["caps"] = list(self.caps)
        ctx = self.ctx
        self.send_control({"name": self.row.name})
        font = self.hello.get("font", "")
        want = self._wanted_font()
        requested = ""
        if want and want != font and "font" in self.caps and want in self.fonts:
            # 17.4: the display's configured font differs from the one it runs: change it BEFORE the first paint
            # and lay out for the new size (up to 2 s; a client that does not answer keeps its old size)
            self.send_control({"font": {"file": want}})
            requested = want
            got = await self._wait_font(want)
            if got is not None:
                cols, rows = got.get("cols", cols), got.get("rows", rows)
                font = got.get("font", font) or font
                self.hello.update(cols=cols, rows=rows, font=font)
        v = Viewer(display_id=self.row.id, cols=cols, rows=rows, profile=profile_for_term(term if isinstance(term, str) else "",
                                                                         hello.get("glyphs") if isinstance(hello.get("glyphs"), str) else None,
                                                                         hello.get("borders")),
                   page="", send=self.send_data, send_control=self.send_control, connected_since=time.time(),
                   framed=True, close=self._replaced, font=font, fonts=self.fonts, caps=tuple(self.caps),
                   font_requested=requested, gfx=self.gfx, gfx_start=self.start_graphics,
                   gfx_stop=self.stop_graphics, label=self.row.name, web_url=self.web_url,
                   client=str(self.hello.get("client", ""))[:40], client_hello=dict(self.hello),
                   pixel_savers=pixel_savers)
        if not ctx.registry.add(v):
            log.warning("display %s: refused, too many viewers", self.row.id)
            self.close(CLOSE_OVERLOAD, "too many viewers")
            return None
        self.viewer = v
        ctx.hub.sessions[self.row.id] = self
        if ctx.hub.announced_pin:
            self.send_pin(ctx.hub.announced_pin)  # a certificate change is planned (3.7)
        ctx.displays.record_seen(self.row.id, self.address, hello=self.hello)
        return hello

    def _wanted_font(self) -> str:
        try:
            d = self.ctx.config_getter().displays.get(self.row.id)
        except Exception:  # noqa: BLE001
            return ""
        return (d.font or "") if d else ""

    async def _wait_font(self, want: str, timeout: float = FONT_WAIT) -> dict | None:
        """Read frames until the client reports the font change (an ``S`` frame with the new font, or a
        ``font_error``); returns that status, or None on timeout. Other frames are ignored."""
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                msg = await asyncio.wait_for(self.ws.receive(), left)
            except asyncio.TimeoutError:
                return None
            if msg.type != WSMsgType.BINARY:
                return None
            try:
                ftype, payload = wire.split_frame(msg.data)
                if ftype == b"S":
                    st = _clean_status(wire.parse_json(payload))
                    if st.get("font") == want or st.get("font_error"):
                        for k in ("cols", "rows"):
                            if not (isinstance(st.get(k), int) and 1 <= st[k] <= MAX_DIM):
                                st.pop(k, None)
                        return st
            except wire.WireError:
                return None

    async def _protocol_error(self, why: str) -> None:
        log.warning("display %s: protocol error: %s", self.row.id, why)
        self.close_code = CLOSE_PROTOCOL
        self.dead = True
        try:
            await self.ws.close(code=CLOSE_PROTOCOL, message=why[:100].encode())
        except Exception:  # noqa: BLE001
            pass

    async def _ticker(self) -> None:
        ctx = self.ctx
        while not self.dead:
            self._enqueue(wire.encode_json("H", {"t": time.time()}))
            try:
                reason = ctx.displays.key_valid(self.row.id, self.key_hash)
            except Exception:  # noqa: BLE001
                reason = None
            if reason == "revoked":
                self.close(CLOSE_REVOKED, "key revoked")
            elif reason == "disabled":
                self.close(CLOSE_DISABLED, "display disabled")
            try:
                await asyncio.wait_for(ctx.closing.wait(), TICK)
                self.close(CLOSE_SHUTDOWN, "server shutting down")
                return
            except asyncio.TimeoutError:
                pass

    async def _receive_loop(self) -> None:
        reg = self.ctx.registry
        while True:
            msg = await self.ws.receive()
            if msg.type != WSMsgType.BINARY:
                if msg.type == WSMsgType.TEXT:
                    await self._protocol_error("text message")
                return
            try:
                ftype, payload = wire.split_frame(msg.data)
                v = self.viewer
                if ftype == b"J":
                    h = wire.parse_json(payload)
                    cols, rows = h.get("cols"), h.get("rows")
                    if v is not None and isinstance(cols, int) and isinstance(rows, int) \
                            and 1 <= cols <= MAX_DIM and 1 <= rows <= MAX_DIM:
                        reg.resize(v, cols, rows)
                elif v is None:
                    return  # replaced while we were reading
                elif ftype == b"S":
                    self._status(v, wire.parse_json(payload))
                elif ftype == b"R":
                    reg.request_repaint(v)
                    if self.gfx_pump is not None:
                        self.gfx_pump.request_key()
                elif ftype == b"A":
                    from ttywall.transport.gfxpump import parse_ack

                    seq, ms = parse_ack(payload)
                    if self.gfx_pump is not None:
                        self.gfx_pump.ack(seq, ms)
                elif ftype == b"K":
                    reg.keyboard.on_key(v, wire.parse_key(payload))
                # D, H, C from the client are ignored
            except wire.WireError as e:
                await self._protocol_error(str(e))
                return

    def _clock_filter(self, offset: float, rtt: float) -> float:
        """The offset of the recent sample with the shortest round trip (NTP's clock filter, #391): a frame that
        waited in a queue has a long round trip and an asymmetric delay, so its offset is the least trustworthy."""
        mono = time.monotonic()
        keep = [s for s in self._clock_samples if mono - s[0] <= CLOCK_SAMPLE_AGE][-(CLOCK_SAMPLES - 1):]
        keep.append((mono, offset, rtt))
        self._clock_samples = keep
        return min(keep, key=lambda s: s[2])[1]

    def _status(self, v: Viewer, st: dict[str, Any]) -> None:
        reg, ctx = self.ctx.registry, self.ctx
        st = _clean_status(st)
        # #279: the client's report of an update; a report about an older attempt does not replace a fresh request
        upd, note = st.get("update"), v.update_note
        if upd is not None and note is not None and upd.get("sha256") == note.get("sha256"):
            v.update_note = note = None
        if note is not None:
            st["update"] = note
        changed = st.get("update") != v.status.get("update") or st.get("update") != self._recorded_update
        t = st.pop("time", None)  # the device's clock (#278): kept as its difference to ours at receipt
        hb = st.pop("hb", None)
        if t is not None:
            now = time.time()
            rtt = _round_trip(hb, now)
            if rtt is None:  # an older client: the difference at receipt, as before
                st["clock_skew"] = round(t - now, 1)
            else:  # the status frame travelled half the round trip: take that off (#391)
                st["rtt_ms"] = round(rtt * 1000)
                st["clock_skew"] = round(self._clock_filter(t - (now - rtt / 2), rtt), 1)
        reg.set_status(v, st)
        if "pins" in st:
            ctx.hub.pins_seen[self.row.id] = set(st["pins"])
        if v.gfx is not None and v.gfx.get("layer"):    # the cell size changes with the console font (#149)
            cell = _clean_cell(st.get("cell"))
            if cell is not None:
                v.gfx["cell"] = cell
            else:
                v.gfx.pop("cell", None)               # the client says the layer is not possible now
        cols, rows = st.get("cols"), st.get("rows")
        if (isinstance(cols, int) and isinstance(rows, int) and 1 <= cols <= MAX_DIM and 1 <= rows <= MAX_DIM
                and (cols, rows) != (v.cols, v.rows)):
            reg.resize(v, cols, rows)
        kid = st.get("key_id")
        if isinstance(kid, str):
            ctx.displays.confirm_rotation(self.row.id, kid)
            if self.pending_key is not None and kid == self.pending_key[0]:
                self.key_hash, self.pending_key = self.pending_key[1], None
        now = time.monotonic()
        if now - self._last_record >= RECORD_EVERY or (changed and "update" in st):
            self._last_record = now
            self._recorded_update = st.get("update")
            safe = {k: st[k] for k in ("screen", "cols", "rows", "uptime", "link", "temp_c", "throttled", "font",
                                       "font_error", "key_id", "blank_method", "glyphs", "gfx", "vt_lock", "vt_lock_local", "net", "clock_skew", "rtt_ms", "health", "update", *HEALTH_KEYS) if k in st}
            ctx.displays.record_seen(self.row.id, self.address, status=safe)


PIN_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
GFX_FORMATS = re.compile(r"^(rgb565|xrgb8888|(16|24|32):\d{1,2}/[1-8],\d{1,2}/[1-8],\d{1,2}/[1-8])$")
MAX_GFX_DIM = 8192


def _clean_gfx(g: Any) -> dict[str, Any] | None:
    """The ``gfx`` object of a hello, or None when it is not usable (then the display is text-only; never an error:
    a client with a framebuffer we cannot drive just stays in text)."""
    if not isinstance(g, dict):
        return None
    w, h, bpp, fmt = g.get("w"), g.get("h"), g.get("bpp"), g.get("fmt")
    ints = all(isinstance(x, int) and not isinstance(x, bool) for x in (w, h, bpp))
    if not (ints and 16 <= w <= MAX_GFX_DIM and 16 <= h <= MAX_GFX_DIM and bpp in (16, 24, 32)
            and isinstance(fmt, str) and GFX_FORMATS.match(fmt)):
        return None
    enc = g.get("enc")
    if not (isinstance(enc, list) and "idx8z" in enc):
        return None
    scale = g.get("scale", [1])
    scales = sorted({x for x in scale if x in (1, 2)}) if isinstance(scale, list) else [1]
    fps = g.get("fps", 20)
    fps = float(fps) if isinstance(fps, (int, float)) and not isinstance(fps, bool) and 1 <= fps <= 60 else 20.0
    try:
        from ttywall.render.gfx.palette import PixelFormat

        PixelFormat.parse(fmt)
    except ValueError:
        return None
    from ttywall.render.gfx.palette import TRUECOLOUR_NAMES

    names = [e for e in enc if isinstance(e, str) and TRUECOLOUR_NAMES.get(e) == fmt]   # true colour: only the client's own pixel format counts
    out = {"w": w, "h": h, "bpp": bpp, "fmt": fmt, "scale": scales or [1], "fps": fps, "enc": ["idx8z", *names]}
    rot = g.get("rotate", 0)     # fbcon rotation of the console (#147): the picture is rotated on the server
    rot = rot if isinstance(rot, int) and not isinstance(rot, bool) and rot in (1, 2, 3) else 0
    if rot:
        out["rotate"] = rot
    cell = _clean_cell(g.get("cell"))
    if names and cell is not None and g.get("layer") is not None and bool(g.get("layer")):   # pixel boxes (#149)
        out["layer"], out["cell"] = True, cell
    return out


def _clean_cell(c: Any) -> list[int] | None:
    """``[cw, ch]`` (pixels per character cell) when both are plausible, else None."""
    if isinstance(c, list) and len(c) == 2 and all(isinstance(x, int) and not isinstance(x, bool) and 4 <= x <= 64
                                                   for x in c):
        return [c[0], c[1]]
    return None


# health fields of an S frame: key -> (upper bound, integer?). Anything else (wrong type, NaN, out of range) is dropped.
HEALTH_LIMITS: dict[str, tuple[float, bool]] = {"cpu_pct": (100.0, False), "mem_pct": (100.0, False),
                                                 "disk_pct": (100.0, False), "load1": (100000.0, False),
                                                 "host_uptime": (10.0 ** 10, True), "cores": (4096.0, True)}
HEALTH_KEYS = tuple(HEALTH_LIMITS)


def _clean_health(st: dict[str, Any]) -> None:
    for k, (hi, integer) in HEALTH_LIMITS.items():
        if k not in st:
            continue
        v = st[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not 0 <= v <= hi:
            del st[k]
        else:
            st[k] = int(v) if integer else round(float(v), 2)
    if "temp_c" in st:
        t = st["temp_c"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t != t or not -50 <= t <= 200:
            del st["temp_c"]
    if "throttled" in st:
        t = st["throttled"]
        if isinstance(t, bool) or not isinstance(t, int) or not 0 <= t < 2 ** 32:
            del st["throttled"]


# the ``health`` object of an S frame (#16): fixed number fields with their upper bounds (lower bound 0 unless listed),
# and fixed text fields with their length. Anything else is dropped.
HEALTH_EXTRA_NUMBERS: dict[str, tuple[float, float]] = {
    "load5": (0, 100000.0), "load15": (0, 100000.0), "mem_used_mb": (0, 1e9), "mem_total_mb": (0, 1e9),
    "swap_used_mb": (0, 1e9), "swap_total_mb": (0, 1e9), "disk_used_mb": (0, 1e10), "disk_total_mb": (0, 1e10),
    "state_disk_pct": (0, 100.0), "wifi_dbm": (-130, 0), "arm_mhz": (0, 20000)}
HEALTH_EXTRA_TEXT: dict[str, int] = {"iface": 16, "ip": 45, "os": 60, "kernel": 60, "model": 60, "version": 24}


def _clean_health_extra(h: Any) -> dict[str, Any] | None:
    if not isinstance(h, dict):
        return None
    out: dict[str, Any] = {}
    for k, (lo, hi) in HEALTH_EXTRA_NUMBERS.items():
        v = h.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and lo <= v <= hi:
            out[k] = round(float(v), 2) if isinstance(v, float) else int(v)
    for k, n in HEALTH_EXTRA_TEXT.items():
        v = h.get(k)
        if isinstance(v, str):
            v = "".join(ch for ch in v if ch.isprintable())[:n].strip()
            if v:
                out[k] = v
    if isinstance(h.get("under_voltage_seen"), bool):
        out["under_voltage_seen"] = h["under_voltage_seen"]
    return out or None


def _round_trip(hb: Any, now: float) -> float | None:
    """Seconds from our heartbeat to the status frame that echoes it, less the time the client held it; None when
    there is no echo (an older client) or it is not credible (older than a minute, or from the future)."""
    if not isinstance(hb, dict) or hb["held"] < 0:
        return None
    rtt = now - hb["t"] - hb["held"]
    return rtt if 0 <= rtt <= 60 else None


def _clean_net(n: Any) -> dict[str, Any] | None:
    """The ``net`` object of a status frame (#310): ``clock``/``gateway``/``dns`` booleans and a printable ``link``
    text up to 80 characters; anything else is dropped. None when nothing usable is left."""
    if not isinstance(n, dict):
        return None
    out: dict[str, Any] = {k: n[k] for k in ("clock", "gateway", "dns") if isinstance(n.get(k), bool)}
    src = n.get("clock_source")
    if isinstance(src, str):
        src = "".join(ch for ch in src if ch.isprintable())[:40].strip()
        if src:
            out["clock_source"] = src
    ago = n.get("clock_synced_ago")
    if isinstance(ago, (int, float)) and not isinstance(ago, bool) and 0 <= ago <= 1e9:
        out["clock_synced_ago"] = int(ago)
    off = n.get("clock_offset_ms")  # the time service's own estimate, positive: the display is behind (#543)
    if isinstance(off, (int, float)) and not isinstance(off, bool) and -1e9 <= off <= 1e9:
        out["clock_offset_ms"] = round(float(off), 3)
    link = n.get("link")
    if isinstance(link, str):
        link = "".join(ch for ch in link if ch.isprintable())[:80].strip()
        if link:
            out["link"] = link
    return out or None


def _clean_status(st: dict[str, Any]) -> dict[str, Any]:
    """The fields of a status frame that are shown or stored, in a known shape: a font name that is not a font
    name is dropped, an error text is cut short and printable (it comes from the device)."""
    st = dict(st)
    _clean_health(st)
    if "health" in st:
        extra = _clean_health_extra(st["health"])
        if extra is None:
            del st["health"]
        else:
            st["health"] = extra
    if "font" in st and not (isinstance(st["font"], str) and FONT_NAME.match(st["font"])):
        del st["font"]
    if "glyphs" in st and st["glyphs"] not in ("blocks", "basic"):
        del st["glyphs"]
    if "borders" in st:
        b = st["borders"]
        st["borders"] = [s for s in BORDER_STYLES if isinstance(b, list) and s in b]
    for k in ("gfx", "vt_lock", "vt_lock_local"):
        if k in st and not isinstance(st[k], bool):
            del st[k]
    if "pins" in st:  # the extra certificate pins the client stored (docs/wire.md 4)
        p = st["pins"]
        st["pins"] = [x for x in p[:4] if isinstance(x, str) and PIN_RE.match(x)] if isinstance(p, list) else []
    if "time" in st:  # seconds since the epoch; 1970 stays (a Pi without a real-time clock before NTP is the case to flag)
        t = st["time"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t != t or not 0 <= t <= 1e11:
            del st["time"]
        else:
            st["time"] = float(t)
    st.pop("clock_skew", None)  # only the server sets it
    st.pop("rtt_ms", None)
    hb = st.pop("hb", None)  # the echo of our heartbeat (#391): {"t": server time sent, "held": seconds kept by the client}
    if isinstance(hb, dict):
        t, held = hb.get("t"), hb.get("held")
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) and x == x for x in (t, held)):
            st["hb"] = {"t": float(t), "held": float(held)}
    if "net" in st:
        net = _clean_net(st["net"])
        if net is None:
            del st["net"]
        else:
            st["net"] = net
    if "update" in st:
        u = clientver.clean_update(st["update"])
        if u is None or u["state"] == "requested":
            del st["update"]
        else:
            st["update"] = u
    if "cell" in st and _clean_cell(st["cell"]) is None:
        del st["cell"]
    if "saver_error" in st:
        se = st["saver_error"]
        st["saver_error"] = "".join(ch for ch in se if ch.isprintable())[:100] if isinstance(se, str) else "error"
    if "font_error" in st:
        fe = st["font_error"]
        st["font_error"] = "".join(ch for ch in fe if ch.isprintable())[:100] if isinstance(fe, str) else "error"
    return st


def web_url(request: web.Request, ctx: Any) -> str:
    """Where the web interface is, as seen from the display (#560): the scheme, ``host[:port]`` and path prefix the display
    connected to. Both listeners (HTTP and the display TLS port) serve the web interface, and behind a reverse proxy or in
    the Home Assistant app (whose HTTP port is ingress only) this is the address that reaches it. "" if the Host header
    holds anything but a host name, an IP address and a port."""
    host = request.host or ""
    if not host or len(host) > 100 or not all(c.isalnum() or c in ".-_:[]" for c in host):
        return ""
    return f"{'https' if ctx.auth.is_https(request) else 'http'}://{host}{ctx.auth.prefix(request)}/"


async def display_ws(request: web.Request) -> web.StreamResponse:
    """The handler behind ``/api/v1/display/ws`` (registered ``@public`` in ``web/api_displays``)."""
    from ttywall.web.context import CTX

    ctx = request.app[CTX]
    if not (ctx.auth.is_https(request) or ctx.config_getter().allow_plaintext_displays):
        raise ApiError(403, "plaintext_refused", "displays must connect over TLS (https/wss)")
    if request.headers.get("X-Ttywall-Protocol", str(wire.PROTO)) != str(wire.PROTO):
        raise ApiError(426, "protocol_unsupported", "this server speaks display protocol 2")
    key = bearer(request)
    found = ctx.displays.authenticate(key) if key else None
    if found is None:
        ctx.auth.count_failure("display_key")
        raise ApiError(401, "key_unknown", "the API key is not accepted")
    row, used_previous = found
    if not row.enabled:
        raise ApiError(403, "display_disabled", "this display is disabled")
    if ctx.closing.is_set():
        raise ApiError(503, "shutting_down", "the server is shutting down")
    ws = web.WebSocketResponse(heartbeat=10.0, max_msg_size=wire.MAX_PAYLOAD + 1, compress=False)
    await ws.prepare(request)
    session = DisplaySession(ctx, ws, row, hashlib.sha256(key.encode()).hexdigest(), ctx.auth.client_ip(request),
                             used_previous, web_url(request, ctx))
    install_mask_guard(request, lambda: session.close(CLOSE_RFC_PROTOCOL, "unmasked frame"))  # no await before it
    await session.run()
    return ws
