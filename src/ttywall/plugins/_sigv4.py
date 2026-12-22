"""AWS Signature Version 4 for a plugin, standard library only (no boto3; the image stays small).

``sign`` returns the headers to send with a request: it only computes a signature, it sends nothing. The secret key
is used for the HMAC and goes nowhere else. Internal to the built-ins (see ``_common``).
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Mapping
from urllib.parse import quote, urlsplit

from yarl import URL  # aiohttp's own URL type (a dependency of aiohttp, not a new one)

ALGORITHM = "AWS4-HMAC-SHA256"


def uri_encode(s: str, keep_slash: bool = False) -> str:
    return quote(s, safe="-_.~/" if keep_slash else "-_.~")


def canonical_query(params: Mapping[str, str]) -> str:
    """The query string as SigV4 wants it (and as it must be sent): sorted by name, RFC 3986 percent-encoding."""
    return "&".join(f"{uri_encode(k)}={uri_encode(str(v))}" for k, v in sorted(params.items()))


def signed_url(url: str, query: Mapping[str, str]) -> URL:
    """The URL to hand to aiohttp: ``url`` + the canonical query, marked as already encoded. A plain string would
    be re-quoted by yarl (``%2F``, ``%2A``, ``%27`` ... decoded) and no longer match the signature."""
    return URL(url + ("?" + canonical_query(query) if query else ""), encoded=True)


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def host_of(url: str) -> str:
    """The Host header value an HTTP client sends for ``url`` (the port only when it is not the scheme's default)."""
    u = urlsplit(url)
    host = u.hostname or ""
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    default = {"http": 80, "https": 443}.get(u.scheme)
    return f"{host}:{u.port}" if u.port and u.port != default else host


def sign(method: str, url: str, query: Mapping[str, str], body: bytes, *, region: str, service: str,
         access_key: str, secret_key: str, session_token: str | None = None,
         headers: Mapping[str, str] | None = None, when: datetime | None = None) -> dict[str, str]:
    """Headers (``Authorization``, ``X-Amz-Date``, ``X-Amz-Security-Token``, plus ``headers``) for the request.

    ``headers`` are extra headers that are signed too (content type, ``X-Amz-Target``). The caller sends
    exactly ``url`` + ``?`` + ``canonical_query(query)`` and ``body``."""
    now = (when or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    u = urlsplit(url)
    signed: dict[str, str] = {"host": host_of(url), "x-amz-date": amz_date}
    if session_token:
        signed["x-amz-security-token"] = session_token
    for k, v in (headers or {}).items():
        signed[k.lower()] = " ".join(str(v).split())
    names = sorted(signed)
    canonical = "\n".join([
        method.upper(), uri_encode(u.path or "/", keep_slash=True), canonical_query(query),
        "".join(f"{n}:{signed[n]}\n" for n in names), ";".join(names), hashlib.sha256(body).hexdigest()])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join([ALGORITHM, amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret_key).encode(), day), region), service), "aws4_request")
    sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    out = dict(headers or {})
    out["X-Amz-Date"] = amz_date
    if session_token:
        out["X-Amz-Security-Token"] = session_token
    out["Authorization"] = (f"{ALGORITHM} Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, "
                            f"Signature={sig}")
    return out
