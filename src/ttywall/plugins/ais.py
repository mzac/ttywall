"""ais plugin: vessels heard by a local AIS receiver (AIS-catcher's read API, or raw NMEA over TCP or UDP) or given by
a regional online service (docs/plugins/ais.md). Not for navigation.

Read-only: ``GET`` of a closed list of paths (``_aiscatcher``); the NMEA inputs (``_ais_nmea``) only read their TCP
connection or only receive datagrams; the online inputs (``_ais_online``) have a closed list of requests, of which two
``POST`` to BarentsWatch only read. Vessels are facts, not items; items are the feed and,
opt-in, watched vessels, distress devices and safety messages. No latitude or longitude is published or logged, and
nothing is stored: the vessel table, trails and movements live in memory only.
"""

from __future__ import annotations

import asyncio
import ipaddress
import math
import time
from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugins._adsb import NM_KM, remember_home
from ttywall.plugins._ais_chart import ChartWidget
from ttywall.plugins._ais import (CLASSES, DISTRESS_PREFIXES, F_DISTRESS, F_HIDDEN, F_NOPOS, F_STALE, F_UNDERWAY, F_WATCH,
                                  STALE_S, STATUS_WORDS, ListWidget, Motion, MovementsWidget, StatsWidget, anonymous, clean,
                                  fmt_dist, hidden_by, is_distress, kind_of, normalise, type_code, under_way, watch_hit,
                                  watch_rules, whole)
from ttywall.plugins._ais_nmea import NmeaTable, tcp_read, udp_listen
from ttywall.plugins._ais_online import FEEDS, MAX_RANGE_NM, Feed
from ttywall.plugins._aiscatcher import (MAX_PAGES, PAGE_LIMIT, Gone, Limited, NotOffered, base_url, cursor_of, get,
                                         key_may_go, listing)
from ttywall.plugins._common import parse_location

SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"receiver": "warn", "watch": "info", "distress": "warn", "safety": "info"}
HIDE = ("aton", "base_station", "moored", "class_b", "aircraft")
MIN_INTERVAL = 5.0
MAX_TABLE = 5000
MAX_LISTED = 1000  # nearest first
MAX_MOVEMENTS = 50  # of arrivals and departures, and as many of first and last heard
NMEA_INPUTS = ("nmea_tcp", "nmea_udp")
NMEA_PORT = 10110
SILENCE_S = 120.0
SETTLE_S = 360.0  # raw NMEA: every vessel in range has been heard by then; before it nothing is "first heard"
TEST_READ_S = 6.0
MAX_NUMBERS = 20000
EVENT_HISTORY_S = 24 * 3600.0
MERGE_S = 600.0  # a place event and a derived movement this close are the same one


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _networks(entries: Any) -> list[Any]:
    return [ipaddress.ip_network(str(e).strip(), strict=False) for e in entries or () if str(e).strip()]


def _hidden_kinds(cfg: Mapping[str, Any]) -> set[str]:
    if "hide" in cfg:
        return set(cfg["hide"])
    extra = ("aircraft",) if cfg.get("input") in NMEA_INPUTS else ()
    return {"aton", "base_station", *extra}


def _epoch(text: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return None


class AisPlugin(Plugin):
    api = 1
    name = "ais"
    title = "AIS ships"
    category = "transport"
    summary = "Ships from your own AIS receiver or a regional online feed. Not for navigation."
    keywords = ("ships", "vessels", "boats", "marine", "harbour", "sdr", "aiscatcher", "nmea", "aivdm",
                "rtl-ais", "digitraffic", "barentswatch", "aishub")
    default_interval = 10.0
    min_interval = MIN_INTERVAL
    page_scenes = ("ships",)
    secrets = {"location": "Observer position as 'lat,lon' or a grid square (locator) of 6 or 8 characters. Optional: "
                           "without it the station's own distances and bearings are used. It is converted to km on "
                           "arrival. Never sent anywhere, except by the online inputs: they send the service an area "
                           "round it, rounded to 0.1 degree",
               "api_key": "aiscatcher: the station's bearer key, if it has keys (sent only over https or to an address "
                          "on the local network). aiscatcher_community and aishub: your key of that service",
               "client_id": "barentswatch only: the id of your API client",
               "client_secret": "barentswatch only: the secret of your API client"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "input": {"enum": ["aiscatcher", "nmea_tcp", "nmea_udp", *FEEDS], "default": "aiscatcher",
                      "title": "Input",
                      "description": "aiscatcher: the read API of AIS-catcher v0.71 or later. nmea_tcp: connect to a "
                                     "stream of AIVDM sentences and only read (rtl-ais -T, AIS-catcher -S, ser2net). "
                                     "nmea_udp: receive AIVDM datagrams that a sender pushes here. Online, and each of these "
                                     "tells the service roughly where you are (an area from your location, rounded to "
                                     "0.1 degree): digitraffic (Finnish waters, no account), barentswatch (Norway), "
                                     "aiscatcher_community (for stations that feed it), aishub (for members who share "
                                     "a station)",
                      "x-ttywall": {"order": 0.5}},
            "url": {"type": "string", "format": "uri", "title": "Station URL",
                    "description": "aiscatcher input only, required there. The address of AIS-catcher's server, e.g. http://192.0.2.10:8100 (the "
                                   "plugin adds /api/v1)", "x-ttywall": {"order": 1}},
            "host": {"type": "string", "maxLength": 253, "title": "NMEA host",
                     "description": "nmea_tcp only, required there: host name or address to connect to, without a port",
                     "x-ttywall": {"order": 1.1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": NMEA_PORT, "title": "NMEA port",
                     "description": "nmea_tcp only: the TCP port (rtl-ais 10110, AIS-catcher -S 5010)",
                     "x-ttywall": {"order": 1.2}},
            "bind": {"type": "string", "maxLength": 64, "default": "127.0.0.1", "title": "Listen address",
                     "description": "nmea_udp only: the IP address to receive on. 127.0.0.1 hears this machine (or "
                                    "container) alone; enter its own network address, or 0.0.0.0 for every interface",
                     "x-ttywall": {"order": 1.3}},
            "listen_port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": NMEA_PORT,
                            "title": "UDP port", "description": "nmea_udp only: the port to receive on",
                            "x-ttywall": {"order": 1.4}},
            "allow_from": {"type": "array", "items": {"type": "string", "maxLength": 64}, "maxItems": 20,
                           "title": "Only from",
                           "description": "nmea_udp only: one address or network per line (192.0.2.10, 192.0.2.0/24); "
                                          "datagrams from others are dropped. Empty: any sender",
                           "x-ttywall": {"order": 1.5}},
            "silence": {"type": "integer", "minimum": 10, "maximum": 3600, "default": int(SILENCE_S),
                        "title": "Failed after silence of",
                        "description": "NMEA inputs: no good AIS sentence for this long and the source is failed "
                                       "(a TCP connection is opened anew). A quiet bay is normal",
                        "x-ttywall": {"order": 1.6, "advanced": True, "unit": "s"}},
            "own_ship": {"type": "boolean", "default": False, "title": "Show own ship",
                         "description": "NMEA inputs: also take VDO sentences (the receiver's own vessel)",
                         "x-ttywall": {"order": 1.7, "advanced": True}},
            "units": {"enum": ["nautical", "metric"], "default": "nautical", "title": "Units",
                      "description": "nautical: knots and nautical miles; metric: km/h and km",
                      "x-ttywall": {"order": 2}},
            "max_range": {"type": "number", "minimum": 0, "default": 0, "title": "Ignore vessels beyond",
                          "description": "nm or km; 0 keeps everything. The online inputs need it, at most 60 nm "
                                         "(111 km)", "x-ttywall": {"order": 3}},
            "expire": {"type": "integer", "minimum": 60, "default": 600, "title": "Forget after",
                       "description": "A vessel not heard this long is dropped (the station's own limit wins when "
                                      "shorter)", "x-ttywall": {"order": 4, "unit": "s"}},
            "hide": {"type": "array", "items": {"type": "string", "enum": list(HIDE)}, "default": ["aton", "base_station"],
                     "title": "Do not list",
                     "description": "Any of: aton (navigation aids), base_station, moored, class_b, aircraft. The "
                                    "NMEA inputs leave out aircraft too while this is not set",
                     "x-ttywall": {"order": 5}},
            "identity": {"enum": ["all", "commercial", "none"], "default": "all", "title": "Show names of",
                         "description": "all: every vessel; commercial: not Class B, sailing and pleasure craft or "
                                        "small fishing vessels; none: kind, speed and distance only",
                         "x-ttywall": {"order": 6}},
            "show_mmsi": {"type": "boolean", "default": True, "title": "Show MMSI",
                          "description": "An MMSI column for the vessels whose name is shown",
                          "x-ttywall": {"order": 7}},
            "watch": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 50,
                      "title": "Watch list",
                      "description": "One per line: an MMSI, an IMO number, a name or call sign pattern with * and ?, "
                                     "or class:passenger. A match is an item, severity 'watch' (info by default)",
                      "x-ttywall": {"order": 8}},
            "arrive_within": {"type": "number", "minimum": 0, "default": 0, "title": "Watched vessels count within",
                              "description": "nm or km; 0 = anywhere heard", "x-ttywall": {"order": 9, "advanced": True}},
            "distress": {"type": "boolean", "default": False, "title": "Report distress devices",
                         "description": "AIS-SART, man overboard and EPIRB devices. They are often tests, and ttywall "
                                        "alerts no one: it is not a rescue tool", "x-ttywall": {"order": 10, "advanced": True}},
            "safety_messages": {"type": "boolean", "default": False, "title": "Report safety messages",
                                "x-ttywall": {"order": 11, "advanced": True}},
            "safety_ttl": {"type": "integer", "minimum": 60, "default": 600, "title": "Keep a safety message for",
                           "x-ttywall": {"order": 12, "advanced": True, "unit": "s"}},
            "trail_points": {"type": "integer", "minimum": 0, "maximum": 60, "default": 20, "title": "Trail length",
                             "description": "Points kept per vessel for a chart (0 = none)",
                             "x-ttywall": {"order": 13, "advanced": True}},
            "trail_step": {"type": "number", "minimum": 5, "default": 30, "title": "Trail point every",
                           "x-ttywall": {"order": 14, "advanced": True, "unit": "s"}},
            "min_message_rate": {"type": "number", "minimum": 0, "default": 0, "title": "Warn below messages per minute",
                                 "description": "0 = off. With this or the next one set, a station that calls itself "
                                                "degraded or down is a warning too",
                                 "x-ttywall": {"order": 15, "advanced": True}},
            "quiet_after": {"type": "integer", "minimum": 0, "default": 0, "title": "Warn when nothing heard for",
                            "description": "Seconds; 0 = off (an empty bay at night is normal)",
                            "x-ttywall": {"order": 16, "advanced": True, "unit": "s"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k} for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 17, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "interval-below-5s"
        kind = options.get("input")
        if kind in FEEDS:
            most = MAX_RANGE_NM * (NM_KM if options.get("units") == "metric" else 1.0)
            if not 0 < float(options.get("max_range") or 0) <= most + 0.01:
                return ["max_range"], "online-inputs-need-a-range-of-at-most-60-nm"
        if kind == "nmea_tcp":
            host = str(options.get("host") or "").strip()
            if not host or any(c in host for c in "/ @[]") or host.count(":") == 1:  # more colons: an IPv6 address
                return ["host"], "host-required-without-scheme-port-or-path"
        if kind == "nmea_udp":
            try:
                ipaddress.ip_address(str(options.get("bind", "127.0.0.1")))
            except ValueError:
                return ["bind"], "not-an-ip-address"
            try:
                _networks(options.get("allow_from"))
            except ValueError:
                return ["allow_from"], "not-an-address-or-network"
        return None

    @classmethod
    def listen_claims(cls, options: Mapping[str, Any]) -> list[tuple[str, str, int, str]]:
        if options.get("input") != "nmea_udp":
            return []
        return [("udp", str(options.get("bind", "127.0.0.1")), int(options.get("listen_port", NMEA_PORT)),
                 "listen_port")]

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._clock = time.monotonic if now is time.time else now  # for the request floors of the online inputs
        self._feed: Feed | None = None
        self._fetched: float | None = None
        self._table: dict[int, dict[str, Any]] = {}
        self._poll_cursor: str | None = None
        self._event_cursor: str | None = None
        self._events_off = False
        self._expire_s: float | None = None
        self._truncated = False
        self._numbers: dict[int, int] = {}  # per run: the "#12" of a vessel shown without a name
        self._next_number = 0
        self.publish_every: float | None = None  # NMEA inputs: None = the poll interval
        self.reconnect = (1.0, 30.0)
        self._motion: dict[int, Motion] = {}
        self._motion_labels: dict[int, str] = {}
        self._movements: list[dict[str, Any]] = []
        self._safety: dict[str, tuple[float, int, str]] = {}  # event id -> (time, mmsi, text)
        self._distress: dict[int, float] = {}  # MMSI -> first heard as a distress device
        self._trails: dict[int, deque[tuple[float, float, float]]] = {}
        self._count_series: deque[int] = deque(maxlen=90)
        self._rate_series: deque[int] = deque(maxlen=90)
        self._day = -1
        self._far_today = 0.0
        self._started: float | None = None
        self._last_heard = 0.0
        self._loaded = False

    # ---- requests -------------------------------------------------------------------------------------------

    @staticmethod
    def _home(ctx: Context) -> tuple[float, float] | None:
        loc = ctx.secret("location")
        return parse_location(loc, min_chars=6) if loc else None

    async def _pull_vessels(self, ctx: Context, home: tuple[float, float] | None) -> None:
        """The whole list the first time, then what changed (``meta.poll``); ``full: true`` replaces the table."""
        url = base_url(str(ctx.config.get("url") or ""))
        cursor = self._poll_cursor
        for attempt in (0, 1):
            try:
                rows: list[Any] = []
                full = poll = expire = None
                page = cursor
                for n in range(MAX_PAGES):
                    params = {"limit": str(PAGE_LIMIT)}
                    if page:
                        params["cursor"] = page
                    data, meta = listing(await get(ctx, "vessels", params), "vessels")
                    rows += data
                    if n == 0:
                        full = meta.get("full") is True or cursor is None
                        poll = cursor_of(url, meta.get("poll"), "vessels")
                        expire = whole(meta.get("expire_s"), 1, 10_000_000)
                    page = cursor_of(url, meta.get("next"), "vessels")
                    if page is None or len(rows) >= MAX_TABLE:
                        break
                break
            except Gone:
                if attempt or cursor is None:
                    raise
                cursor = None  # start again without the cursor
        now = self._now()
        if full:
            self._table = {}
            self._truncated = page is not None
        for raw in rows[:MAX_TABLE]:
            r = normalise(raw, home, now)
            if r is not None and (r["mmsi"] in self._table or len(self._table) < MAX_TABLE):
                self._table[r["mmsi"]] = r
        self._poll_cursor, self._expire_s = poll, expire

    async def _pull_events(self, ctx: Context) -> list[Mapping[str, Any]]:
        """New entries of the station's journal (safety messages, places). Not offered: asked no more."""
        if self._events_off:
            return []
        url = base_url(str(ctx.config.get("url") or ""))
        out: list[Mapping[str, Any]] = []
        cursor = self._event_cursor
        try:
            for _ in range(5):
                params = {"limit": "100"}
                if cursor:
                    params["cursor"] = cursor
                data, meta = listing(await get(ctx, "events", params), "events")
                out += [e for e in data if isinstance(e, Mapping)]
                cursor = cursor_of(url, meta.get("poll"), "events")
                if meta.get("next") is None:
                    break
            self._event_cursor = cursor  # only now: a page that failed must not lose the ones before it
        except NotOffered:
            self._events_off = True
        except Gone:
            self._event_cursor = None  # the journal started again: the newest page next time
        return out

    @staticmethod
    async def _optional(ctx: Context, what: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            return await get(ctx, what, params)
        except NotOffered:
            return {}

    # ---- the model ------------------------------------------------------------------------------------------

    def _number(self, mmsi: int) -> int:
        n = self._numbers.get(mmsi)
        if n is None:
            if len(self._numbers) >= MAX_NUMBERS:  # a feed that makes up MMSIs must not grow this for ever
                self._numbers = {m: v for m, v in self._numbers.items() if m in self._table}
            self._next_number += 1
            n = self._numbers[mmsi] = self._next_number
        return n

    def _label(self, r: Mapping[str, Any], identity: str) -> str:
        if not anonymous(r, identity) and (r["name"] or r["callsign"]):
            return r["name"] or r["callsign"]
        return f"{kind_of(r)} #{self._number(r['mmsi'])}"

    def _move(self, t: float, kind: str, mmsi: int, label: str, place: str = "") -> None:
        for m in self._movements:
            if m["mmsi"] == mmsi and m["kind"] == kind and abs(m["t"] - t) <= MERGE_S:
                m["place"] = place or m["place"]
                return
        self._movements.append({"t": t, "kind": kind, "mmsi": mmsi, "label": label, "place": place})
        self._movements.sort(key=lambda m: -m["t"])
        same = [m for m in self._movements if (m["kind"] in ("IN", "OUT")) == (kind in ("IN", "OUT"))]
        if len(same) > MAX_MOVEMENTS:  # counted apart: ships passing by must not push out the arrivals
            self._movements.remove(same[-1])

    def _age_out(self, cfg: Mapping[str, Any], now: float) -> None:
        expire = float(cfg.get("expire", 600))
        if self._expire_s:
            expire = min(expire, self._expire_s)
        for mmsi, r in list(self._table.items()):
            if now - r["seen"] > expire:
                del self._table[mmsi]
        for mmsi in [m for m in self._trails if m not in self._table]:
            del self._trails[mmsi]

    def _track_motion(self, identity: str, now: float, followed: list[dict[str, Any]]) -> None:
        present = {r["mmsi"] for r in followed}
        for m in [m for m in self._motion if m not in present]:
            self._move(now, "OUT", m, self._motion_labels.pop(m, "vessel"))
            del self._motion[m]
        for r in followed:
            mmsi = r["mmsi"]
            dest = f"to {r['destination']}" if r["destination"] and not anonymous(r, identity) else ""
            label = self._label(r, identity)
            self._motion_labels[mmsi] = label
            state = self._motion.get(mmsi)
            if state is None:
                self._motion[mmsi] = Motion(under_way(r), r["seen"], r["status"])
                if self._loaded:
                    self._move(now, "IN", mmsi, label)
                continue
            what = state.step(r, r["seen"])
            if what:
                self._move(now, what, mmsi, label, dest)
        for m in self._movements:  # a name (or the ship type that withholds it) is often heard minutes later
            m["label"] = self._motion_labels.get(m["mmsi"], m["label"])

    def _take_events(self, cfg: Mapping[str, Any], identity: str, events: list[Mapping[str, Any]], now: float) -> None:
        ttl = float(cfg.get("safety_ttl", 600))
        hide = _hidden_kinds(cfg)
        for e in events:
            kind, t, mmsi = e.get("kind"), _epoch(e.get("time")), whole(e.get("mmsi"), 1, 999_999_999)
            if t is None or mmsi is None or now - t > EVENT_HISTORY_S:
                continue
            t = min(t, now)
            if kind == "safety" and cfg.get("safety_messages"):
                ident, text = clean(e.get("id"), 60).replace("/", "_"), clean(e.get("text"), 160)
                if ident and text and now - t <= ttl:
                    self._safety[ident] = (t, mmsi, text)
            elif kind in ("place_enter", "place_exit"):
                r = self._table.get(mmsi)
                if r is not None and hidden_by(r, hide):
                    continue
                if r is None and identity != "all":
                    label = f"vessel #{self._number(mmsi)}"
                elif r is None:
                    label = clean(e.get("name"), 20) or f"vessel #{self._number(mmsi)}"
                else:
                    label = self._label(r, identity)
                place = clean(e.get("text"), 20)
                way = "to" if kind == "place_enter" else "from"
                self._move(t, "ARR" if kind == "place_enter" else "DEP", mmsi, label, f"{way} {place}" if place else "")
        self._safety = {k: v for k, v in sorted(self._safety.items(), key=lambda kv: -kv[1][0])[:20] if now - v[0] <= ttl}

    def _snapshot(self, cfg: Mapping[str, Any], health: Mapping[str, Any], stats: Mapping[str, Any], now: float) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        units = str(cfg.get("units") or "nautical")
        unit_km = 1.0 if units == "metric" else NM_KM
        identity = str(cfg.get("identity") or "all")
        show_mmsi = cfg.get("show_mmsi", True) is not False
        hide = _hidden_kinds(cfg)
        max_km = float(cfg.get("max_range") or 0) * unit_km
        within = float(cfg.get("arrive_within") or 0) * unit_km
        rules = watch_rules(cfg.get("watch"))
        distress_on = bool(cfg.get("distress"))
        trail_n, step = int(cfg.get("trail_points", 20)), float(cfg.get("trail_step", 30))

        def km(r: Mapping[str, Any]) -> float:
            return math.hypot(*r["pos"]) if r["pos"] else math.inf

        shown, followed = [], []
        for r in self._table.values():
            if not (distress_on and is_distress(r)):  # a distress device is never filtered away
                if hidden_by(r, hide - {"moored"}) or (max_km and km(r) > max_km):
                    continue
                followed.append(r)  # moored vessels too, listed or not: mooring is an arrival, not going out of range
                if hidden_by(r, hide):
                    continue
            else:
                followed.append(r)
            shown.append(r)
        shown.sort(key=lambda r: (not (distress_on and is_distress(r)), km(r), r["mmsi"]))
        total = len(shown)
        listed = shown[:MAX_LISTED]

        tracks: list[float] = []
        names: list[str] = []
        trails: list[float] = []
        items: list[Item] = []
        for i, r in enumerate(listed):
            hidden = anonymous(r, identity)
            label = self._label(r, identity)
            flags = (0 if r["pos"] else F_NOPOS) | (F_STALE if now - r["seen"] > STALE_S else 0) \
                | (F_HIDDEN if hidden else 0) | (F_UNDERWAY if under_way(r) else 0)
            hit = watch_hit(rules, r)
            if hit and within and km(r) > within:
                hit = ""
            if hit:
                flags |= F_WATCH
                # an MMSI is in a key only where the user named the vessel or the MMSI is shown anyway; else a number
                named = hit == "vessel" or (show_mmsi and not hidden)
                key = f"watch/{r['mmsi']}" if named else f"watch/n{self._number(r['mmsi'])}"
                items.append(Item(key, f"watch {label}", Severity.parse(sev["watch"]),
                                  self._where(r, units, "on the watch list"), labels={"kind": "ais"}))
            if distress_on and is_distress(r):
                flags |= F_DISTRESS
                # 970, 972 and 974 number a device; a ship that sends "SART active" keeps its MMSI as elsewhere
                device = f"{r['mmsi']:09d}".startswith(DISTRESS_PREFIXES) or (show_mmsi and not hidden)
                key = f"distress/{r['mmsi']}" if device else f"distress/n{self._number(r['mmsi'])}"
                heard = self._distress.setdefault(r["mmsi"], now)
                items.append(Item(key, f"distress {label}", Severity.parse(sev["distress"]),
                                  self._where(r, units, "distress device heard (may be a test)"),
                                  labels={"kind": "ais", "row": str(i), "heard": str(int(heard))}))
            e, n = r["pos"] or (0.0, 0.0)
            tracks += [round(e, 2), round(n, 2), -1 if r["speed"] is None else round(r["speed"], 1),
                       -1 if r["course"] is None else round(r["course"]), -1 if r["heading"] is None else r["heading"],
                       r["length"], r["beam"], CLASSES.index(r["cls"]), r["status"], max(0, round(now - r["seen"])), flags,
                       round(r["draught"], 1), r["to_bow"], r["to_port"]]
            anon_fields = ("", "") if hidden else (r["destination"], r["eta"])
            names.append("\t".join((label, "" if hidden else r["callsign"], type_code(r), *anon_fields,
                                    "" if hidden else r["flag"], str(r["mmsi"]) if show_mmsi and not hidden else "")))
            if trail_n and r["pos"]:
                dq = self._trails.get(r["mmsi"])
                if dq is None or dq.maxlen != trail_n:
                    dq = self._trails[r["mmsi"]] = deque(maxlen=trail_n)
                if not dq or now - dq[-1][0] >= step:
                    dq.append((now, e, n))
                for _, te, tn in dq:
                    trails += [i, round(te, 2), round(tn, 2)]

        self._track_motion(identity, now, followed)
        self._distress = {m: t for m, t in self._distress.items() if m in self._table}

        for ident, (_, mmsi, text) in self._safety.items():
            r = self._table.get(mmsi)
            who = self._label(r, identity) if r else f"vessel #{self._number(mmsi)}"
            items.append(Item(f"safety/{ident}", "safety message", Severity.parse(sev["safety"]), f"{who}: {text}",
                              labels={"kind": "ais"}))

        placed = [r for r in listed if r["pos"]]
        day = int(now // 86400)
        if day != self._day:
            self._day, self._far_today = day, 0.0
        far = max((km(r) for r in placed), default=None)
        if far is not None:
            self._far_today = max(self._far_today, far)

        rate = None
        last_minute = stats.get("last_minute")
        if isinstance(last_minute, Mapping):
            rate = whole(last_minute.get("messages"), 0, 10_000_000)
        if rate is None and isinstance(stats.get("messages_per_second"), (int, float)):
            per_s = float(stats["messages_per_second"])
            rate = round(per_s * 60) if 0 <= per_s < 1e6 else None
        state = health.get("ais") if health.get("ais") in ("ok", "degraded", "down") else None
        self._count_series.append(total)
        if rate is not None:
            self._rate_series.append(rate)

        facts: dict[str, Any] = {
            "kind": "ais", "units": units, "count": total, "with_position": len(placed),
            "under_way": sum(1 for r in listed if under_way(r)), "farthest_today_nm": round(self._far_today / NM_KM, 1),
            "count_series": list(self._count_series), "rate_series": list(self._rate_series),
            "tracks": tracks, "names": "\n".join(names), "trails": trails,
            "trail_step": step, "trail_points": trail_n,
            "movements": "\n".join(f"{m['t']:.0f}\t{m['kind']}\t{m['label']}\t{m['place']}" for m in self._movements)}
        if placed:
            nearest = min(placed, key=km)
            facts.update(nearest_nm=round(km(nearest) / NM_KM, 2), nearest_name=self._label(nearest, identity),
                         max_range_nm=round(far / NM_KM, 2))  # type: ignore[operator]
        if rate is not None:
            facts["messages_per_min"] = rate
        if state:
            facts["health"] = state
        if self._truncated:
            facts["truncated"] = True
        items.insert(0, self._feed_item(cfg, sev, now, total, rate, state))
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _where(r: Mapping[str, Any], units: str, what: str) -> str:
        out = [what, kind_of(r)]
        if 0 <= r["status"] < len(STATUS_WORDS) and STATUS_WORDS[r["status"]]:
            out.append(STATUS_WORDS[r["status"]])
        if r["pos"]:
            metric = units == "metric"
            out.append(f"{fmt_dist(math.hypot(*r['pos']), metric)} {'km' if metric else 'nm'} away")
        return ", ".join(out)

    def _feed_item(self, cfg: Mapping[str, Any], sev: Mapping[str, str], now: float, count: int, rate: int | None,
                   state: str | None) -> Item:
        low, quiet = float(cfg.get("min_message_rate") or 0), float(cfg.get("quiet_after") or 0)
        why = ""
        if (low or quiet) and state in ("degraded", "down"):
            why = f"the station calls its reception {state}"
        elif low and rate is not None and rate < low:
            why = f"{rate} messages per minute, below {low:g}"
        elif quiet and now - self._last_heard > quiet:
            why = f"nothing heard for {int(now - self._last_heard)} s"
        title = "AIS feed" if cfg.get("input") in FEEDS else "AIS receiver"
        if why:
            return Item("receiver/feed", title, Severity.parse(sev["receiver"]), why, labels={"kind": "ais"})
        detail = f"{count} vessels" + (f", {rate} msg/min" if rate is not None else "")
        return Item("receiver/feed", title, Severity.OK, detail, labels={"kind": "ais"})

    # ---- plugin ---------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        home = self._home(ctx)
        remember_home(ctx.id, home)  # for the chart of the ships page: process memory only
        identity = str(cfg.get("identity") or "all")
        await self._pull_vessels(ctx, home)
        now = self._now()
        self._age_out(cfg, now)
        self._take_events(cfg, identity, await self._pull_events(ctx), now)  # kept even if a request below fails
        health = await self._optional(ctx, "health", {"view": "brief"})
        stats = await self._optional(ctx, "statistics", {"view": "brief"})
        if self._started is None:
            self._started = self._last_heard = now
        self._last_heard = max([self._last_heard] + [r["seen"] for r in self._table.values()])
        snap = self._snapshot(cfg, health, stats, now)
        snap = replace(snap, facts={**snap.facts, "interval": ctx.interval})
        self._loaded = True
        return snap

    # ---- online ---------------------------------------------------------------------------------------------

    def _online(self, ctx: Context) -> tuple[Feed, tuple[float, float], float]:
        """The service, the observer and the range in km; raises before any request when one is missing."""
        cfg = ctx.config
        home = self._home(ctx)
        if home is None:
            raise ValueError("the online inputs need the location secret")
        range_km = float(cfg.get("max_range") or 0) * (1.0 if cfg.get("units") == "metric" else NM_KM)
        if not 0 < range_km <= MAX_RANGE_NM * NM_KM + 0.01:
            raise ValueError("the online inputs need max_range, at most 60 nm")
        if self._feed is None:
            self._feed = FEEDS[cfg["input"]](self._now, self._clock)
        return self._feed, home, range_km

    async def poll_online(self, ctx: Context) -> Snapshot:
        """The snapshot of now. The service is asked only when its floor has passed; in between the vessels of the last
        answer are published again with their new ages, so the source stays fresh at any ``interval``."""
        cfg = ctx.config
        feed, home, range_km = self._online(ctx)
        remember_home(ctx.id, home)
        identity = str(cfg.get("identity") or "all")
        if self._fetched is None or self._clock() - self._fetched >= feed.floor:
            self._fetched = self._clock()  # a failed request counts: never a fast retry
            rows = await feed.vessels(ctx, home, range_km, float(cfg.get("expire", 600)))
            now = self._now()
            if feed.whole_picture:
                self._table = {}
            self._truncated = feed.truncated
            for raw in rows:
                r = normalise(raw, home, now)
                if r is not None and (r["mmsi"] in self._table or len(self._table) < MAX_TABLE):
                    self._table[r["mmsi"]] = r
                elif r is not None:
                    self._truncated = True
        now = self._now()
        self._age_out(cfg, now)
        if self._started is None:
            self._started = self._last_heard = now
        self._last_heard = max([self._last_heard] + [r["seen"] for r in self._table.values()])
        snap = self._snapshot(cfg, {}, {}, now)
        self._loaded = True
        return replace(snap, facts={**snap.facts, **feed.credit, "feed": feed.name,
                                    "interval": max(ctx.interval, feed.floor)})

    async def _run_online(self, ctx: Context) -> None:
        feed = self._online(ctx)[0]
        step = max(ctx.interval, self.min_interval)
        while True:
            try:
                ctx.publish(await self.poll_online(ctx))
                delay = step
            except (ConnectionError, ValueError) as e:  # an AuthError goes to the scheduler: no fast retry there
                ctx.set_status("failed", str(e))
                delay = max(step, feed.floor)
            await asyncio.sleep(delay)

    async def _test_online(self, ctx: Context) -> str:
        feed, home, range_km = self._online(ctx)
        rows = await feed.vessels(ctx, home, range_km, float(ctx.config.get("expire", 600)))
        return f"{feed.name}: {len(rows)} vessels in the area asked for"

    # ---- raw NMEA -------------------------------------------------------------------------------------------

    def nmea_snapshot(self, ctx: Context, table: NmeaTable, mono: float, listened: float,
                      refused: int = 0) -> Snapshot:
        """The same model as the AIS-catcher input, from what the sentences have told so far."""
        cfg = ctx.config
        home = table.home
        if home is None and cfg.get("max_range"):
            cfg = {**cfg, "max_range": 0}  # nothing to measure from: a limit would hide every vessel
        identity = str(cfg.get("identity") or "all")
        now = self._now()
        expire = float(cfg.get("expire", 600))
        table.expire(now, expire)
        unit_km = 1.0 if cfg.get("units") == "metric" else NM_KM
        fresh: dict[int, dict[str, Any]] = {}
        for raw in table.rows(now, float(cfg.get("max_range") or 0) * unit_km, bool(cfg.get("distress"))):
            r = normalise(raw, home, now)
            if r is not None:
                fresh[r["mmsi"]] = r
        self._table = fresh
        self._take_events(cfg, identity, table.safety_events(_iso), now)
        if self._started is None:
            self._started = self._last_heard = now
        if table.last_valid is not None:
            self._last_heard = max(self._last_heard, now - (mono - table.last_valid))
        stats = {"last_minute": {"messages": table.rate(mono)}} if listened >= 60 else {}
        snap = self._snapshot(cfg, {}, stats, now)
        items = snap.items
        if home is None:
            items = (replace(items[0], detail=f"{items[0].detail}; no distances without the location secret"),
                     *items[1:])
        facts = {**snap.facts, "interval": ctx.interval, "bad_sentences": table.decoder.bad,
                 "jumps_dropped": table.jumps}
        if cfg.get("input") == "nmea_udp":
            facts["senders_refused"] = refused
        self._loaded = listened >= SETTLE_S  # until then a vessel heard for the first time was simply there
        return replace(snap, items=items, facts=facts)

    def _resume(self, table: NmeaTable, expire: float) -> None:
        """The feed is back after a silence. What was not heard meanwhile did not sail away: forget it without an OUT
        (the caller lets the table settle again, so what comes back is not an IN)."""
        table.expire(self._now(), expire)
        self._motion = {m: s for m, s in self._motion.items() if m in table.vessels}
        self._motion_labels = {m: s for m, s in self._motion_labels.items() if m in self._motion}
        self._loaded = False

    def _nmea_table(self, ctx: Context) -> NmeaTable:
        home = self._home(ctx)
        remember_home(ctx.id, home)
        return NmeaTable(home, bool(ctx.config.get("own_ship")), bool(ctx.config.get("safety_messages")))

    async def _open_udp(self, ctx: Context, table: NmeaTable):
        cfg = ctx.config
        return await udp_listen(str(cfg.get("bind", "127.0.0.1")), int(cfg.get("listen_port", NMEA_PORT)), table,
                                _networks(cfg.get("allow_from")), self._now)

    async def _run_nmea(self, ctx: Context) -> None:
        cfg = ctx.config
        table = self._nmea_table(ctx)
        silence = float(cfg.get("silence", SILENCE_S))
        loop = asyncio.get_running_loop()
        state: dict[str, str | None] = {"error": None}
        udp = reader = None
        if cfg.get("input") == "nmea_udp":
            udp = await self._open_udp(ctx, table)
        else:
            host = str(cfg.get("host") or "").strip()
            if not host:
                raise ValueError("the nmea_tcp input needs the 'host' option")
            reader = asyncio.create_task(tcp_read(host, int(cfg.get("port", NMEA_PORT)), table, silence, state,
                                                  self._now, self.reconnect))
        every = self.publish_every or max(ctx.interval, self.min_interval)
        start = loop.time()
        due = start
        silent = False
        try:
            while True:
                await asyncio.sleep(min(0.5, every))
                if reader is not None and reader.done():
                    reader.result()
                mono = loop.time()
                if mono < due:
                    continue
                heard = table.last_valid
                if heard is not None and mono - heard <= silence:  # freshness follows sentences, not the connection
                    if silent:
                        silent, start = False, mono
                        self._resume(table, float(cfg.get("expire", 600)))
                    ctx.publish(self.nmea_snapshot(ctx, table, mono, mono - start, udp.refused if udp else 0))
                elif mono - (start if heard is None else heard) > silence:
                    silent = silent or heard is not None
                    ctx.set_status("failed", state["error"] or f"no AIS sentences for {silence:g} s")
                elif heard is None and state["error"]:
                    ctx.set_status("failed", state["error"])
                else:
                    continue  # still waiting for the first sentence: look again soon
                due = mono + every
        finally:
            if udp is not None:
                udp.close()
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)

    async def _test_nmea(self, ctx: Context) -> str:
        cfg = ctx.config
        table = self._nmea_table(ctx)
        loop = asyncio.get_running_loop()
        end = loop.time() + TEST_READ_S
        udp = writer = None
        if cfg.get("input") == "nmea_udp":
            port = int(cfg.get("listen_port", NMEA_PORT))
            udp = await self._open_udp(ctx, table)
        else:
            port = int(cfg.get("port", NMEA_PORT))
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(str(cfg.get("host") or "").strip(), port), TEST_READ_S)
            except (OSError, asyncio.TimeoutError, UnicodeError):
                raise ConnectionError(f"cannot connect to the NMEA source (port {port})") from None
        try:
            if writer is None:
                await asyncio.sleep(TEST_READ_S)
            else:
                lines = table.lines(loop.time, self._now)
                while (left := end - loop.time()) > 0:
                    try:
                        data = await asyncio.wait_for(reader.read(65536), left)
                    except asyncio.TimeoutError:
                        break
                    if not data:
                        break
                    lines.feed(data)
                    await asyncio.sleep(0)
        finally:
            if udp is not None:
                udp.close()
            if writer is not None:
                writer.close()
        d = table.decoder
        where = f"udp port {port}" if udp is not None else f"port {port}"
        if not d.sentences:
            extra = f" ({d.bad} other lines)" if d.bad else ""
            if udp is not None and udp.refused:
                extra += f" ({udp.refused} datagrams from senders outside allow_from)"
            raise ConnectionError(f"no AIS sentence on {where} within {TEST_READ_S:g} s{extra}")
        return f"NMEA on {where}: {d.sentences} sentences, {d.messages} messages, {len(table.vessels)} vessels"

    async def run(self, ctx: Context) -> None:
        if ctx.config.get("input") in FEEDS:
            await self._run_online(ctx)
            return
        if ctx.config.get("input") in NMEA_INPUTS:
            await self._run_nmea(ctx)
            return
        while True:
            try:
                ctx.publish(await self.poll(ctx))
                delay = max(ctx.interval, self.min_interval)
            except Limited as e:  # the server says how long: the scheduler's own back-off would be sooner
                ctx.set_status("failed", str(e))
                delay = max(e.after, self.min_interval)
            await asyncio.sleep(delay)

    async def test(self, ctx: Context) -> str:
        if ctx.config.get("input") in FEEDS:
            return await self._test_online(ctx)
        if ctx.config.get("input") in NMEA_INPUTS:
            return await self._test_nmea(ctx)
        base = base_url(str(ctx.config.get("url") or ""))
        self._home(ctx)
        doc = await get(ctx, "health")
        stations = doc.get("stations")
        n = len(stations) if isinstance(stations, Mapping) else 0
        data, meta = listing(await get(ctx, "vessels", {"limit": "1"}), "vessels")
        total = len(data) + (whole(meta.get("more"), 0, 10_000_000) or 0)
        state = clean(doc.get("ais"), 10) or "unknown"
        out = f"AIS-catcher API v1: {n} station{'' if n == 1 else 's'}, reception {state}, {total} vessels"
        if ctx.secret("api_key") and not key_may_go(base):
            out += "; warning: the key is not sent over plain http to an address outside the local network, use https"
        return out


AisPlugin.widgets = {"chart": ChartWidget, "list": ListWidget, "stats": StatsWidget, "movements": MovementsWidget}

ChartWidget.size_hints = SizeHints((40, 8), (96, 30), None, "both")
ListWidget.size_hints = SizeHints((40, 8), (100, 24), None, "both")
StatsWidget.size_hints = SizeHints((40, 8), (60, 12), (120, 20), "both")
MovementsWidget.size_hints = SizeHints((40, 8), (60, 14), None, "both")
