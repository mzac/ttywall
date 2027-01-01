"""The ``picture`` source's careful fetch and its widgets (#815; docs/plugins/picture.md).

The fetch: GET (and HEAD) only, at most ``MAX_REDIRECTS`` redirects followed by hand, http and https only, a byte
limit while reading, and no address in a private range unless the configured address is itself plainly a local one
(a private IP address, ``localhost``, a ``.local``-like or single-label name). Headers from the secret never follow a
redirect to another host. No message holds a URL."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import aiohttp

from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._camera import CameraWidget, read_limited
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, C_YELLOW, PROJECT_USER_AGENT, notice, private_url)

MAX_REDIRECTS = 3
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain")


def is_local_name(host: str) -> bool:
    """Did the user plainly name a machine of their own network."""
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        h = host.lower().rstrip(".")
        return "." not in h or h.endswith(LOCAL_SUFFIXES)


def _public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_global


async def _check_host(host: str, local_ok: bool) -> None:
    if local_ok:
        return
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            found = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError:
            raise ConnectionError("the picture's host name cannot be resolved") from None
        addresses = [str(f[4][0]) for f in found]
    if not all(_public(a) for a in addresses):
        raise ConnectionError("the address is in a private network: name it by its IP address or a .lan or .local name")


async def fetch(session: Any, url: str, *, headers: Mapping[str, str], limit: int, method: str = "GET",
                what: str = "the picture", body: bool = True,
                timeout: float | None = None) -> tuple[bytes, Mapping[str, str]]:
    """``timeout``: seconds for one request, instead of the session's. ``(body, response headers)``; the body of a HEAD is empty, and with ``body`` False that of a GET is not read. Raises ``AuthError`` or ``ConnectionError``."""
    first = urlsplit(url)
    if first.scheme.lower() not in ("http", "https") or not first.hostname:
        raise ConnectionError(f"{what}: the address is not an http or https URL")
    if first.username or first.password:
        raise ConnectionError(f"{what}: no user name or password in the address (use the secret headers)")
    local_ok = is_local_name(first.hostname)
    origin = (first.scheme.lower(), first.netloc.lower())
    more = {} if timeout is None else {"timeout": aiohttp.ClientTimeout(total=timeout)}
    for _hop in range(MAX_REDIRECTS + 1):
        u = urlsplit(url)
        if u.scheme.lower() not in ("http", "https") or not u.hostname or u.username or u.password:
            raise ConnectionError(f"{what}: a redirect to an address that is not allowed")
        await _check_host(u.hostname, local_ok)
        send = {"User-Agent": PROJECT_USER_AGENT}
        if (u.scheme.lower(), u.netloc.lower()) == origin:
            send.update(headers)
        with private_url(what):
            try:
                async with session.request(method, url, headers=send, allow_redirects=False, **more) as r:
                    peer = r.connection.transport.get_extra_info("peername") if r.connection \
                        and r.connection.transport else None
                    if not local_ok and peer and not _public(str(peer[0])):
                        raise ConnectionError(f"{what}: the host answered from a private network")
                    if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                        url = urljoin(url, r.headers["Location"])
                        continue
                    if r.status in (401, 403):
                        raise AuthError(f"{what}: HTTP {r.status}, the request was not accepted")
                    if r.status != 200:
                        raise ConnectionError(f"{what}: HTTP {r.status}")
                    if method == "HEAD" or not body:
                        return b"", r.headers.copy()
                    try:
                        return await read_limited(r, limit), r.headers.copy()
                    except ValueError:
                        raise ConnectionError(f"{what} is larger than the limit (max_bytes)") from None
            except (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError) as e:
                raise ConnectionError(f"{what} request failed ({type(e).__name__})") from None
    raise ConnectionError(f"{what}: too many redirects")


def check_pixels(data: bytes, max_pixels: int) -> None:
    """Only JPEG and PNG, and not more than ``max_pixels``: from the header, nothing is decoded."""
    import io

    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data), formats=("JPEG", "PNG"))
        size = img.size
    except Exception:  # noqa: BLE001
        raise ConnectionError("the answer is not a JPEG or PNG picture") from None
    if size[0] * size[1] > max_pixels:
        raise ConnectionError("the picture has more pixels than the limit (max_pixels)")


# ---- widgets -----------------------------------------------------------------------------------------------------


def age_text(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{round(s / 60)} minutes ago"
    if s < 2 * 86400:
        return f"{round(s / 3600)} hours ago"
    return f"{round(s / 86400)} days ago"


def taken_of(facts: Mapping[str, Any]) -> float | None:
    v = facts.get("taken")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 4e9 else None


def stamp_word(facts: Mapping[str, Any]) -> str:
    """What the time of the picture is: a file's ``Last-Modified`` is when it was published, not when it was taken."""
    return "published" if facts.get("stamp") == "published" else "taken"


def is_old(facts: Mapping[str, Any], now: float) -> bool:
    taken, limit = taken_of(facts), facts.get("old_after")
    return bool(taken and isinstance(limit, (int, float)) and limit > 0 and now - taken > limit)


def taken_text(taken: float, tz: str = "UTC") -> str:
    try:
        d = datetime.fromtimestamp(taken, ZoneInfo(tz))
    except (KeyError, ValueError, OverflowError, OSError):
        d = datetime.fromtimestamp(taken, timezone.utc)
    return f"{d.day} {d:%b %Y %H:%M} {d.tzname() or ''}".strip()


class InfoWidget:
    """``<source>.info``: what the picture is, when it was taken, how old it is and who to credit. The text version of
    the picture page: text cannot show the picture."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (60, 8))
    shows_credit = True

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        caption = str(f.get("caption") or "")
        if not caption:
            notice(canvas, view, "no picture yet")
            return
        taken = taken_of(f)
        lines: list[tuple[str, int, bool]] = [(caption, C_WHITE, True)]
        if taken is None:
            lines.append(("the server does not say how old it is", C_GREY, False))
        else:
            lines.append((f"{stamp_word(f)} {taken_text(taken)}", C_GREY, False))
            old = is_old(f, view.now)
            lines.append((age_text(view.now - taken) + ("  OLD" if old else ""), C_YELLOW if old else C_WHITE, old))
        if view.status.state is not SourceState.FRESH:
            lines.append(("not updated: the picture cannot be read", C_YELLOW, False))
        if f.get("credit"):
            lines.append((str(f["credit"]), C_DIM, False))
        for y, (text, colour, bold) in enumerate(lines[:max(0, canvas.h)]):
            canvas.text_ellipsis(0, y, text, canvas.w, colour, bold=bold)


class PictureWidget(CameraWidget):
    """``<source>.picture``: the picture as a box of a page (a pixel box, as a camera box); a line of text on text
    displays."""

    pixel_noise = False
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "fit": {"enum": ["fit", "fill"], "default": "fit", "title": "Fit",
                "description": "fit = the whole picture on black bars, fill = crop to the box"}}}
    size_hints = SizeHints((24, 6), (60, 20))

    def __init__(self, options: Any = None) -> None:
        super().__init__({**(options or {}), "camera": "picture", "interval": 60, "caption": False})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        taken = taken_of(f)
        text = str(f.get("caption") or "no picture yet")
        if taken is not None:
            text = f"[picture] {text}, {age_text(view.now - taken)}"
        canvas.text_ellipsis(max(0, (canvas.w - len(text)) // 2), canvas.h // 2, text, canvas.w, C_GREY)
