"""What the camera inputs share (``homeassistant``, ``camera``, ``protect``): snapshot polling, size-limited reads,
URL checks. Built-in plugins only (docs/design/cameras.md). Read-only: GET requests only."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import urlsplit

MAX_PICTURE = 16 * 1024 * 1024
MIN_SNAPSHOT_INTERVAL = 1.0
_CRED_PARAMS = {"password", "passwd", "pwd", "token", "key", "apikey", "api_key", "secret", "access_token", "auth"}
PLACEHOLDER = re.compile(r"\{(username|password|token)\}")

_gate: asyncio.Semaphore | None = None
_gate_loop: asyncio.AbstractEventLoop | None = None
_gate_size = 4


def configure_gate(n: int) -> None:
    """Snapshots in flight in total, over all sources (default 4)."""
    global _gate_size, _gate
    _gate_size, _gate = max(1, int(n)), None


def fetch_gate() -> asyncio.Semaphore:
    global _gate, _gate_loop
    loop = asyncio.get_running_loop()
    if _gate is None or _gate_loop is not loop:
        _gate, _gate_loop = asyncio.Semaphore(_gate_size), loop
    return _gate


async def snapshot_loop(fetch: Callable[[], Awaitable[bytes]], interval: float,
                        clock: Callable[[], float] = time.monotonic) -> AsyncIterator[bytes]:
    """One picture about every ``interval`` seconds (at least 1 s) from ``fetch``; the wait counts from the start of
    the request, so a slow camera is asked back to back rather than slower still."""
    interval = max(MIN_SNAPSHOT_INTERVAL, float(interval))
    while True:
        t0 = clock()
        async with fetch_gate():
            data = await fetch()
        yield data
        await asyncio.sleep(max(0.0, interval - (clock() - t0)))


async def read_limited(resp: Any, limit: int = MAX_PICTURE) -> bytes:
    """The body of an aiohttp response, refused above ``limit`` bytes (checked on the way, not after)."""
    n = resp.content_length
    if n is not None and n > limit:
        raise ValueError("picture too large")
    out = bytearray()
    async for chunk in resp.content.iter_chunked(65536):
        out += chunk
        if len(out) > limit:
            raise ValueError("picture too large")
    return bytes(out)


def check_url(url: str, schemes: tuple[str, ...] = ("http", "https", "rtsp", "rtsps")) -> str | None:
    """None when ``url`` is acceptable as a stored camera URL, else a short rule name (never the value): the scheme is
    one of ``schemes``, there is a host, no ``user:password@`` and no credential in the query. Credentials go in the
    secrets and are written as ``{username}``, ``{password}`` or ``{token}`` placeholders."""
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return "bad-url"
    del port
    if u.scheme.lower() not in schemes or not u.hostname:
        return "bad-url"
    if u.username is not None or u.password is not None or "@" in (u.netloc or ""):
        return "credentials-in-url"
    from urllib.parse import parse_qsl

    for k, _v in parse_qsl(u.query, keep_blank_values=True):
        if k.lower() in _CRED_PARAMS and not PLACEHOLDER.fullmatch(_v):
            return "credentials-in-url"
    return None


def fill(url: str, values: dict[str, str]) -> str:
    """``{username}``/``{password}``/``{token}`` in a URL replaced by the percent-encoded values (at fetch time only)."""
    from urllib.parse import quote

    def sub(m: re.Match[str]) -> str:
        v = values.get(m.group(1))
        if v is None:
            raise ValueError(f"the URL uses {{{m.group(1)}}} but there is no such secret/option")
        return quote(v, safe="")

    return PLACEHOLDER.sub(sub, url)


def camera_label(names: dict[str, str], cid: str) -> str:
    return names.get(cid) or cid


def describe(data: bytes) -> str:
    """``1920x1080 JPEG 412 kB`` for a picture's bytes (header only; no pixel data is shown or kept)."""
    from PIL import Image
    import io

    try:
        img = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "PPM"))
        return f"{img.size[0]}x{img.size[1]} {img.format} {max(1, len(data) // 1000)} kB"
    except Exception:  # noqa: BLE001
        raise ValueError("the answer is not a JPEG, PNG or PPM picture") from None


class CameraWidget:
    """``<source>.camera``: one camera as a box of a page (a pixel box, #149; ``PixelBox``). On a graphics display it
    is the camera picture; on a text display, in the text mirror and in ``/view`` it is one centred line
    (``[camera Driveway] 12:03:04 640x360``), never an error. A text display never causes a fetch.

    Options: ``camera`` (id), ``fit`` (``fit`` letterbox | ``fill`` crop), ``interval`` (seconds between pictures,
    default 5), ``caption`` (name and time on the picture), ``sharpen``."""

    pixel_noise = True          # a camera picture: small changes are sensor noise, not worth sending (LayerScene.exact)

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "camera": {"type": "string", "title": "Camera", "minLength": 1, "maxLength": 80,
                   "description": "The camera's id: its name (camera source), a camera.* entity (Home Assistant) or the "
                                  "camera name or id (UniFi Protect)"},
        "fit": {"enum": ["fit", "fill"], "default": "fit", "title": "Fit",
                "description": "fit = the whole picture on black bars, fill = crop to the box"},
        "interval": {"type": "number", "minimum": 0.5, "maximum": 3600, "default": 5, "title": "Seconds between pictures"},
        "caption": {"type": "boolean", "default": True, "title": "Name and time on the picture"},
        "sharpen": {"type": "boolean", "default": False, "title": "Sharpen"}},
        "required": ["camera"]}

    def __init__(self, options: Any = None) -> None:
        self.o = dict(options or {})
        self.env: Any = None

    # -- what the box shows
    @property
    def camera(self) -> str:
        return str(self.o.get("camera") or "")

    @property
    def interval(self) -> float:
        try:
            return max(0.5, min(3600.0, float(self.o.get("interval", 5.0))))
        except (TypeError, ValueError):
            return 5.0

    def bind(self, env: Any) -> None:
        self.env = env

    def _label(self, view: Any) -> str:
        facts = getattr(view, "facts", None) or {}
        cid = self.camera
        return str(facts.get(f"camera/{cid}/name") or facts.get(f"entity/{cid}/name") or cid.split(".", 1)[-1] or "?")

    def _hub(self) -> Any:
        return getattr(self.env, "cameras", None)

    # -- text (always works)
    def render(self, view: Any, canvas: Any, caps: Any) -> None:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from ttywall.render.widgets import C_GREY

        name = self._label(view)
        hub, st = self._hub(), None
        if hub is not None and self.camera:
            st = hub.peek(getattr(self.env, "source", ""), self.camera)
        if not self.camera:
            text = "[camera] no camera chosen"
        elif st is not None and st.frame is not None:
            try:
                when = datetime.fromtimestamp(st.frame.t, ZoneInfo(getattr(self.env, "timezone", "UTC"))).strftime("%H:%M:%S")
            except Exception:  # noqa: BLE001 an unknown zone name
                when = "--:--:--"
            text = f"[camera {name}] {when} {st.frame.size[0]}x{st.frame.size[1]}"
        elif st is not None:
            text = f"[camera {name}] " + ("no picture" if st.error else "no picture yet")
        else:
            text = f"[camera {name}] text display"
        canvas.text_ellipsis(max(0, (canvas.w - len(text)) // 2), canvas.h // 2, text, canvas.w, C_GREY)

    # -- pixels
    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        hub = getattr(env, "cameras", None)
        if hub is None or not self.camera:
            return None
        from ttywall.render.gfx import camview

        state = hub.want(env.source, self.camera, self.interval)
        return camview.tile_key(state, self._label(view), 0, 0, now=now, fit=self.o.get("fit", "fit"),
                                sharpen=bool(self.o.get("sharpen", False)), caption=bool(self.o.get("caption", True)),
                                tz=env.timezone)

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx import camview

        state = env.cameras.peek(env.source, self.camera)
        return camview.tile(state, self._label(view), w, h, now=now, fit=self.o.get("fit", "fit"),
                            sharpen=bool(self.o.get("sharpen", False)), caption=bool(self.o.get("caption", True)),
                            tz=env.timezone)


def _camera_size_hints() -> Any:
    from ttywall.plugins.base import SizeHints

    return SizeHints((24, 6), (60, 20))


CameraWidget.size_hints = _camera_size_hints()
