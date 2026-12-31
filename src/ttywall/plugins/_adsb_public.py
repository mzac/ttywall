"""Public aircraft feeds for people without a receiver (``input: adsb_fi | adsb_lol``, never the default;
docs/plugins/adsb.md, "Public feeds").

Privacy: the query centre goes to a third party. It comes only from the write-only ``location`` secret, is rounded to
``public_centre_rounding`` degrees (at least 0.1) with the radius enlarged by a fixed margin (never by the distance the
centre moved: that would tell how far home is from the rounded point), and the URL is never logged, reported or put in
an error: errors name the provider and the HTTP status only. Redirects are not followed.

Limits in code: at least ``MIN_PERIOD`` between two requests to a provider whatever the instance says (also across
restarts of the source), ``LOL_KEYLESS_PERIOD`` for adsb.lol without a key (500 requests a day), and a back-off on
429 that honours ``Retry-After``.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from typing import Any

import aiohttp

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._common import read_capped

MIN_PERIOD = 10.0  # seconds; the floor for any public feed
DEFAULT_PERIOD = 30.0
LOL_KEYLESS_PERIOD = 180.0  # adsb.lol without a key: 500 requests per day = one per 172.8 s
MIN_ROUNDING = 0.1  # degrees
DEG_NM = 60.1  # nm per degree of latitude, rounded up
DEFAULT_RADIUS_NM = 50.0
MAX_RADIUS_NM = 250
REFUSED_WAIT = 900.0  # after 400/401/403/404 (adsb.fi counts them towards a temporary block)
BACKOFF_FIRST = 60.0  # after a 429 without Retry-After
BACKOFF_CAP = 3600.0
RETRY_CAP = 300.0  # after an outage (no answer, 5xx, an unreadable answer), like the scheduler's own back-off
RETRY_AFTER_CAP = 86400.0  # adsb.lol's daily window can ask for hours
MAX_BODY = 2 * 1024 * 1024


@dataclass(frozen=True)
class Provider:
    name: str  # as shown to people (attribution)
    via: str  # the attribution line of the widgets
    base: str
    path: str
    licence: str = ""  # of the data, as the provider states it


PUBLIC = {
    "adsb_fi": Provider("adsb.fi", "via adsb.fi", "https://opendata.adsb.fi", "/api/v3/lat/{lat}/lon/{lon}/dist/{nm}"),
    "adsb_lol": Provider("adsb.lol", "via adsb.lol (ODbL)", "https://api.adsb.lol", "/v2/point/{lat}/{lon}/{nm}",
                        "ODbL 1.0"),
}

_mono = time.monotonic
_last: dict[str, float] = {}  # input -> monotonic time of the last request (memory only, shared by all instances)
_blocked: dict[str, float] = {}  # input -> monotonic time until which the provider asked us to stay away


class Limited(ConnectionError):
    """The provider refused: wait ``after`` seconds (``None``: the caller's own back-off)."""

    def __init__(self, msg: str, after: float | None) -> None:
        super().__init__(msg)
        self.after = after


def period(key: str, configured: float | None, has_token: bool) -> float:
    """Seconds between two requests of one instance: the instance's ``interval`` (else 30 s), never below the floor."""
    p = max(DEFAULT_PERIOD if configured is None else float(configured), MIN_PERIOD)
    if key == "adsb_lol" and not has_token:
        p = max(p, LOL_KEYLESS_PERIOD)
    return p


def gate_wait(key: str, spacing: float | None = None) -> float:
    """Seconds until the next request to this provider may go out."""
    now = _mono()
    spacing = MIN_PERIOD if spacing is None else spacing
    return max(0.0, _blocked.get(key, -1e18) - now, _last.get(key, -1e18) + spacing - now)


def block(key: str, seconds: float) -> None:
    _blocked[key] = max(_blocked.get(key, -1e18), _mono() + seconds)


def blocked_for(key: str) -> float:
    return max(0.0, _blocked.get(key, -1e18) - _mono())


def rounded_query(home: tuple[float, float], radius_nm: float, rounding: float) -> tuple[str, str, int]:
    """(latitude, longitude, radius in nm) as sent: the centre on a grid of ``rounding`` degrees, the radius enlarged
    by half the grid's diagonal, so that everything within ``radius_nm`` of home is still asked for. The margin
    depends on the grid point only: every home that rounds to it sends the same request."""
    step = max(float(rounding), MIN_ROUNDING)
    lat = max(-90.0, min(90.0, math.floor(home[0] / step + 0.5) * step))
    lon = max(-180.0, min(180.0, math.floor(home[1] / step + 0.5) * step))
    half = step / 2
    widest = math.cos(math.radians(max(0.0, abs(lat) - half)))  # a degree of longitude is longest nearest the equator
    margin = DEG_NM * half * math.hypot(1.0, widest)
    nm = min(MAX_RADIUS_NM, max(1, math.ceil(radius_nm + margin)))
    return f"{lat:.4f}", f"{lon:.4f}", nm


def _retry_after(value: str | None) -> float | None:
    try:
        v = float(value or "")
    except ValueError:
        return None
    return min(v, RETRY_AFTER_CAP) if math.isfinite(v) and v >= 0 else None


async def fetch(ctx: Context, key: str, home: tuple[float, float], radius_nm: float) -> list[Any]:
    """One GET of the aircraft around the rounded centre. Raises ``Limited``, ``AuthError``, ``ConnectionError`` or
    ``ValueError``; no message ever holds the URL or anything from it."""
    prov = PUBLIC[key]
    lat, lon, nm = rounded_query(home, radius_nm, float(ctx.config.get("public_centre_rounding") or MIN_ROUNDING))
    headers = {"Accept": "application/json"}
    token = ctx.secret("token") if key == "adsb_lol" else None
    if token:
        headers["x-api-key"] = token
    url = prov.base + prov.path.format(lat=lat, lon=lon, nm=nm)
    _last[key] = _mono()
    try:
        async with ctx.http().get(url, headers=headers, allow_redirects=False) as r:
            status = r.status
            after = _retry_after(r.headers.get("Retry-After")) if status == 429 else None
            raw = await read_capped(r, MAX_BODY, f"the {prov.name} answer") if status == 200 else b""
    except TimeoutError:
        raise ConnectionError(f"{prov.name} did not answer in time") from None
    except (aiohttp.ClientError, OSError, ValueError):
        # these exceptions can quote the URL, and with it the position: never pass their text on
        raise ConnectionError(f"cannot read the aircraft from {prov.name}") from None
    if status == 429:
        if after is not None:
            block(key, after)
        raise Limited(f"{prov.name} rate limit (HTTP 429)", after)
    if status in (401, 403) and token:  # no block: the scheduler waits 15 min itself, and a corrected key works at once
        raise AuthError(f"{prov.name} rejected the API key (HTTP {status})")
    if status in (400, 401, 403, 404):
        block(key, REFUSED_WAIT)
        raise Limited(f"{prov.name} refused the request (HTTP {status})", REFUSED_WAIT)
    if status != 200:
        raise ConnectionError(f"{prov.name} answered HTTP {status}")
    try:
        doc = json.loads(raw, parse_constant=lambda c: None)
    except (ValueError, RecursionError):
        raise ValueError(f"the {prov.name} answer is not JSON") from None
    aircraft = None
    if isinstance(doc, dict):
        aircraft = doc.get("ac") if isinstance(doc.get("ac"), list) else doc.get("aircraft")
    if not isinstance(aircraft, list):
        raise ValueError(f"the {prov.name} answer has an unexpected layout")
    return aircraft
