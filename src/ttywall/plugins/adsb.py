"""adsb plugin: aircraft from a local ADS-B decoder or a Flightradar24 receiver box, or, opt-in, from a public feed
(docs/plugins/adsb.md; ``_adsb_public``).

Read-only. Input ``sbs`` (and ``fr24_receiver`` with a stream port, the default): a TCP connection that only reads the
SBS-1 / BaseStation lines (port 30003); nothing is ever written to the socket. For the FR24 receiver box over HTTP only ``GET /flights.js``, ``/stats.json`` and ``/`` (HTTP Digest). Otherwise only ``GET <url>/data/aircraft.json`` (and, beside it, ``receiver.json`` and optionally ``stats.json``;
optionally ``GET <fr24feed_url>/monitor.json`` for the feeder's health). Aircraft are facts, not items; items are the
receiver and feeder health and emergency squawks. No latitude or longitude is ever published, logged or put in an
error (privacy rules of docs/plugins/adsb.md): positions become east/north kilometres relative to the receiver.
"""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import math
import re
import time
from urllib.parse import urlsplit
from collections import deque
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugins._adsb import (ALT_GROUND, ALT_UNKNOWN, EMERGENCY_CODES, EMERGENCY_SQUAWKS, F_EMERG, F_GROUND, F_INT,
                                   F_MIL, F_NOPOS, F_STALE, F_WATCH, FT_M, MAX_AIRCRAFT, NM_KM, STALE_POSITION_S, AutoRange,
                                   ListWidget, StatsWidget, fmt_dist, dist_unit, from_dist, offset_km, polar_km,
                                   range_steps_km, remember_home)
from ttywall.plugins._adsb_public import (BACKOFF_CAP, BACKOFF_FIRST, DEFAULT_RADIUS_NM, MAX_RADIUS_NM, MIN_ROUNDING, PUBLIC,
                                          RETRY_CAP, Limited, block, blocked_for, gate_wait)
from ttywall.plugins._adsb_public import fetch as public_fetch, period as public_period
from ttywall.plugins._adsb_scope import RadarWidget
from ttywall.plugins._aircraftdb import DEFAULT_URL as AIRCRAFT_DB_URL, AircraftDb, get_db
from ttywall.plugins._common import parse_location, read_capped  # noqa: F401 (parse_location re-exported)
from ttywall.plugins._fr24 import Digest, parse_flights_js, parse_status
from ttywall.plugins._sbs import SbsTable

SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"emergency": "warn", "feeder_down": "warn", "low_rate": "warn", "receiver_fault": "warn",
                    "watch": "info"}
STATUS_EVERY = 60.0  # the FR24 box's status page is polled slowly
STATS_EVERY = 10.0
SBS_PORT = 30003
SILENCE_S = 10.0  # no data for this long: the stream is stale, the connection is dropped and opened again
PUBLISH_EVERY = 1.0  # the store gets a snapshot at most this often
CONNECT_S = 5.0
RECONNECT_MAX = 30.0
RATE_WINDOW_S = 10.0
TEST_READ_S = 3.0
MAX_BODY = 2 * 1024 * 1024
KNOWN_PATHS = ("/data/aircraft.json", "/tar1090/data/aircraft.json", "/skyaware/data/aircraft.json",
               "/dump1090-fa/data/aircraft.json", "/dump1090/data/aircraft.json")
NET_ERRORS = (ConnectionError, ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError)
_HEX = re.compile(r"^~?[0-9a-f]{1,6}$")


def _f(v: Any, lo: float, hi: float) -> float | None:
    """A finite number within [lo, hi], else None (a bool, text, NaN or an absurd value is 'not sent')."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) and lo <= v <= hi else None


def clean(v: Any, n: int) -> str:
    """Untrusted text from the feed: printable ASCII without spaces, at most ``n`` characters."""
    if not isinstance(v, str):
        return ""
    return "".join(c for c in v if "!" <= c <= "~")[:n]


def watch_rules(cfg: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The ``watch`` entries as (field, lower-case pattern); field ``any`` matches hex, callsign, registration or
    type, ``flag`` the decoder's ``military`` / ``interesting`` database flags."""
    rules: list[tuple[str, str]] = []
    for raw in cfg.get("watch") or ():
        e = clean(str(raw), 24).strip().lower()
        if not e:
            continue
        field, _, pat = e.partition(":")
        if field not in ("hex", "flight", "reg", "type") or not pat:
            field, pat = ("flag" if e in ("military", "interesting") else "any"), e
        rules.append((field, pat))
    return rules


def watch_hit(rules: list[tuple[str, str]], r: Mapping[str, Any]) -> str:
    """The first pattern of ``rules`` that aircraft record ``r`` matches, else ""."""
    if not rules:
        return ""
    vals = {"hex": r["hex"], "flight": r["flight"].lower(), "reg": r["reg"].lower(), "type": r["type"].lower()}
    for field, pat in rules:
        if field == "flag":
            ok = r["mil"] if pat == "military" else r["int"]
        elif field == "any":
            ok = any(v and fnmatch.fnmatchcase(v, pat) for v in vals.values())
        else:
            ok = bool(vals[field]) and fnmatch.fnmatchcase(vals[field], pat)
        if ok:
            return pat
    return ""


class AdsbPlugin(Plugin):
    api = 1
    name = "adsb"
    title = "ADS-B aircraft"
    category = "transport"
    page_scenes = ("radar",)
    summary = "Aircraft near you from your own ADS-B receiver, or (opt-in) a public feed."
    keywords = ('aircraft', 'radar', 'planes', 'sdr', 'flights')
    default_interval = 2.0
    secrets = {"location": "Receiver position as 'lat,lon' or a grid square (locator) of 6 or 8 characters, such as JJ00aa "
                           "(wins over the decoder's receiver.json and the FR24 box's GPS; "
                           "it is converted to km on arrival and not sent anywhere, except with the input adsb_fi "
                           "or adsb_lol, where a rounded position is sent to that third party)",
               "token": "adsb.lol API key (input adsb_lol only, optional: without one at most one request every "
                        "3 minutes)",
               "password": "Password for HTTP Digest authentication, or Basic over https (FR24 receiver box, or a decoder behind "
                           "a login)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Receiver URL",
                    "description": "Required for the aircraft_json and fr24_receiver inputs. aircraft_json: base URL of readsb, dump1090-fa, tar1090 or PiAware, e.g. "
                                   "http://192.0.2.10/tar1090 (the plugin adds /data/aircraft.json unless the URL "
                                   "already ends in .json). fr24_receiver: the box's web page without a port, "
                                   "e.g. http://192.0.2.10; aircraft are read live from the same host on the SBS "
                                   "stream port below (30003)",
                    "x-ttywall": {"order": 1}},
            "input": {"enum": ["aircraft_json", "sbs", "fr24_receiver", "adsb_fi", "adsb_lol"], "default": "aircraft_json", "title": "Input",
                      "description": "aircraft_json: a dump1090/readsb decoder over HTTP. sbs: the SBS-1 stream "
                                     "(TCP port 30003) of any receiver, live, no login. fr24_receiver: a Flightradar24 "
                                     "receiver box: aircraft from its SBS stream on port 30003 (no login), and, with a "
                                     "username and password, its status and GPS position from port 80. adsb_fi, "
                                     "adsb_lol: for people without a receiver, a public feed on the internet "
                                     "(https://adsb.fi, personal non-commercial use; https://adsb.lol, ODbL data). "
                                     "These send your position, rounded, to that third party",
                      "x-ttywall": {"order": 0.9, "notice": {"values": sorted(PUBLIC), "text":
                                    "A public feed is a third party on the internet: your position, rounded to about "
                                    "11 km (or as set below), is sent to it with every request. Set the position as "
                                    "the location secret. Data from https://adsb.fi (personal, non-commercial use) "
                                    "or https://adsb.lol (ODbL)."}}},
            "public_centre_rounding": {"type": "number", "minimum": MIN_ROUNDING, "maximum": 1,
                                       "default": MIN_ROUNDING, "title": "Round the position to",
                                       "description": "Public feeds (adsb_fi, adsb_lol) only: your position goes to "
                                                      "that third party, rounded to this many degrees (0.1 is about "
                                                      "11 km) with the radius enlarged to match",
                                       "x-ttywall": {"order": 1.3}},
            "host": {"type": "string", "title": "Receiver host",
                     "description": "sbs input only: host name or address of the receiver, e.g. 192.0.2.10 "
                                    "(no http://, no port); the stream is read from the SBS port below (30003)",
                     "x-ttywall": {"order": 1.15}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": SBS_PORT, "title": "SBS port",
                     "description": "sbs input only: TCP port of the SBS-1 / BaseStation stream (usually 30003)",
                     "x-ttywall": {"order": 1.16}},
            "stream_port": {"type": "integer", "minimum": 0, "maximum": 65535, "default": SBS_PORT,
                            "title": "SBS stream port (FR24 box)",
                            "description": "fr24_receiver only: the box's SBS stream, read live from the host of the "
                                           "URL; no login needed. Default 30003. 0 = do not use the stream: poll "
                                           "flights.js over HTTP instead (needs username and password). With the "
                                           "stream on, the username and password are optional and only add the "
                                           "box's status and GPS position",
                            "x-ttywall": {"order": 1.17}},
            "username": {"type": "string", "title": "Username",
                         "description": "For HTTP Digest authentication (Basic only over https) when the receiver asks for it "
                                        "(the FR24 box always does; optional when the SBS stream is used); the "
                                        "password is a write-only secret",
                         "x-ttywall": {"order": 1.2}},
            "units": {"enum": ["aviation", "metric"], "default": "aviation", "title": "Units",
                      "description": "aviation: feet, knots, nautical miles; metric: metres, km/h, km",
                      "x-ttywall": {"order": 2}},
            "fr24feed_url": {"type": "string", "format": "uri", "title": "Flightradar24 feeder URL",
                             "description": "Optional, e.g. http://192.0.2.10:8754: reads monitor.json for the feeder's "
                                            "health only",
                             "x-ttywall": {"order": 3}},
            "max_range": {"type": "number", "minimum": 0, "title": "Ignore aircraft beyond",
                          "description": "Distance in nm (aviation) or km (metric); 0 keeps everything. For a public feed "
                                         "it is the radius asked for (0 = 50 nm, at most 250 nm)",
                          "x-ttywall": {"order": 4}},
            "hide_ground": {"type": "boolean", "default": False, "title": "Ignore aircraft on the ground",
                            "x-ttywall": {"order": 5}},
            "trail_points": {"type": "integer", "minimum": 0, "maximum": 30, "default": 6, "title": "Trail length",
                             "description": "Points kept per aircraft for the radar trails (0 = none)",
                             "x-ttywall": {"order": 6}},
            "trail_step": {"type": "number", "minimum": 1, "default": 10, "title": "Trail point every",
                           "x-ttywall": {"order": 7, "unit": "s"}},
            "alert_range": {"type": "number", "minimum": 0, "title": "Emergencies only within",
                            "description": "nm or km; 0 or empty = any distance (needs a position)",
                            "x-ttywall": {"order": 8, "advanced": True}},
            "watch": {"type": "array", "items": {"type": "string", "maxLength": 24}, "maxItems": 50,
                      "title": "Watch list",
                      "description": "One entry per line: an ICAO hex (e.g. a00001), a callsign or registration "
                                     "pattern with * and ? (TST*), an aircraft type code (B738), or the words "
                                     "military or interesting (decoder database flags). hex:, flight:, reg: and "
                                     "type: prefixes limit an entry to one field. A match is an item, severity "
                                     "'watch' (info by default)",
                      "x-ttywall": {"order": 8.5}},
            "min_message_rate": {"type": "number", "minimum": 0, "title": "Warn below messages per second",
                                 "description": "0 = off (an empty sky at night is normal)",
                                 "x-ttywall": {"order": 9, "advanced": True}},
            "quiet_after": {"type": "integer", "minimum": 0, "title": "Warn when no aircraft for",
                            "description": "Seconds; 0 = off", "x-ttywall": {"order": 10, "advanced": True, "unit": "s"}},
            "range_hold": {"type": "integer", "minimum": 0, "default": 60, "title": "Auto range changes after",
                           "description": "Seconds the radar's auto range must want another step before it changes",
                           "x-ttywall": {"order": 11, "advanced": True, "unit": "s"}},
            "use_stats": {"type": "boolean", "default": False, "title": "Read stats.json too",
                          "description": "Adds the decoder's one-minute peak signal to the stats widget",
                          "x-ttywall": {"order": 12, "advanced": True}},
            "stale_after": {"type": "integer", "minimum": 5, "default": 30, "title": "Feed stopped after",
                            "description": "Seconds the decoder's own clock (now) may stand still before the source "
                                           "counts as failed (aircraft_json only; the SBS stream is stale after 10 s "
                                           "without data)",
                            "x-ttywall": {"order": 13, "advanced": True, "unit": "s"}},
            "max_temp": {"type": "number", "minimum": 0, "default": 70, "title": "Warn above temperature",
                         "description": "Degrees Celsius; FR24 receiver box only", "x-ttywall": {"order": 13.5, "advanced": True}},
            "aircraft_db": {"enum": ["auto", "off"], "default": "auto", "title": "Aircraft types database",
                            "description": "auto: download an aircraft database (hex -> type, registration) once a week and "
                                           "look aircraft up in it locally; nothing about an aircraft is ever sent. "
                                           "off: no download, only types the receiver reports itself",
                            "x-ttywall": {"order": 13.6, "advanced": True}},
            "aircraft_db_url": {"type": "string", "title": "Aircraft database URL or file",
                                "description": "Empty = the tar1090-db aircraft.csv.gz (" + AIRCRAFT_DB_URL + "). Another "
                                               "http(s) URL, or a path of a local file (/path/aircraft.csv.gz); "
                                               "tar1090-db and OpenSky CSV formats, plain or gzip",
                                "x-ttywall": {"order": 13.7, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here (an emergency squawk is a warning by default: "
                                        "critical flashes the whole screen for something nobody in the house can act on)",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 14, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._home: tuple[float, float] | None = None  # from receiver.json, memory only
        self._home_retry = 0.0
        self._feed_now: float | None = None
        self._prev_feed_now: float | None = None
        self._feed_adv = 0.0
        self._msgs: float | None = None
        self._rate: float | None = None
        self._trails: dict[str, deque[tuple[float, float, float]]] = {}
        self._last_seen: dict[str, float] = {}
        self._count_series: deque[int] = deque(maxlen=90)
        self._rate_series: deque[float] = deque(maxlen=90)
        self._day = -1
        self._max_today = 0.0
        self._empty_since: float | None = None
        self._auto: AutoRange | None = None
        self._digest: Digest | None = None
        self._basic: str | None = None
        self._status: dict[str, Any] = {}  # FR24 box: status page fields (memory only)
        self._status_at = -1e9
        self._stats_at = -1e9
        self._temp: float | None = None
        self._sats: int | None = None
        self._db: AircraftDb | None = None  # aircraft types and registrations (downloaded database, local lookups)
        self._tbl = SbsTable()  # SBS stream: the aircraft table (memory only)
        self._link_err: str | None = None
        self._last_rx = -1e18  # loop time of the last bytes from the stream
        self._samples: deque[tuple[float, int]] = deque()
        self._status_err: str | None = None

    # ---- public feeds (opt-in) ------------------------------------------------------------------------------

    @staticmethod
    def _public_period(ctx: Context) -> float:
        cfg = ctx.config
        configured = ctx.interval if "interval" in cfg else None  # the runtime parsed it
        key = str(cfg.get("input"))
        return public_period(key, configured, key == "adsb_lol" and bool(ctx.secret("token")))

    def _public_query(self, ctx: Context) -> tuple[tuple[float, float], float]:
        """(home, radius in km): the home only from the write-only location secret."""
        home = self._secret_home(ctx)
        if home is None:
            raise ValueError("a public feed needs the location secret ('lat,lon' or a grid square)")
        units = str(ctx.config.get("units") or "aviation")
        km = from_dist(float(ctx.config.get("max_range") or 0), units) or DEFAULT_RADIUS_NM * NM_KM
        return home, min(km, MAX_RADIUS_NM * NM_KM)

    async def _poll_public(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        key = str(cfg.get("input"))
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        units = str(cfg.get("units") or "aviation")
        home, max_km = self._public_query(ctx)
        raw = await public_fetch(ctx, key, home, max_km / NM_KM)
        now = self._now()
        remember_home(ctx.id, home)
        recs = []
        for a in raw[: MAX_AIRCRAFT * 4]:
            if isinstance(a, dict):  # positions count from home, never from what the provider derived from the query
                a = {k: v for k, v in a.items() if k not in ("r_dst", "r_dir", "rssi")}
            r = self._read(a, home)
            if r is None or (cfg.get("hide_ground") and r["ground"]):
                continue
            if r["pos"] is None or math.hypot(*r["pos"]) > max_km:  # the rounded query reaches further than asked
                continue
            recs.append(r)
        recs.sort(key=lambda r: (math.hypot(*r["pos"]), r["hex"]))
        recs = recs[:MAX_AIRCRAFT]
        facts = self._facts(cfg, units, now, recs, None)
        prov = PUBLIC[key]
        facts.update(input=key, via=prov.via, fetched_at=round(now, 1), period_s=self._public_period(ctx),
                     credit=prov.via, licence="" if "ODbL" in prov.via else prov.licence, credit_required=True)
        items = [self._feed_item(cfg, sev, now, recs, units, f"{prov.name} feed")]
        items += self._emergencies(cfg, sev, recs, units)
        items += self._watch(cfg, sev, recs, units)
        return Snapshot(items=tuple(items), facts=facts)

    async def _idle(self, ctx: Context, seconds: float, fresh: bool) -> None:
        """Wait between two requests; after a good one, keep the source fresh meanwhile (its stale limit is three
        times the instance's ``interval``, which may be far shorter than the feed's floor)."""
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while (left := end - loop.time()) > 0:
            await asyncio.sleep(min(left, max(ctx.interval, 0.01)))
            if fresh:
                ctx.set_status("fresh")

    @staticmethod
    async def _keep_fresh(ctx: Context) -> None:
        while True:
            await asyncio.sleep(max(ctx.interval, 0.01))
            ctx.set_status("fresh")

    async def _run_public(self, ctx: Context) -> None:
        """Poll a public feed. Errors are handled here: the scheduler's restart back-off is shorter than the floor."""
        key = str(ctx.config.get("input"))
        self._public_query(ctx)  # a missing location fails at once
        failures, ok = 0, False
        while True:
            wait = gate_wait(key)
            if wait > 0:
                if blocked_for(key) > 0:
                    ok = False
                    ctx.set_status("failed", f"{PUBLIC[key].name} asked to wait; next request in {int(wait) + 1} s")
                await self._idle(ctx, wait, ok)
                continue
            period = self._public_period(ctx)
            beat = asyncio.create_task(self._keep_fresh(ctx)) if ok else None  # a slow answer is not a stale source
            try:
                try:
                    snap = await self._poll_public(ctx)
                finally:
                    if beat is not None:
                        beat.cancel()
                ctx.publish(snap)
                failures, ok, delay = 0, True, period
            except (ConnectionError, ValueError) as e:  # messages from _adsb_public name no URL
                failures, ok = failures + 1, False
                delay = min(period * 2 ** min(failures, 8), max(RETRY_CAP, period))
                if isinstance(e, Limited):
                    delay = max(e.after if e.after is not None else min(BACKOFF_FIRST * 2 ** min(failures - 1, 8),
                                                                        BACKOFF_CAP), period)
                    block(key, delay)
                ctx.set_status("failed", str(e))
            await self._idle(ctx, delay, ok)

    async def _test_public(self, ctx: Context, key: str) -> str:
        """One request (the provider's limit of one a second is kept; a back-off is not broken)."""
        name = PUBLIC[key].name
        if blocked_for(key) > 0:
            raise ConnectionError(f"{name} asked to wait; try again in {int(blocked_for(key)) + 1} s")
        await asyncio.sleep(gate_wait(key, 1.0))
        snap = await self._poll_public(ctx)
        return (f"{name}: {snap.facts['count']} aircraft around your rounded position (that position was sent to "
                f"{name})")

    # ---- requests -------------------------------------------------------------------------------------------

    @staticmethod
    def _dirs(cfg: Mapping[str, Any]) -> tuple[str, str]:
        """(aircraft.json URL, the directory holding receiver.json and stats.json)."""
        base = str(cfg.get("url") or "").rstrip("/")
        if not base:
            raise ValueError("the 'url' option is required for this input")
        if base.lower().endswith(".json"):
            return base, base.rsplit("/", 1)[0]
        return base + "/data/aircraft.json", base + "/data"

    async def _fetch(self, ctx: Context, url: str, what: str, accept: str = "application/json") -> bytes:
        """GET with HTTP Digest (RFC 7616: SHA-256 or MD5) when the server asks for it and a username and password are
        set; Basic only over https (it would send the password in clear). A nonce is kept and reused with a counting
        ``nc``; a 401 to a kept nonce (expired, with or without ``stale=true``) takes one new challenge. Requests that
        carry credentials do not follow redirects. Nothing here logs or quotes a header."""
        user, pw = str(ctx.config.get("username") or ""), ctx.secret("password")
        sp = urlsplit(url)
        uri = (sp.path or "/") + (f"?{sp.query}" if sp.query else "")
        fresh = False  # the Digest challenge in use was taken during this call
        for attempt in range(3):
            headers = {"Accept": accept}
            if self._digest is not None and self._digest.ready:
                headers["Authorization"] = self._digest.header("GET", uri)
            elif self._basic:
                headers["Authorization"] = self._basic
            sent = "Authorization" in headers
            async with ctx.http().get(url, headers=headers, allow_redirects=not sent) as r:
                if r.status == 401:
                    if not user or not pw:
                        raise AuthError(f"the receiver asks for a username and password ({what}, HTTP 401)")
                    hs = r.headers.getall("WWW-Authenticate", [])
                    dg = self._digest or Digest(user, pw)
                    renew = not sent or dg.is_stale(hs) or (self._digest is not None and not fresh)
                    if renew and attempt < 2 and dg.accept(hs):
                        self._digest, self._basic, fresh = dg, None, True
                        continue
                    if not sent and attempt < 2 and any(h.strip().lower().startswith("basic") for h in hs):
                        if sp.scheme.lower() != "https":
                            raise AuthError(f"the receiver asks for Basic authentication over plain http ({what}); "
                                            "ttywall sends a password that way only over https")
                        self._basic = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
                        continue
                    self._digest, self._basic = None, None
                    if not sent:
                        raise AuthError(f"the receiver offers no login method ttywall supports ({what}, HTTP 401)")
                    raise AuthError(f"the receiver rejected the username or password ({what}, HTTP 401)")
                if r.status == 403:
                    raise AuthError(f"the receiver rejected the request for {what} (HTTP 403)")
                if r.status != 200:
                    raise ConnectionError(f"{what} answered HTTP {r.status}")
                return await read_capped(r, MAX_BODY, what)
        raise AuthError(f"the receiver did not accept the login ({what})")

    async def _get(self, ctx: Context, url: str, what: str) -> Any:
        raw = await self._fetch(ctx, url, what)
        try:
            return json.loads(raw, parse_constant=lambda c: None)  # NaN and Infinity become "not sent"
        except ValueError:
            raise ValueError(f"{what} is not JSON") from None

    @staticmethod
    def _secret_home(ctx: Context) -> tuple[float, float] | None:
        loc = ctx.secret("location")
        # the radar is centred here: a 4 character square (some 2 by 1 degrees) is too coarse
        return parse_location(loc, min_chars=6) if loc else None

    async def _home_position(self, ctx: Context, rj_url: str, now: float) -> tuple[float, float] | None:
        """The location secret first, then receiver.json (held in memory, retried every 10 minutes)."""
        home = self._secret_home(ctx)
        if home is not None:
            return home
        if self._home is None and now >= self._home_retry:
            self._home_retry = now + 600
            try:
                doc = await self._get(ctx, rj_url, "receiver.json")
                lat, lon = _f(doc.get("lat"), -90, 90), _f(doc.get("lon"), -180, 180)
                if lat is not None and lon is not None:
                    self._home = (lat, lon)
            except (AuthError, AttributeError, *NET_ERRORS):
                pass  # optional, and nothing here may name the URL
        return self._home

    # ---- Flightradar24 receiver box -------------------------------------------------------------------------

    @staticmethod
    def _fr24_base(cfg: Mapping[str, Any]) -> str:
        base = str(cfg.get("url") or "").rstrip("/")
        if not base:
            raise ValueError("the 'url' option is required for this input")
        sp = urlsplit(base)
        stream = cfg.get("stream_port")
        stream = SBS_PORT if stream is None else int(stream)
        if sp.port is not None and sp.port in {SBS_PORT, stream} - {0}:
            # the stream's address typed as the URL (http://box:30003): the box's web pages are on the default port
            host = sp.hostname or ""
            base = f"{sp.scheme}://{'[' + host + ']' if ':' in host else host}{sp.path}".rstrip("/")
        return base

    async def _fr24_status(self, ctx: Context, now: float) -> None:
        if now - self._status_at < STATUS_EVERY:
            return
        self._status_at = now
        try:
            raw = await self._fetch(ctx, self._fr24_base(ctx.config) + "/", "the status page", "text/html")
            st = parse_status(raw.decode("utf-8", "replace"))
            if st:
                self._status = st
        except (AttributeError, *NET_ERRORS):
            pass  # optional; AuthError propagates

    async def _fr24_stats(self, ctx: Context, now: float) -> None:
        if now - self._stats_at < STATS_EVERY:
            return
        self._stats_at = now
        try:
            doc = await self._get(ctx, f"{self._fr24_base(ctx.config)}/stats.json?avg=1&from={int(now) - 30}", "stats.json")
            data: dict[str, list[Any]] = {}
            for b in doc.get("blocks") or []:
                for k, v in (b.get("data") or {}).items():
                    if isinstance(v, list):
                        data.setdefault(k, []).extend(v)

            def nums(k: str) -> list[float]:
                return [x for x in (_f(v, -1e9, 1e9) for v in data.get(k, [])) if x is not None]

            f1090 = nums("f1090")[-10:]
            if f1090:
                self._rate = sum(f1090) / len(f1090)
            t, s = nums("temp"), nums("sats")
            self._temp = t[-1] if t else None
            self._sats = int(s[-1]) if s else None
        except (AuthError, AttributeError, TypeError, *NET_ERRORS):
            self._rate = self._temp = self._sats = None  # optional; never show old numbers as current

    @staticmethod
    def _read_fr24(key: str, v: list[Any], home: tuple[float, float] | None) -> dict[str, Any] | None:
        """One entry of flights.js (17 slots: 0 hex, 1 lat, 2 lon, 3 track, 4 altitude ft, 5 speed kt, 6 squawk, 8 type,
        9 registration, 14 on ground, 15 vertical speed, 16 callsign). Slot 7 (the box's radar code) is never read."""
        def slot(i: int) -> Any:
            return v[i] if i < len(v) else None

        hx = clean(slot(0) if isinstance(slot(0), str) and slot(0) else key, 7).lower()
        if not _HEX.match(hx):
            return None
        lat, lon = _f(slot(1), -90, 90), _f(slot(2), -180, 180)
        placed = lat is not None and lon is not None and (lat != 0 or lon != 0)  # 0/0 means "no position"
        pos = offset_km(home[0], home[1], lat, lon) if placed and home is not None else None  # type: ignore[arg-type]
        ground = slot(14) is True
        alt = ALT_GROUND if ground else _f(slot(4), -2000, 100000)
        sq = clean(str(slot(6)) if isinstance(slot(6), (int, str)) and not isinstance(slot(6), bool) else "", 4)
        return {
            "hex": hx, "flight": clean(slot(16), 8), "type": clean(slot(8), 4).upper(), "reg": clean(slot(9), 10),
            "pos": pos, "has_latlon": placed, "age": 0.0, "ground": ground,
            "alt": ALT_UNKNOWN if alt is None else int(round(alt)),
            "gs": _f(slot(5), 0, 2000), "trk": _f(slot(3), 0, 360), "vs": _f(slot(15), -30000, 30000) or 0.0,
            "sq": int(sq) if sq.isdigit() and len(sq) == 4 else -1, "emerg": "", "mil": False, "int": False, "rssi": None}

    async def _poll_fr24(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        units = str(cfg.get("units") or "aviation")
        base = self._fr24_base(cfg)
        raw = await self._fetch(ctx, base + "/flights.js", "flights.js", "*/*")
        flights = parse_flights_js(raw)
        await self._fr24_status(ctx, now)
        await self._fr24_stats(ctx, now)
        home = self._secret_home(ctx) or self._status.get("gps")
        remember_home(ctx.id, home)
        max_km = from_dist(float(cfg.get("max_range") or 0), units) or None
        recs, no_home = [], False
        for k, v in list(flights.items())[: MAX_AIRCRAFT * 4]:
            r = self._read_fr24(k, v, home)
            if r is None:
                continue
            no_home = no_home or (home is None and r["has_latlon"])
            if cfg.get("hide_ground") and r["ground"]:
                continue
            if max_km and (r["pos"] is None or math.hypot(*r["pos"]) > max_km):
                continue
            recs.append(r)
        recs.sort(key=lambda r: (r["pos"] is None, math.hypot(*r["pos"]) if r["pos"] else 0.0, r["hex"]))
        recs = recs[:MAX_AIRCRAFT]
        facts = self._facts(cfg, units, now, recs, None)
        facts["input"] = "fr24_receiver"
        st = self._status
        if no_home:
            facts["no_home"] = True
        if "feeding" in st:
            facts["feeding"] = "YES" if st["feeding"] else "NO"
        if st.get("uptime"):
            facts["uptime"] = st["uptime"]
        temp = self._temp if self._temp is not None else st.get("temp_c")
        if temp is not None:
            facts["temperature_c"] = round(temp, 1)
        sats = self._sats if self._sats is not None else st.get("sats")
        if sats is not None:
            facts["satellites"] = sats
        items = [self._feed_item(cfg, sev, now, recs, units)]
        items += self._emergencies(cfg, sev, recs, units)
        items += self._watch(cfg, sev, recs, units)
        items += self._fr24_items(cfg, sev, st, temp)
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _fr24_items(cfg: Mapping[str, Any], sev: Mapping[str, str], st: Mapping[str, Any],
                    temp: float | None) -> list[Item]:
        out = []
        if "feeding" in st:
            out.append(Item("feeder/fr24", "FR24 feeder", Severity.OK if st["feeding"] else Severity.parse(sev["feeder_down"]),
                            "feeding" if st["feeding"] else "not feeding Flightradar24", labels={"kind": "fr24"}))
        fault = Severity.parse(sev["receiver_fault"])
        bad = [n for n, k in (("GPS", "gps_ok"), ("antenna", "antenna_ok")) if st.get(k) is False]
        if "gps_ok" in st or "antenna_ok" in st:
            out.append(Item("receiver/gps", "FR24 receiver GPS", fault if bad else Severity.OK,
                            (", ".join(bad) + " not OK") if bad else "GPS and antenna OK", labels={"kind": "adsb"}))
        if temp is not None:
            limit = float(cfg.get("max_temp") if cfg.get("max_temp") is not None else 70)
            hot = temp > limit
            out.append(Item("receiver/temp", "FR24 receiver temperature", fault if hot else Severity.OK,
                            f"{temp:.0f} C" + (f", above {limit:g} C" if hot else ""), labels={"kind": "adsb"}))
        return out

    # ---- SBS-1 stream (input sbs, or fr24_receiver with a stream port) -----------------------------------------

    @staticmethod
    def _stream_target(cfg: Mapping[str, Any]) -> tuple[str, int] | None:
        """(host, port) of the SBS stream, or None when this instance polls over HTTP."""
        inp = cfg.get("input")
        if inp == "sbs":
            host, port = str(cfg.get("host") or "").strip(), int(cfg.get("port") or SBS_PORT)
        elif inp == "fr24_receiver":
            sp = cfg.get("stream_port")
            port = SBS_PORT if sp is None else int(sp)
            if port == 0:
                return None
            host = urlsplit(str(cfg.get("url") or "")).hostname or ""
        else:
            return None
        if not host:
            raise ValueError("the SBS stream needs a host (the 'host' option, or the URL of the FR24 box)")
        return host, port

    def _db_start(self, ctx: Context) -> None:
        """Start the aircraft database (once per instance): its refresh task runs on the loop until ``run`` ends."""
        cfg = ctx.config
        if self._db is not None or cfg.get("aircraft_db", "auto") == "off":
            return
        db = get_db(str(cfg.get("aircraft_db_url") or "").strip() or AIRCRAFT_DB_URL)
        db.acquire()
        self._db = db

    def _db_stop(self) -> None:
        if self._db is not None:
            self._db.release()
            self._db = None

    async def run(self, ctx: Context) -> None:
        self._db_start(ctx)
        try:
            tgt = self._stream_target(ctx.config)
            if ctx.config.get("input") in PUBLIC:
                await self._run_public(ctx)
            elif tgt is None:
                await super().run(ctx)
            else:
                await self._run_stream(ctx, *tgt)
        finally:
            self._db_stop()

    async def _sbs_reader(self, ctx: Context, host: str, port: int) -> None:
        """Connects, reads, reconnects with back-off. Only reads: nothing is ever written to the socket. The error
        texts name the port, never the host."""
        delay = 1.0
        while True:
            writer = None
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), CONNECT_S)
                self._link_err = None
                while True:
                    try:
                        data = await asyncio.wait_for(reader.read(65536), SILENCE_S)
                    except asyncio.TimeoutError:
                        self._link_err = f"no data from the SBS stream (port {port}) for {SILENCE_S:g} s"
                        break
                    if not data:
                        self._link_err = f"the receiver closed the SBS stream (port {port})"
                        break
                    delay = 1.0
                    self._last_rx = asyncio.get_running_loop().time()
                    self._tbl.feed(data, self._now())
            except (OSError, asyncio.TimeoutError):
                self._link_err = f"cannot connect to the SBS stream (port {port})"
            finally:
                if writer is not None:
                    writer.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX)

    async def _status_loop(self, ctx: Context) -> None:
        """FR24 box in stream mode: status page and GPS position, only when a password is set, every 60 s. A page
        that does not answer clears the status (old numbers are never shown as current); a refused login becomes the
        ``receiver/login`` item, the aircraft keep coming from the stream."""
        while True:
            if ctx.secret("password"):
                try:
                    raw = await self._fetch(ctx, self._fr24_base(ctx.config) + "/", "the status page", "text/html")
                    self._status, self._status_err = parse_status(raw.decode("utf-8", "replace")) or {}, None
                except AuthError as e:
                    self._status, self._status_err = {}, str(e)
                except (AttributeError, TypeError, *NET_ERRORS):
                    self._status, self._status_err = {}, None
            await asyncio.sleep(STATUS_EVERY)

    async def _run_stream(self, ctx: Context, host: str, port: int) -> None:
        self._tbl = SbsTable()
        tasks = [asyncio.create_task(self._sbs_reader(ctx, host, port))]
        if ctx.config.get("input") == "fr24_receiver":
            tasks.append(asyncio.create_task(self._status_loop(ctx)))
        loop = asyncio.get_running_loop()
        start = loop.time()
        try:
            while True:
                await asyncio.sleep(PUBLISH_EVERY)
                for t in tasks:
                    if t.done():
                        t.result()
                now = loop.time()
                if now - self._last_rx > SILENCE_S:  # connected or not: no fresh bytes means a stale feed
                    if self._link_err or now - start > SILENCE_S:
                        ctx.set_status("failed", self._link_err
                                       or f"no data from the SBS stream (port {port}) for {SILENCE_S:g} s")
                    continue
                ctx.publish(self._stream_snapshot(ctx))
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _sbs_rec(r: dict[str, Any], home: tuple[float, float] | None, now: float) -> dict[str, Any]:
        placed = r["lat"] is not None
        pos = offset_km(home[0], home[1], r["lat"], r["lon"]) if placed and home is not None else None
        ground = bool(r["ground"])
        return {
            "hex": r["hex"], "flight": r["flight"], "type": "", "reg": "", "pos": pos, "has_latlon": placed,
            "age": max(0.0, now - r["pos_t"]) if placed else 0.0, "ground": ground,
            "alt": ALT_GROUND if ground else (ALT_UNKNOWN if r["alt"] is None else int(r["alt"])),
            "gs": r["gs"], "trk": r["trk"], "vs": r["vs"] or 0.0, "sq": r["sq"],
            "emerg": "general" if r["emerg"] else "", "mil": False, "int": False, "rssi": None}

    def _stream_rate(self, now: float) -> None:
        s = self._samples
        s.append((now, self._tbl.msgs))
        while len(s) > 2 and now - s[1][0] >= RATE_WINDOW_S:
            s.popleft()
        if len(s) >= 2 and now > s[0][0]:
            self._rate = (s[-1][1] - s[0][1]) / (now - s[0][0])

    def _stream_snapshot(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        units = str(cfg.get("units") or "aviation")
        fr24 = cfg.get("input") == "fr24_receiver"
        st = self._status if fr24 else {}
        home = self._secret_home(ctx) or st.get("gps")
        remember_home(ctx.id, home)
        self._stream_rate(now)
        max_km = from_dist(float(cfg.get("max_range") or 0), units) or None
        recs, no_home = [], False
        for raw in self._tbl.records(now):
            r = self._sbs_rec(raw, home, now)
            no_home = no_home or (home is None and r["has_latlon"])
            if cfg.get("hide_ground") and r["ground"]:
                continue
            if max_km and (r["pos"] is None or math.hypot(*r["pos"]) > max_km):
                continue
            recs.append(r)
        recs.sort(key=lambda r: (r["pos"] is None, math.hypot(*r["pos"]) if r["pos"] else 0.0, r["hex"]))
        recs = recs[:MAX_AIRCRAFT]
        facts = self._facts(cfg, units, now, recs, None)
        facts["input"] = "fr24_receiver" if fr24 else "sbs"
        facts["stream"] = True
        if no_home:
            facts["no_home"] = True
        items = [self._feed_item(cfg, sev, now, recs, units)]
        items += self._emergencies(cfg, sev, recs, units)
        items += self._watch(cfg, sev, recs, units)
        if fr24:
            if "feeding" in st:
                facts["feeding"] = "YES" if st["feeding"] else "NO"
            if st.get("uptime"):
                facts["uptime"] = st["uptime"]
            if st.get("temp_c") is not None:
                facts["temperature_c"] = round(st["temp_c"], 1)
            if st.get("sats") is not None:
                facts["satellites"] = st["sats"]
            items += self._fr24_items(cfg, sev, st, st.get("temp_c"))
            if self._status_err:
                items.append(Item("receiver/login", "FR24 receiver login", Severity.parse(sev["receiver_fault"]),
                                  f"{self._status_err}; aircraft still come from the stream", labels={"kind": "adsb"}))
        return Snapshot(items=tuple(items), facts=facts)

    async def _test_sbs(self, ctx: Context, host: str, port: int) -> str:
        """Connect, read for 3 s, report. Reads only."""
        tbl = SbsTable()
        loop = asyncio.get_running_loop()
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), CONNECT_S)
        except (OSError, asyncio.TimeoutError):
            raise ConnectionError(f"cannot connect to the SBS stream (port {port})") from None
        t0 = loop.time()
        got = 0
        try:
            while (left := TEST_READ_S - (loop.time() - t0)) > 0:
                try:
                    data = await asyncio.wait_for(reader.read(65536), left)
                except asyncio.TimeoutError:
                    break
                if not data:
                    break
                got += len(data)
                tbl.feed(data, loop.time())
        finally:
            writer.close()
        if not got:
            raise ConnectionError(f"connected to port {port}, but no data came within {TEST_READ_S:g} s")
        el = max(loop.time() - t0, 0.001)
        return f"SBS stream: {len(tbl.ac)} aircraft, {tbl.msgs / el:.0f} msg/s"

    # ---- poll -----------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        if cfg.get("input") == "fr24_receiver":
            return await self._poll_fr24(ctx)
        if cfg.get("input") in PUBLIC:
            return await self._poll_public(ctx)
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        units = str(cfg.get("units") or "aviation")
        ac_url, data_dir = self._dirs(cfg)
        doc = await self._get(ctx, ac_url, "aircraft.json")
        if not isinstance(doc, dict) or not isinstance(doc.get("aircraft"), list):
            raise ValueError("aircraft.json has an unexpected layout")
        feed_now = _f(doc.get("now"), 0, 4e9)
        if feed_now is None:
            raise ValueError("aircraft.json has no usable 'now'")
        self._advance(now, feed_now, float(cfg.get("stale_after", 30)))
        msgs = _f(doc.get("messages"), 0, 1e15)
        self._rate_from(feed_now, msgs)
        raw: list[Any] = doc["aircraft"][: MAX_AIRCRAFT * 4]

        home = None
        if any(isinstance(a, dict) and "lat" in a and not ("r_dst" in a and "r_dir" in a) for a in raw):
            home = await self._home_position(ctx, data_dir + "/receiver.json", now)
        remember_home(ctx.id, home or self._secret_home(ctx) or self._home)

        max_km = from_dist(float(cfg.get("max_range") or 0), units) or None
        recs = []
        for a in raw:
            r = self._read(a, home)
            if r is None:
                continue
            if cfg.get("hide_ground") and r["ground"]:
                continue
            if max_km and (r["pos"] is None or math.hypot(*r["pos"]) > max_km):
                continue
            recs.append(r)
        recs.sort(key=lambda r: (r["pos"] is None, math.hypot(*r["pos"]) if r["pos"] else 0.0, r["hex"]))
        recs = recs[:MAX_AIRCRAFT]

        facts = self._facts(cfg, units, now, recs, msgs)
        items = [self._feed_item(cfg, sev, now, recs, units)]
        items += self._emergencies(cfg, sev, recs, units)
        items += self._watch(cfg, sev, recs, units)
        fr = await self._fr24(ctx, sev)
        if fr is not None:
            items.append(fr)
        if cfg.get("use_stats"):
            try:
                st = await self._get(ctx, data_dir + "/stats.json", "stats.json")
                peak = _f(((st.get("last1min") or {}).get("local") or {}).get("peak_signal"), -150, 50)
                if peak is not None:
                    facts["peak_signal"] = round(peak, 1)
            except (AuthError, AttributeError, *NET_ERRORS):
                pass
        return Snapshot(items=tuple(items), facts=facts)

    def _advance(self, now: float, feed_now: float, stale_after: float) -> None:
        """The decoder's own clock must advance; a clock that stands still means a decoder that has stopped."""
        if self._feed_now is None or feed_now != self._feed_now:
            self._feed_adv = now
        elif now - self._feed_adv > stale_after:
            raise ConnectionError("the decoder's aircraft.json has stopped updating")
        self._prev_feed_now, self._feed_now = self._feed_now, feed_now

    def _rate_from(self, feed_now: float, msgs: float | None) -> None:
        prev = self._prev_feed_now
        if msgs is not None and self._msgs is not None and prev is not None and feed_now > prev and msgs >= self._msgs:
            self._rate = (msgs - self._msgs) / (feed_now - prev)
        elif msgs is not None and self._msgs is not None and msgs < self._msgs:
            self._rate = None  # the decoder restarted
        if msgs is not None and (self._msgs is None or feed_now != prev):
            self._msgs = msgs

    @staticmethod
    def _read(a: Any, home: tuple[float, float] | None) -> dict[str, Any] | None:
        """One aircraft of aircraft.json as a record with east/north km, or None when it has no usable hex."""
        if not isinstance(a, dict):
            return None
        hx = clean(a.get("hex"), 7).lower()
        if not _HEX.match(hx):
            return None
        seen = _f(a.get("seen"), 0, 1e6)
        if seen is not None and seen > 60:
            return None
        pos: tuple[float, float] | None = None
        age = _f(a.get("seen_pos"), 0, 1e6) or 0.0
        rd, rr = _f(a.get("r_dst"), 0, 3000), _f(a.get("r_dir"), 0, 360)
        lat, lon = _f(a.get("lat"), -90, 90), _f(a.get("lon"), -180, 180)
        if rd is not None and rr is not None:
            pos = polar_km(rd * NM_KM, rr)  # the decoder's own distance and bearing: no coordinates needed
        elif lat is not None and lon is not None and home is not None:
            pos = offset_km(home[0], home[1], lat, lon)
        if pos is not None and age > 120:
            pos = None
        alt_raw = a.get("alt_baro", a.get("altitude"))
        ground = alt_raw == "ground"
        alt = ALT_GROUND if ground else _f(alt_raw, -2000, 100000)
        if alt is None:
            alt = _f(a.get("alt_geom"), -2000, 100000)
        sq = clean(a.get("squawk"), 4)
        emerg = str(a.get("emergency") or "").lower()
        db = _f(a.get("dbFlags"), 0, 255)
        db = int(db) if db is not None else 0
        return {
            "hex": hx, "flight": clean(a.get("flight"), 8), "type": clean(a.get("t"), 4).upper(),
            "reg": clean(a.get("r"), 10), "pos": pos, "age": age, "ground": ground,
            "alt": ALT_UNKNOWN if alt is None else int(round(alt)),
            "gs": _f(a.get("gs"), 0, 2000), "trk": _f(a.get("track"), 0, 360),
            "vs": _f(a.get("baro_rate", a.get("geom_rate")), -30000, 30000) or 0.0,
            "sq": int(sq) if sq.isdigit() and len(sq) == 4 else -1,
            "emerg": emerg if emerg in EMERGENCY_CODES else "", "mil": bool(db & 1), "int": bool(db & 2),
            "rssi": _f(a.get("rssi"), -150, 50)}

    def _facts(self, cfg: Mapping[str, Any], units: str, now: float, recs: list[dict[str, Any]],
               msgs: float | None) -> dict[str, Any]:
        trail_n, step = int(cfg.get("trail_points", 6)), float(cfg.get("trail_step", 10))
        tracks: list[float] = []
        names: list[str] = []
        trails: list[float] = []
        dists = []
        rssis = []
        db = self._db
        watch = watch_rules(cfg)
        for i, r in enumerate(recs):
            if db is not None and not (r["type"] and r["reg"]):  # what the receiver reports wins over the database
                hit = db.lookup(r["hex"])
                if hit is not None:
                    r["type"], r["reg"] = r["type"] or hit[0], r["reg"] or hit[1]
            e, n = r["pos"] if r["pos"] else (0.0, 0.0)
            flags = (F_NOPOS if r["pos"] is None else 0) | (F_GROUND if r["ground"] else 0) | (F_MIL if r["mil"] else 0) \
                | (F_INT if r["int"] else 0) | (F_STALE if r["pos"] is not None and r["age"] > STALE_POSITION_S else 0)
            if r["sq"] in EMERGENCY_SQUAWKS or r["emerg"]:
                flags |= F_EMERG
            if watch_hit(watch, r):  # after the database lookup: type and registration from it count too
                flags |= F_WATCH
            r["flags"] = flags
            tracks += [round(e, 2), round(n, 2), r["alt"], -1 if r["gs"] is None else round(r["gs"]),
                       -1 if r["trk"] is None else round(r["trk"]), round(r["vs"]), r["sq"], round(r["age"], 1), flags,
                       0 if r["rssi"] is None else round(r["rssi"], 1)]
            names.append(" ".join((r["hex"], r["flight"] or "-", r["type"] or "-", r["reg"] or "-")))
            if r["pos"] is not None:
                dists.append(math.hypot(e, n))
            if r["rssi"] is not None:
                rssis.append(r["rssi"])
            self._last_seen[r["hex"]] = now
            if trail_n and r["pos"] is not None:
                dq = self._trails.setdefault(r["hex"], deque(maxlen=trail_n))
                if not dq or now - dq[-1][0] >= step:
                    dq.append((now, e, n))
            tr = self._trails.get(r["hex"])
            if tr:
                for _, te, tn in tr:
                    trails += [i, round(te, 2), round(tn, 2)]
        for h in [h for h, t in self._last_seen.items() if now - t > 30]:  # gone: forget its trail
            self._last_seen.pop(h, None)
            self._trails.pop(h, None)

        day = int(now // 86400)
        if day != self._day:
            self._day, self._max_today = day, 0.0
        far = max(dists, default=None)
        if far is not None:
            self._max_today = max(self._max_today, far)
        if self._auto is None:
            self._auto = AutoRange(range_steps_km(units), float(cfg.get("range_hold", 60)))
        self._auto.hold = float(cfg.get("range_hold", 60))
        self._count_series.append(len(recs))
        if self._rate is not None:
            self._rate_series.append(round(self._rate, 1))
        facts: dict[str, Any] = {
            "kind": "adsb", "units": units, "count": len(recs), "with_position": len(dists),
            "max_range_today_km": round(self._max_today, 1),
            "count_series": list(self._count_series), "rate_series": list(self._rate_series),
            "range_auto_km": round(self._auto.update(now, dists), 1),
            "tracks": tracks, "names": "\n".join(names), "trails": trails}
        if far is not None:
            facts["max_range_km"] = round(far, 1)
        if self._rate is not None:
            facts["messages_per_s"] = round(self._rate, 1)
        if rssis:
            facts["rssi_best"] = round(max(rssis), 1)
        return facts

    def _feed_item(self, cfg: Mapping[str, Any], sev: Mapping[str, str], now: float, recs: list[dict[str, Any]],
                   units: str, label: str = "ADS-B receiver") -> Item:
        n = len(recs)
        if n:
            self._empty_since = None
        elif self._empty_since is None:
            self._empty_since = now
        detail = f"{n} aircraft" + (f", {self._rate:.0f} msg/s" if self._rate is not None else "")
        low = float(cfg.get("min_message_rate") or 0)
        quiet = float(cfg.get("quiet_after") or 0)
        if low and self._rate is not None and self._rate < low:
            return Item("receiver/feed", label, Severity.parse(sev["low_rate"]),
                        f"message rate {self._rate:.0f}/s is below {low:g}/s", labels={"kind": "adsb"})
        if quiet and self._empty_since is not None and now - self._empty_since > quiet:
            return Item("receiver/feed", label, Severity.parse(sev["low_rate"]),
                        f"no aircraft for {int(now - self._empty_since)} s", labels={"kind": "adsb"})
        return Item("receiver/feed", label, Severity.OK, detail, labels={"kind": "adsb"})

    @staticmethod
    def _emergencies(cfg: Mapping[str, Any], sev: Mapping[str, str], recs: list[dict[str, Any]], units: str) -> list[Item]:
        limit = from_dist(float(cfg.get("alert_range") or 0), units) or None
        out = []
        for r in recs:
            what = EMERGENCY_SQUAWKS.get(r["sq"]) or r["emerg"]
            if not what:
                continue
            d = math.hypot(*r["pos"]) if r["pos"] else None
            if limit and (d is None or d > limit):
                continue
            detail = (f"squawk {r['sq']} ({what})" if r["sq"] in EMERGENCY_SQUAWKS else f"{what} declared")
            if d is not None:
                detail += f", {fmt_dist(d, units)} {dist_unit(units)} away"
            out.append(Item(f"emergency/{r['hex']}", f"emergency {r['flight'] or r['hex']}",
                            Severity.parse(sev["emergency"]), detail, labels={"kind": "adsb"}))
        return out

    @staticmethod
    def _watch(cfg: Mapping[str, Any], sev: Mapping[str, str], recs: list[dict[str, Any]], units: str) -> list[Item]:
        """Aircraft matching a ``watch`` entry; the item goes with the aircraft, which resolves it."""
        rules = watch_rules(cfg)
        if not rules:
            return []
        out = []
        for r in recs:
            hit = watch_hit(rules, r)
            if not hit:
                continue
            d = math.hypot(*r["pos"]) if r["pos"] else None
            detail = f"on the watch list ({hit})"
            if r["type"]:
                detail += f", {r['type']}"
            if d is not None:
                detail += f", {fmt_dist(d, units)} {dist_unit(units)} away"
            out.append(Item(f"watch/{r['hex']}", f"watch {r['flight'] or r['reg'] or r['hex']}",
                            Severity.parse(sev["watch"]), detail, labels={"kind": "adsb"}))
        return out

    async def _fr24(self, ctx: Context, sev: Mapping[str, str]) -> Item | None:
        url = ctx.config.get("fr24feed_url")
        if not url:
            return None
        down = Severity.parse(sev["feeder_down"])
        try:
            d = await self._get(ctx, str(url).rstrip("/") + "/monitor.json", "monitor.json")
            if not isinstance(d, dict):
                raise ValueError("layout")
        except (AuthError, *NET_ERRORS):
            return Item("feeder/fr24", "FR24 feeder", down, "monitor.json not reachable", labels={"kind": "fr24"})
        status = clean(str(d.get("feed_status", "")), 20).lower()
        v = d.get("d11_map_size")  # monitor.json carries numbers as text
        n = _f(float(v) if isinstance(v, str) and v.strip().isdigit() else v, 0, 1e6)
        if status == "connected":
            return Item("feeder/fr24", "FR24 feeder", Severity.OK,
                        "connected" + (f", {int(n)} aircraft seen" if n is not None else ""), labels={"kind": "fr24"})
        return Item("feeder/fr24", "FR24 feeder", down, f"feed {status or 'state unknown'}", labels={"kind": "fr24"})

    async def _test_fr24(self, ctx: Context) -> str:
        base = self._fr24_base(ctx.config)
        flights = parse_flights_js(await self._fetch(ctx, base + "/flights.js", "flights.js", "*/*"))
        st: dict[str, Any] = {}
        try:
            st = parse_status((await self._fetch(ctx, base + "/", "the status page", "text/html")).decode("utf-8", "replace"))
        except (AttributeError, *NET_ERRORS):
            pass
        recs = [self._read_fr24(k, v, None) for k, v in flights.items()]
        recs = [r for r in recs if r is not None]
        withpos = sum(1 for r in recs if r["has_latlon"])
        feeding = {True: "YES", False: "NO"}.get(st.get("feeding"), "unknown")
        ver = f" {st['version']}" if st.get("version") else ""
        return f"FR24 receiver{ver}: {len(recs)} aircraft ({withpos} with position), feeding {feeding}"

    async def test(self, ctx: Context) -> str:
        if ctx.config.get("input") in PUBLIC:
            return await self._test_public(ctx, str(ctx.config["input"]))
        tgt = self._stream_target(ctx.config)
        if tgt is not None:
            out = await self._test_sbs(ctx, *tgt)
            if ctx.config.get("input") == "fr24_receiver" and ctx.secret("password"):
                try:
                    st = parse_status((await self._fetch(ctx, self._fr24_base(ctx.config) + "/", "the status page",
                                                         "text/html")).decode("utf-8", "replace"))
                    feeding = {True: "YES", False: "NO"}.get(st.get("feeding"), "unknown")
                    out += f"; status page OK, feeding {feeding}"
                except AuthError as e:
                    out += f"; status page login failed ({e})"
                except (AttributeError, *NET_ERRORS):
                    out += "; status page not reachable"
            return out
        if ctx.config.get("input") == "fr24_receiver":
            return await self._test_fr24(ctx)
        base = str(ctx.config.get("url") or "").rstrip("/")
        if not base:
            raise ValueError("the 'url' option is required for this input")
        if base.lower().endswith(".json"):
            cands = [("", base)]
        else:
            cands = [(p, base + p) for p in KNOWN_PATHS]
        for suffix, url in cands:
            try:
                doc = await self._get(ctx, url, "aircraft.json")
            except AuthError:
                raise
            except NET_ERRORS:
                continue
            if isinstance(doc, dict) and isinstance(doc.get("aircraft"), list):
                n = len(doc["aircraft"])
                hint = ""
                if suffix and suffix != KNOWN_PATHS[0]:
                    hint = f"; found at {suffix}: add {suffix[: -len('/data/aircraft.json')]} to the URL"
                return f"connected; {n} aircraft in view{hint}"
        raise ConnectionError("no aircraft.json answered on /data, /tar1090/data, /skyaware/data, /dump1090-fa/data "
                              "or /dump1090/data under that URL")


AdsbPlugin.widgets = {"list": ListWidget, "stats": StatsWidget, "radar": RadarWidget}

# page editor sizes in characters (docs/plugins.md, size_hints); the radar wants room: its list sits on the right from 110x20
ListWidget.size_hints = SizeHints((40, 8), (80, 20), None, "both")
StatsWidget.size_hints = SizeHints((40, 8), (80, 12), (160, 20), "both")
RadarWidget.size_hints = SizeHints((40, 12), (120, 40), None, "both")
