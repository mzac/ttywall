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
