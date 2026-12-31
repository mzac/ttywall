"""The read API of a local AIS-catcher (``/api/v1``, v0.71 and later) for the ``ais`` plugin.

Read-only: ``GET`` only, to a closed list of paths (``PATHS``). Redirects are not followed. A cursor the server gives
(``meta.next``, ``meta.poll``) is never used as a URL: it must point at the same host and at the same list, and only
the cursor itself is taken from it and put on the configured address. Error texts name no URL.
"""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._common import private_url, read_capped

PATHS = {"index": "/api/v1", "vessels": "/api/v1/vessels", "events": "/api/v1/events",
         "statistics": "/api/v1/statistics", "health": "/api/v1/health"}
PARAMS = ("cursor", "limit", "view")
MAX_BODY = 4 * 1024 * 1024
PAGE_LIMIT = 500
MAX_PAGES = 20
_CURSOR = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_LOCAL_SUFFIXES = (".local", ".lan", ".home.arpa", ".internal", ".localhost")
NOT_ON = ("switch the API on in AIS-catcher (-N 8100 api on, or a \"services\" entry with \"api\": true) and give it "
          "a key or bind it to the network")


class Limited(ConnectionError):
    """429: ``after`` seconds, as the server asked."""

    def __init__(self, after: float) -> None:
        super().__init__(f"AIS-catcher asked to wait; next request in {int(after)} s")
        self.after = after


class Gone(ConnectionError):
    """410: the cursor points at what is no longer kept."""


class NotOffered(ConnectionError):
    """403 or 404: this server does not offer the path."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def base_url(url: str) -> str:
    base = str(url or "").strip().rstrip("/")
    for tail in ("/api/v1", "/api"):
        if base.endswith(tail):
            base = base[: -len(tail)]
    sp = urlsplit(base)
    if sp.scheme not in ("http", "https") or not sp.hostname or sp.query or sp.fragment or sp.username or sp.password:
        raise ValueError("the 'url' option must be the station's address, e.g. http://192.0.2.10:8100")
    return base


def key_may_go(base: str) -> bool:
    """A bearer key goes over https, or over plain http only to an address that stays on the local network."""
    sp = urlsplit(base)
    if sp.scheme == "https":
        return True
    host = (sp.hostname or "").lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host or host.endswith(_LOCAL_SUFFIXES)
    return ip.is_private or ip.is_loopback or ip.is_link_local


def cursor_of(base: str, href: Any, what: str) -> str | None:
    """The cursor in ``meta.next`` / ``meta.poll`` (None when there is no link). A link to another host or to any
    other path is refused (``ValueError``)."""
    if href is None or href == "":
        return None
    bad = ValueError("AIS-catcher gave a page link that does not point at the same list (check its public_url)")
    if not isinstance(href, str) or len(href) > 2000:
        raise bad
    sp, b = urlsplit(href), urlsplit(base)
    if sp.scheme or sp.netloc:
        ports = {"http": 80, "https": 443}
        if sp.scheme not in ports or (sp.hostname, sp.port or ports[sp.scheme]) != (b.hostname, b.port or ports[b.scheme]):
            raise bad
    if not sp.path.startswith("/") or not sp.path.endswith(PATHS[what]) or ".." in sp.path:
        raise bad
    values = parse_qs(sp.query).get("cursor") or []
    if len(values) != 1 or not _CURSOR.match(values[0]):
        raise bad
    return values[0]


async def get(ctx: Context, what: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    """One ``GET`` of an allowed path, as a JSON object. ``what`` is a key of ``PATHS``; anything else raises."""
    path = PATHS[what]
    params = dict(params or {})
    if set(params) - set(PARAMS):
        raise ValueError("parameter not allowed")
    base = base_url(str(ctx.config.get("url") or ""))
    headers = {"Accept": "application/json"}
    key = ctx.secret("api_key")
    held = bool(key) and not key_may_go(base)
    if key and not held:
        headers["Authorization"] = f"Bearer {key}"
    with private_url("AIS-catcher"):
        async with ctx.http().get(base + path, params=params, headers=headers, allow_redirects=False) as r:
            if r.status == 401:
                if held:
                    raise AuthError("AIS-catcher wants a key, and ttywall does not send one over plain http to an "
                                    "address outside the local network: use https")
                raise AuthError("AIS-catcher rejected the key (HTTP 401)" if key else
                                "AIS-catcher asks for a key (HTTP 401): set the api_key secret")
            if r.status == 403:
                if what in ("vessels", "index"):
                    raise AuthError("the AIS-catcher key may not read data (HTTP 403)")
                raise NotOffered(f"{what} is not allowed (HTTP 403)", 403)
            if r.status == 404:
                raise NotOffered(f"no {what} at this address (HTTP 404): {NOT_ON}", 404)
            if r.status == 410:
                raise Gone(f"{what}: the cursor is no longer valid (HTTP 410)")
            if r.status == 429:
                try:
                    after = float(r.headers.get("Retry-After", ""))
                except ValueError:
                    after = 60.0
                raise Limited(min(3600.0, max(1.0, after)) if after == after else 60.0)
            if r.status != 200 and not (what == "health" and r.status == 503):  # 503: nothing receives, same body
                raise ConnectionError(f"AIS-catcher answered HTTP {r.status} for {what}")
            raw = await read_capped(r, MAX_BODY, what)
    try:
        doc = json.loads(raw, parse_constant=lambda c: None)
    except (ValueError, RecursionError):
        raise ValueError(f"{what} from AIS-catcher is not JSON") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{what} from AIS-catcher has an unexpected layout")
    return doc


def listing(doc: dict[str, Any], what: str) -> tuple[list[Any], dict[str, Any]]:
    data, meta = doc.get("data"), doc.get("meta")
    if not isinstance(data, list) or not isinstance(meta, dict):
        raise ValueError(f"{what} from AIS-catcher has an unexpected layout")
    return data, meta
