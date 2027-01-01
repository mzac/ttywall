"""Online inputs of the ``ais`` plugin (#790): Digitraffic, the AIS-catcher community API, BarentsWatch and AISHub.

Read-only, with a closed list of requests per service: ``GET``, and for BarentsWatch two ``POST`` that only read (the
OAuth token, and the latest positions inside an area). Nothing is ever fed, uploaded or shared. Redirects are not
followed. The request holds the observer's area (``centre``: rounded to 0.1 degree) and sometimes a key: no URL, body,
key, token or coordinate is put into an error text, a log or a fact.

Every feed gives its vessels as rows of the AIS-catcher API (``/api/v1/vessels``), so the model is the local one's.
Built from the services' documentation and tried against fakes; only Digitraffic's field names were checked against
the live service. BarentsWatch, AISHub and the community API need an account and were not tried live.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._ais import NAV_STATUSES, clean, fmt_eta, num, whole
from ttywall.plugins._ais_nmea import class_of
from ttywall.plugins._common import PoliteError, PoliteFetch

DIGITRAFFIC_URL = "https://meri.digitraffic.fi/api/ais/v1"
BARENTSWATCH_TOKEN_URL = "https://id.barentswatch.no/connect/token"
BARENTSWATCH_URL = "https://live.ais.barentswatch.no/live/v1/latest/combined"
COMMUNITY_URL = "https://api.aiscatcher.org/v1/vessels"
AISHUB_URL = "https://data.aishub.net/ws.php"

MAX_RANGE_NM = 60.0
KM_PER_DEG = 111.195
STATIC_EVERY = 600.0   # Digitraffic's names and sizes are asked this often; positions every poll
MAX_STATIC = 30_000
MAX_ROWS = 20_000


@contextmanager
def _quiet(what: str) -> Iterator[None]:
    """aiohttp's error texts quote the URL, which holds the area and for AISHub the key: only the type is kept."""
    try:
        yield
    except PoliteError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
        raise ConnectionError(f"{what} request failed ({type(e).__name__})") from None


def _json(body: bytes, what: str) -> Any:
    try:
        return json.loads(body, parse_constant=lambda c: None)
    except (ValueError, RecursionError):
        raise ValueError(f"{what}: the answer is not JSON") from None


def _layout(what: str) -> ValueError:
    return ValueError(f"{what}: the answer has an unexpected layout")


def _epoch(text: Any) -> float | None:
    try:
        t = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError):
        return None


def centre(home: tuple[float, float]) -> tuple[float, float]:
    """The observer rounded to 0.1 degree (about 11 km): all a service is told about where the display is."""
    return round(home[0] * 10) / 10 + 0.0, round(home[1] * 10) / 10 + 0.0


def box(home: tuple[float, float], range_km: float) -> tuple[float, float, float, float]:
    """``(west, south, east, north)`` round the rounded centre that covers ``range_km`` round the observer. The same
    for every observer of one 0.1 degree cell."""
    lat, lon = centre(home)
    dlat = range_km / KM_PER_DEG
    dlon = dlat / math.cos(math.radians(min(85.0, abs(lat) + dlat)))
    dlat, dlon = dlat + 0.05, dlon + 0.05                     # the observer may be this far from the rounded centre
    return (round(max(-180.0, lon - dlon), 3), round(max(-90.0, lat - dlat), 3),
            round(min(180.0, lon + dlon), 3), round(min(90.0, lat + dlat), 3))


def _eta(month: Any, day: Any, hour: Any, minute: Any) -> dict[str, Any]:
    return {"month": month, "day": day, "hour": hour, "minute": minute}


def _row(mmsi: Any, *, transponder: str | None = None, status: Any = None, course: Any = None,
         dims: tuple[Any, Any, Any, Any] = (None,) * 4, **values: Any) -> dict[str, Any]:
    """A row of the shape of the AIS-catcher API. ``transponder`` None: the service does not say; only a message 5 (a
    Class A report) carries an IMO number, a draught, a destination or an ETA, so one of those means Class A. Else it
    is unknown, and ``identity: commercial`` withholds the name."""
    static = (values.get("imo") or values.get("draught_m") or clean(values.get("destination"), 20)
              or fmt_eta(values.get("eta")))          # "no ETA" is broadcast as month 0, day 0, 24:60
    tr = transponder or ("class_a" if static else "other")
    st = whole(status, 0, 14)
    ship = whole(values.pop("ship_type", None), 1, 255)
    a, b, c, d = dims
    cog = num(course, 0, 360)
    return {**values, "mmsi": mmsi, "ship_type": ship, "transponder_type": tr, "class": class_of(tr, ship),
            "nav_status": None if st is None else NAV_STATUSES[st], "course_deg": None if cog == 360 else cog,
            "to_bow_m": a, "to_stern_m": b, "to_port_m": c, "to_starboard_m": d}


class Feed:
    """One online service. ``vessels`` is one poll; ``whole_picture``: its rows are everything it knows of the area
    (they replace the table), else they are merged into it."""

    name = ""
    floor = 60.0                      # seconds between polls, whatever ``interval`` says
    per_hour = 60
    whole_picture = True
    credit: Mapping[str, Any] = {}
    max_bytes = 8_000_000

    def __init__(self, now: Callable[[], float], clock: Callable[[], float]) -> None:
        self._now = now
        self._polite = PoliteFetch(per_hour=self.per_hour, max_bytes=self.max_bytes, entries=2, clock=clock)
        self.truncated = False

    async def vessels(self, ctx: Context, home: tuple[float, float], range_km: float,
                      expire: float) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def _get(self, ctx: Context, url: str, headers: Mapping[str, str] | None = None) -> bytes:
        with _quiet(self.name):
            return await self._polite.get(ctx.http(), url, redirects=False, what=self.name,
                                          headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                                   **(headers or {})})


class Digitraffic(Feed):
    """Fintraffic's open data: ``GET /locations`` (a radius round the rounded centre) and ``GET /vessels`` (names and
    sizes of all vessels heard, nothing about the observer in the request)."""

    name = "Digitraffic"
    per_hour = 120
    credit = {"credit": "Source: Fintraffic / digitraffic.fi, license CC 4.0 BY", "credit_required": True,
              "licence_url": "https://creativecommons.org/licenses/by/4.0/"}
    HEADERS = {"Digitraffic-User": "ttywall"}        # the application's name: no user, no installation

    def __init__(self, now: Callable[[], float], clock: Callable[[], float]) -> None:
        super().__init__(now, clock)
        self._clock = clock
        self._static: dict[int, Mapping[str, Any]] = {}
        self._static_at: float | None = None          # clock of the last request
        self._static_wall = 0.0

    async def _refresh_static(self, ctx: Context) -> None:
        if self._static_at is not None and self._clock() - self._static_at < STATIC_EVERY:
            return
        now = self._now()
        url = f"{DIGITRAFFIC_URL}/vessels"            # the first time the default: the last 24 hours
        if self._static_at is not None:
            url += "?" + urlencode({"from": int((self._static_wall - 60) * 1000)})
        doc = _json(await self._get(ctx, url, self.HEADERS), self.name)
        if not isinstance(doc, list):
            raise _layout(self.name)
        for v in doc[:MAX_STATIC]:
            mmsi = whole(v.get("mmsi"), 1, 999_999_999) if isinstance(v, Mapping) else None
            if mmsi is not None:
                self._static.pop(mmsi, None)          # to the end: the first ones are those not heard for longest
                self._static[mmsi] = v
        for mmsi in list(self._static)[:max(0, len(self._static) - MAX_STATIC)]:
            del self._static[mmsi]
        self._static_at, self._static_wall = self._clock(), now

    async def vessels(self, ctx, home, range_km, expire):
        lat, lon = centre(home)
        query = urlencode({"latitude": lat, "longitude": lon, "radius": math.ceil(range_km + 8),
                           "from": int((self._now() - expire) * 1000)})
        doc = _json(await self._get(ctx, f"{DIGITRAFFIC_URL}/locations?{query}", self.HEADERS), self.name)
        features = doc.get("features") if isinstance(doc, Mapping) else None
        if not isinstance(features, list):
            raise _layout(self.name)
        await self._refresh_static(ctx)
        now, out = self._now(), []
        for f in features[:MAX_ROWS]:
            try:
                p, (x, y) = f["properties"], f["geometry"]["coordinates"][:2]
                mmsi = whole(f.get("mmsi", p.get("mmsi")), 1, 999_999_999)
                heard = num(p.get("timestampExternal"), 0, 1e14)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if mmsi is None or heard is None:
                continue
            s = self._static.get(mmsi, {})
            e = whole(s.get("eta"), 0, (1 << 20) - 1) or 0
            draught = whole(s.get("draught"), 1, 255)
            out.append(_row(
                mmsi, status=p.get("navStat"), course=p.get("cog"), lat=y, lon=x, speed_kn=p.get("sog"),
                heading_deg=p.get("heading"), age_s=max(0.0, now - heard / 1000), name=s.get("name"),
                callsign=s.get("callSign"), imo=s.get("imo") or None, destination=s.get("destination"),
                ship_type=s.get("shipType"), draught_m=None if draught is None else draught / 10,
                eta=_eta(e >> 16, e >> 11 & 31, e >> 6 & 31, e & 63) if e else None,
                dims=tuple(s.get(f"referencePoint{k}") for k in "ABCD")))
        return out


class Community(Feed):
    """The community API of aiscatcher.org: the format of a station's own API. One request a poll (100 rows), so the
    30 calls an hour of a key are never passed. After the first listing only what changed since is asked for, as its terms
    want: of the link in ``meta.poll`` only the cursor is used, never the address."""

    name = "aiscatcher.org community"
    floor = 120.0
    per_hour = 30
    whole_picture = False
    credit = {"credit": "AIS data: AIS-catcher community (aiscatcher.org)", "credit_required": True}

    def __init__(self, now: Callable[[], float], clock: Callable[[], float]) -> None:
        super().__init__(now, clock)
        self._cursor = ""

    async def vessels(self, ctx, home, range_km, expire):
        key = ctx.secret("api_key")
        if not key:
            raise AuthError("the community API needs a key: set the api_key secret")
        west, south, east, north = box(home, range_km)
        if east - west > 4 or north - south > 4:
            raise ValueError("the area is more than the community API's 4 degrees a side: lower max_range")
        query = urlencode({"bbox": f"{west},{south},{east},{north}", "limit": 100,
                           "max_age_s": int(min(expire, 1e7)),
                           **({"cursor": self._cursor} if self._cursor else {})}, safe=",")
        try:
            body = await self._get(ctx, f"{COMMUNITY_URL}?{query}", {"Authorization": f"Bearer {key}"})
        except PoliteError as e:
            if e.status in (401, 403):
                raise AuthError(f"the community API rejected the key (HTTP {e.status})") from None
            if e.status in (400, 404, 410):
                self._cursor = ""                     # perhaps no longer kept: the whole listing next time
            raise
        doc = _json(body, self.name)
        data, meta = (doc.get("data"), doc.get("meta")) if isinstance(doc, Mapping) else (None, None)
        if not isinstance(data, list) or not isinstance(meta, Mapping):
            raise _layout(self.name)
        self._cursor = _cursor(meta.get("poll"))
        self.truncated = bool(whole(meta.get("more"), 0, 10_000_000))
        return data[:MAX_ROWS]


def _cursor(link: Any) -> str:
    """The cursor in a link of the answer, "" when there is none that is safe to send back."""
    if not isinstance(link, str) or len(link) > 2000:
        return ""
    try:
        values = parse_qs(urlsplit(link).query).get("cursor") or [""]
    except ValueError:
        return ""
    return values[0] if re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", values[0]) else ""


class BarentsWatch(Feed):
    """Live AIS of the Norwegian Coastal Administration: an OAuth token (client credentials, memory only), then the
    latest positions and static data inside a polygon."""

    name = "BarentsWatch"
    per_hour = 80                     # one query a minute and a token an hour
    credit = {"credit": "AIS: Norwegian Coastal Administration / BarentsWatch", "licence": "NLOD",
              "licence_url": "https://data.norge.no/nlod/en/2.0", "credit_required": True}

    def __init__(self, now: Callable[[], float], clock: Callable[[], float]) -> None:
        super().__init__(now, clock)
        self._clock = clock
        self._token = ""
        self._token_until = 0.0

    async def _login(self, ctx: Context) -> None:
        client, secret = ctx.secret("client_id"), ctx.secret("client_secret")
        if not client or not secret:
            raise AuthError("BarentsWatch needs the client_id and client_secret secrets")
        form = {"grant_type": "client_credentials", "scope": "ais", "client_id": client, "client_secret": secret}
        try:
            with _quiet(self.name):
                body = await self._polite.post(ctx.http(), BARENTSWATCH_TOKEN_URL, data=form, what=self.name,
                                               headers={"Accept": "application/json"})
        except PoliteError as e:
            if e.status in (400, 401, 403):
                raise AuthError(f"BarentsWatch rejected the client id or secret (HTTP {e.status})") from None
            raise
        doc = _json(body, self.name)
        token = doc.get("access_token") if isinstance(doc, Mapping) else None
        if not isinstance(token, str) or not token.isascii() or not token.isprintable() or not 0 < len(token) < 8000:
            raise _layout(self.name)
        life = num(doc.get("expires_in"), 60, 86400) or 3600.0
        self._token, self._token_until = token, self._clock() + life - 60

    async def vessels(self, ctx, home, range_km, expire):
        fresh = not self._token or self._clock() >= self._token_until
        if fresh:
            await self._login(ctx)
        west, south, east, north = box(home, range_km)
        since = datetime.fromtimestamp(self._now() - expire, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        query = {"modelType": "Full", "modelFormat": "Json", "since": since, "geometry": {
            "type": "Polygon",
            "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}}
        try:
            with _quiet(self.name):
                body = await self._polite.post(ctx.http(), BARENTSWATCH_URL, json=query, what=self.name, headers={
                    "Accept": "application/json", "Accept-Encoding": "gzip", "Authorization": f"Bearer {self._token}"})
        except PoliteError as e:
            if e.status in (401, 403):
                self._token = ""
                if e.status == 403 or fresh:
                    raise AuthError(f"BarentsWatch refused the AIS data (HTTP {e.status})") from None
            raise
        rows = _json(body, self.name)
        if not isinstance(rows, list):
            raise _layout(self.name)
        now, out = self._now(), []
        for v in rows[:MAX_ROWS]:
            if not isinstance(v, Mapping):
                continue
            heard = _epoch(v.get("msgtime"))
            if heard is None:
                continue
            draught = whole(v.get("draught"), 1, 255)
            out.append(_row(
                v.get("mmsi"), transponder={"A": "class_a", "B": "class_b"}.get(str(v.get("reportClass")), "other"),
                status=v.get("navigationalStatus"), course=v.get("courseOverGround"), lat=v.get("latitude"),
                lon=v.get("longitude"), speed_kn=v.get("speedOverGround"), heading_deg=v.get("trueHeading"),
                age_s=max(0.0, now - heard), name=v.get("name"), callsign=v.get("callSign"),
                imo=v.get("imoNumber") or None, destination=v.get("destination"), ship_type=v.get("shipType"),
                draught_m=None if draught is None else draught / 10, eta=_bw_eta(v.get("eta")),
                length_m=v.get("shipLength"), beam_m=v.get("shipWidth"),
                dims=tuple(v.get(f"dimension{k}") for k in "ABCD")))
        return out


def _bw_eta(v: Any) -> dict[str, Any] | None:
    """The ETA text, as broadcast (``MMDDHHMM``, the form its documentation leaves open; a date and time is read
    too)."""
    if not isinstance(v, str):
        return None
    if len(v) == 8 and v.isascii() and v.isdigit():
        return _eta(int(v[:2]), int(v[2:4]), int(v[4:6]), int(v[6:]))
    t = _epoch(v)
    if t is None:
        return None
    d = datetime.fromtimestamp(t, timezone.utc)
    return _eta(d.month, d.day, d.hour, d.minute)


class AisHub(Feed):
    """AISHub's web service (``format=1``: human-readable values). The key is in the query string."""

    name = "AISHub"
    credit = {"credit": "Data: AISHub contributors, https://www.aishub.net", "credit_required": True}

    async def vessels(self, ctx, home, range_km, expire):
        key = ctx.secret("api_key")
        if not key:
            raise AuthError("AISHub needs your key (its 'username'): set the api_key secret")
        west, south, east, north = box(home, range_km)
        query = urlencode({"username": key, "format": 1, "output": "json", "compress": 0, "latmin": south,
                           "latmax": north, "lonmin": west, "lonmax": east,
                           "interval": max(1, math.ceil(min(expire, 1e7) / 60))})
        try:
            body = await self._get(ctx, f"{AISHUB_URL}?{query}")
        except PoliteError as e:
            if e.status in (401, 403):
                raise AuthError(f"AISHub rejected the key (HTTP {e.status})") from None
            raise
        if b"Too frequent requests" in body[:300]:
            raise PoliteError("AISHub: too frequent requests (one a minute for each key)", 429)
        doc = _json(body, self.name)
        head = doc[0] if isinstance(doc, list) and doc and isinstance(doc[0], Mapping) else None
        if head is None:
            raise _layout(self.name)
        if head.get("ERROR"):
            said = str(head.get("ERROR_MESSAGE"))
            for word, ours in (("Invalid username", "does not know the key"), ("Blocked", "has blocked the account"),
                               ("Expired", "says the account has expired")):
                if word in said:
                    raise AuthError(f"AISHub {ours}")
            raise ConnectionError("AISHub answered with an error")
        rows = doc[1] if len(doc) > 1 else []
        if not isinstance(rows, list):
            raise _layout(self.name)
        now, out = self._now(), []
        for v in rows[:MAX_ROWS]:
            if not isinstance(v, Mapping):
                continue
            heard = _hub_time(v.get("TIME"))
            if heard is None:
                continue
            draught = num(v.get("DRAUGHT"), 0.1, 30)
            out.append(_row(
                v.get("MMSI"), status=v.get("NAVSTAT"), course=v.get("COG"), lat=v.get("LATITUDE"),
                lon=v.get("LONGITUDE"), speed_kn=v.get("SOG"), heading_deg=v.get("HEADING"),
                age_s=max(0.0, now - heard), name=v.get("NAME"), callsign=v.get("CALLSIGN"),
                imo=v.get("IMO") or None, destination=v.get("DEST"), ship_type=v.get("TYPE"), draught_m=draught,
                eta=_hub_eta(v.get("ETA")), dims=tuple(v.get(k) for k in "ABCD")))
        return out


def _hub_time(v: Any) -> float | None:
    return _epoch(v.removesuffix(" GMT")) if isinstance(v, str) else None


def _hub_eta(v: Any) -> dict[str, Any] | None:
    """``MM-DD HH:MM``; 00, 24 and 60 mean not known and are dropped by the model."""
    try:
        date, clock = str(v).split()
        return _eta(*(int(x) for x in (*date.split("-"), *clock.split(":"))))
    except (ValueError, TypeError):
        return None


FEEDS: dict[str, type[Feed]] = {"digitraffic": Digitraffic, "barentswatch": BarentsWatch,
                                "aiscatcher_community": Community, "aishub": AisHub}
