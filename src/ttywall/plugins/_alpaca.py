"""The read half of ASCOM Alpaca (docs/plugins/observatory.md), for the ``observatory`` plugin.

Read-only by construction: ``alpaca_request`` is the only function that talks HTTP, it refuses every method but
``GET`` before a socket is opened and calls ``session.get`` (never ``session.request``). In Alpaca every action and
every property set is a ``PUT``, so nothing can be commanded from here.

``MEMBERS`` is the closed list of what is read. The telescope's site members (latitude, longitude, elevation) and
its sidereal time are deliberately not in it: they give away where the observer is.
"""

from __future__ import annotations

import json
import math
import random
from typing import Any

import aiohttp

from ttywall.plugin_api import AuthError
from ttywall.plugins._common import read_capped

MAX_BODY = 1024 * 1024
MISSING = object()  # a member that cannot be read: not implemented, driver error, HTTP 400/500
NOT_CONNECTED = 0x407

# device type -> the members read on every poll (FAST) and every SLOW_S seconds (SLOW). ``switch`` is read per id.
FAST: dict[str, tuple[str, ...]] = {
    "telescope": ("atpark", "athome", "slewing", "tracking", "rightascension", "declination", "altitude", "azimuth",
                  "sideofpier", "trackingrate"),
}
SLOW: dict[str, tuple[str, ...]] = {
    "camera": ("camerastate", "ccdtemperature", "cooleron", "coolerpower", "setccdtemperature", "percentcompleted"),
    "focuser": ("position", "temperature", "ismoving"),
    "filterwheel": ("position", "names"),
    "rotator": ("position",),
    "dome": ("shutterstatus", "azimuth", "atpark", "slewing"),
    "safetymonitor": ("issafe",),
    "observingconditions": ("cloudcover", "dewpoint", "humidity", "skybrightness", "skyquality", "skytemperature",
                            "starfwhm", "temperature", "windspeed", "windgust", "rainrate"),
    "switch": (),
    "covercalibrator": ("coverstate",),
}
DEVICE_TYPES: tuple[str, ...] = ("telescope", *SLOW)
SWITCH_MEMBERS = ("maxswitch", "getswitchname", "getswitchvalue", "minswitchvalue", "maxswitchvalue")
MAX_SWITCHES = 32


async def alpaca_request(session: Any, method: str, url: str, **kwargs: Any) -> Any:
    """An Alpaca request context manager. Only ``GET``: any other method raises here, before anything is sent."""
    if method != "GET":
        raise ValueError(f"the observatory source is read-only: {method[:10]} requests are never sent")
    return await session.get(url, allow_redirects=False, **kwargs)


class Alpaca:
    """One Alpaca server. ``value``/``member`` return ``MISSING`` for what cannot be read; transport errors raise
    ``ConnectionError``, rejected credentials ``AuthError``, an answer that is not Alpaca ``ValueError``."""

    def __init__(self) -> None:
        self.client_id = random.randint(1, 65535)
        self._transaction = 0
        self.session: Any = None
        self.base = ""
        self.headers: dict[str, str] = {}
        self.timeout = 5.0
        self.answered = 0  # HTTP 200 answers since reset
        self.refused = 0  # other HTTP statuses since reset
        self.last_status = 0

    async def value(self, path: str, **params: Any) -> Any:
        """The ``Value`` of ``GET <base><path>``; an Alpaca error answer raises ``AlpacaError``."""
        self._transaction += 1
        query = {**{k: str(v) for k, v in params.items()}, "ClientID": str(self.client_id),
                 "ClientTransactionID": str(self._transaction)}
        try:
            r = await alpaca_request(self.session, "GET", self.base + path, params=query, headers=self.headers,
                                     timeout=aiohttp.ClientTimeout(total=self.timeout))
            async with r:
                if r.status in (401, 403):
                    raise AuthError(f"the Alpaca server refused the request (HTTP {r.status}): check the user name "
                                    "and password")
                if r.status != 200:
                    self.refused += 1
                    self.last_status = r.status
                    return MISSING
                raw = await read_capped(r, MAX_BODY, "the Alpaca answer")
        except TimeoutError:
            raise ConnectionError("the Alpaca server did not answer in time") from None
        except aiohttp.ClientError as e:
            raise ConnectionError(f"cannot reach the Alpaca server ({type(e).__name__})") from None
        try:
            doc = json.loads(raw)
            number = doc["ErrorNumber"]
            if not isinstance(number, int):
                raise TypeError
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ValueError("the answer is not an Alpaca answer (is the URL an Alpaca server?)") from None
        self.answered += 1
        if number != 0:
            raise AlpacaError(number)
        return doc.get("Value", MISSING)

    async def member(self, kind: str, number: int, name: str, **params: Any) -> Any:
        """One device member; ``MISSING`` when the device reports an error for it (HTTP 200 does not mean success)."""
        try:
            return await self.value(f"/api/v1/{kind}/{number}/{name}", **params)
        except AlpacaError as e:
            if e.number == NOT_CONNECTED:
                raise
            return MISSING


class AlpacaError(Exception):
    def __init__(self, number: int) -> None:
        super().__init__(f"Alpaca error {number:#x}")
        self.number = number


def number(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        return float(v) if math.isfinite(v) else None
    except OverflowError:
        return None


def flag(v: Any) -> bool | None:
    return v if isinstance(v, bool) else None


def text(v: Any, limit: int = 40) -> str:
    if not isinstance(v, str):
        return ""
    return "".join(c for c in v if c.isprintable()).strip()[:limit]


def enum(v: Any, names: dict[int, str]) -> str | None:
    return names.get(v) if isinstance(v, int) and not isinstance(v, bool) else None
