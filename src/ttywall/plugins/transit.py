"""transit plugin: next departures and service alerts from a GTFS-realtime feed (docs/plugins/transit.md).

Read-only: only ``GET`` of the agency's TripUpdates and ServiceAlerts feeds (protobuf, decoded by the minimal reader
in ``_gtfsrt.py``) and, optionally, of the static GTFS zip (route, stop and headsign names; refreshed once a day).
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import time
import zipfile
from typing import Any, Callable, Mapping

import ttywall.plugins._gtfsrt as rt
from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREY, C_RED, C_WHITE, SEV_FG, SEV_WORD, Cell, draw_table, notice,
                                     read_capped)
from ttywall.plugins._transit_board import PixelBoard

SEVERITY_DEFAULTS = {"alert": "warn", "cancelled": "warn", "delayed": "info"}
SEVERITY_TITLES = {"alert": "Service alert on your stops or routes", "cancelled": "Next departure or a route trip cancelled",
                   "delayed": "Next departure delayed"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_STOPS = 20
MAX_FEED_BYTES = 8 * 1024 * 1024
MAX_STATIC_BYTES = 128 * 1024 * 1024
MAX_TRIP_ROWS = 1_000_000  # rows read from any one file of the static zip
MAX_ROUTE_NAMES = 20_000
MAX_FEED_AGE = 600.0  # a feed whose own timestamp is older than this is not current: fail rather than show it
STATIC_REFRESH = 24 * 3600.0
STATIC_RETRY = 600.0
GRACE = 30.0  # a departure this many seconds past is still shown ("now")
MAX_CANCEL_ITEMS = 20
MAX_ALERT_ITEMS = 20
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
DISRUPTIVE = {1, 2, 3, 4, 6, 9}  # alert effects that mean the service itself is affected


def clean(text: str, limit: int) -> str:
    return " ".join(str(text).split())[:limit]


def _csv_rows(zf: zipfile.ZipFile, name: str):
    if name not in zf.namelist():
        return None
    return csv.DictReader(io.TextIOWrapper(zf.open(name), encoding="utf-8-sig", newline=""))


async def load_static(data: bytes, want_stops: set[str] | None = None,
                      want_routes: set[str] | None = None) -> dict[str, dict[str, Any]]:
    """Names from a static GTFS zip: routes (id -> short or long name), stops (id -> name), trips (id -> (route, headsign)).

    Only the stops in ``want_stops`` and, when ``want_routes`` is given, only the trips of those routes are kept (a big
    agency's zip holds hundreds of thousands of rows; memory stays bounded by what this instance shows)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("the static GTFS file is not a zip") from None
    routes: dict[str, str] = {}
    stops: dict[str, str] = {}
    trips: dict[str, tuple[str, str]] = {}
    shared: dict[tuple[str, str], tuple[str, str]] = {}  # many trips share route + headsign: keep one tuple
    try:
        for n, r in enumerate(_csv_rows(zf, "routes.txt") or ()):
            if n >= MAX_TRIP_ROWS:
                break
            rid = (r.get("route_id") or "").strip()
            if rid and len(routes) < MAX_ROUTE_NAMES:
                routes[rid] = clean(r.get("route_short_name") or r.get("route_long_name") or rid, 24)
            if n % 2000 == 1999:
                await asyncio.sleep(0)
        for n, r in enumerate(_csv_rows(zf, "stops.txt") or ()):
            if n >= MAX_TRIP_ROWS:
                break
            sid = (r.get("stop_id") or "").strip()
            if sid and (want_stops is None or sid in want_stops):
                stops[sid] = clean(r.get("stop_name") or sid, 40)
            if n % 2000 == 1999:
                await asyncio.sleep(0)
        for n, r in enumerate(_csv_rows(zf, "trips.txt") or ()):
            if n >= MAX_TRIP_ROWS:
                break
            tid = (r.get("trip_id") or "").strip()
            rid = (r.get("route_id") or "").strip()
            if tid and (not want_routes or rid in want_routes):
                pair = (rid, clean(r.get("trip_headsign") or "", 40))
                trips[tid] = shared.setdefault(pair, pair)
            if n % 2000 == 1999:
                await asyncio.sleep(0)  # a big agency: let the other sources run
    except (csv.Error, zipfile.BadZipFile, UnicodeDecodeError) as e:
        raise ValueError(f"the static GTFS file could not be read ({type(e).__name__})") from None
    if not (routes or stops or trips):
        raise ValueError("the static GTFS file has no routes, stops or trips")
    return {"routes": routes, "stops": stops, "trips": trips}


class TransitPlugin(Plugin):
    api = 1
    name = "transit"
    title = "Transit departures (GTFS-realtime)"
    category = "transport"
    page_scenes = ("transit",)
    summary = "Next departures, delays, cancellations and service alerts for your stops (GTFS-realtime)."
    keywords = ("bus", "train", "tram", "metro", "gtfs", "departures", "timetable", "public transport", "delay")
    default_interval = 30.0
    secrets = {"api_key": "API key of the agency's feed (optional; sent in the header named by api_key_header)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["trip_updates_url", "stops"],
        "properties": {
            "trip_updates_url": {"type": "string", "format": "uri", "title": "TripUpdates feed URL",
                                 "description": "The agency's GTFS-realtime TripUpdates feed (protobuf), "
                                                "e.g. https://transit.example.com/gtfs-rt/trip-updates",
                                 "x-ttywall": {"order": 1}},
            "stops": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_STOPS,
                      "title": "Stops",
                      "description": "One stop_id per line, as in the agency's stops.txt (the departures at each are shown)",
                      "x-ttywall": {"order": 2}},
            "routes": {"type": "array", "items": {"type": "string"}, "maxItems": 50, "title": "Routes",
                       "description": "Only these route_ids (empty: every route at the stops)",
                       "x-ttywall": {"order": 3}},
            "alerts_url": {"type": "string", "format": "uri", "title": "ServiceAlerts feed URL",
                           "description": "The GTFS-realtime ServiceAlerts feed; may be the same URL as the TripUpdates "
                                          "feed when the agency publishes one combined feed",
                           "x-ttywall": {"order": 4}},
            "static_url": {"type": "string", "format": "uri", "title": "Static GTFS zip URL",
                           "description": "Optional: the agency's GTFS zip, read once a day for route, stop and "
                                          "destination names",
                           "x-ttywall": {"order": 5}},
            "departures": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5,
                           "title": "Departures per stop", "x-ttywall": {"order": 6}},
            "look_ahead_minutes": {"type": "integer", "minimum": 5, "maximum": 720, "default": 60,
                                   "title": "Look ahead", "x-ttywall": {"order": 7, "unit": "minutes"}},
            "delay_warn_minutes": {"type": "integer", "minimum": 1, "maximum": 240, "default": 10,
                                   "title": "Delay that counts as a problem",
                                   "description": "The next departure at a stop delayed by this much or more",
                                   "x-ttywall": {"order": 8, "unit": "minutes"}},
            "api_key_header": {"type": "string", "default": "x-api-key", "pattern": "^[A-Za-z0-9-]{1,64}$", "title": "API key header name",
                               "description": "Header the API key is sent in (when a key is set)",
                               "x-ttywall": {"order": 9, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": SEVERITY_TITLES[k]}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 10, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._static: dict[str, dict[str, Any]] | None = None
        self._static_at = 0.0
        self._static_try = 0.0
        self._static_key = ""

    async def _get(self, ctx: Context, url: str, limit: int, what: str) -> bytes:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/x-protobuf, */*"}
        key = ctx.secret("api_key")
        if key:
            headers[str(ctx.config.get("api_key_header") or "x-api-key")] = key
        # a request that carries the key does not follow redirects (the header would go to the other host too)
        async with ctx.http().get(url, headers=headers, allow_redirects=not key) as r:
            if r.status in (401, 403):
                raise AuthError(f"the {what} refused the API key (HTTP {r.status})")
            if key and 300 <= r.status < 400:
                raise ConnectionError(f"the {what} redirects (HTTP {r.status}); with an API key set, give the final URL")
            if r.status != 200:
                raise ConnectionError(f"the {what} answered HTTP {r.status}")
            return await read_capped(r, limit, what)

    async def _names(self, ctx: Context) -> bool:
        """Refresh the static names when due; True when names are available (possibly from an older download)."""
        url = str(ctx.config.get("static_url") or "")
        if not url:
            self._static = None
            return False
        now = self._now()
        want_stops = {str(x).strip() for x in ctx.config.get("stops") or []}
        want_routes = {str(x).strip() for x in ctx.config.get("routes") or [] if str(x).strip()}
        cache_key = f"{url}|{sorted(want_stops)}|{sorted(want_routes)}"
        if cache_key != self._static_key:
            self._static, self._static_at, self._static_try, self._static_key = None, 0.0, 0.0, cache_key
        if self._static is not None and now - self._static_at < STATIC_REFRESH:
            return True
        if self._static is None and now - self._static_try < STATIC_RETRY and self._static_try:
            return False
        self._static_try = now
        try:
            data = await self._get(ctx, url, MAX_STATIC_BYTES, "static GTFS file")
            self._static = await load_static(data, want_stops, want_routes or None)
            self._static_at = now
        except Exception:  # names are optional: keep the older ones, or show ids
            if self._static is not None:
                self._static_at = now - STATIC_REFRESH + STATIC_RETRY
        return self._static is not None

    async def _feed(self, ctx: Context, url: str, what: str) -> rt.Feed:
        data = await self._get(ctx, url, MAX_FEED_BYTES, what)
        try:
            # a big agency's feed is megabytes of protobuf: decode it off the event loop (pure function, no shared state)
            feed = await asyncio.to_thread(rt.parse_feed, data) if len(data) > 256 * 1024 else rt.parse_feed(data)
        except ValueError as e:
            raise ValueError(f"unexpected answer from the {what}: {e}") from None
        if feed.timestamp and self._now() - feed.timestamp > MAX_FEED_AGE:
            raise ValueError(f"the {what} is stale (its own timestamp is {int(self._now() - feed.timestamp)} s old)")
        return feed

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        stops = [str(s).strip() for s in cfg.get("stops") or [] if str(s).strip()]
        routes = {str(r).strip() for r in cfg.get("routes") or [] if str(r).strip()}
        per_stop = int(cfg.get("departures") or 5)
        ahead = int(cfg.get("look_ahead_minutes") or 60) * 60
        delay_warn = int(cfg.get("delay_warn_minutes") or 10) * 60
        tu_url = str(cfg["trip_updates_url"])
        al_url = str(cfg.get("alerts_url") or "")
        now = self._now()

        feed = await self._feed(ctx, tu_url, "TripUpdates feed")
        alerts = feed.alerts  # a combined feed (or no alerts_url) carries them in the TripUpdates feed
        if al_url and al_url != tu_url:
            alerts = (await self._feed(ctx, al_url, "ServiceAlerts feed")).alerts
        names = await self._names(ctx)
        st = self._static if names and self._static else {"routes": {}, "stops": {}, "trips": {}}

        rows: dict[str, list[dict[str, Any]]] = {s: [] for s in stops}
        cancelled_trips: list[rt.TripUpdate] = []
        for tu in feed.trips:
            static_route, headsign = st["trips"].get(tu.trip_id, ("", ""))
            route = tu.route_id or static_route
            if routes and route not in routes:
                continue
            touched = False
            known = [s.time for s in tu.stops if s.time]
            for s in tu.stops:
                if s.stop_id not in rows or s.relationship == rt.NO_DATA:
                    continue
                cancelled = tu.relationship == rt.CANCELED or s.relationship == rt.SKIPPED
                t = s.time
                if t is None and not cancelled:
                    continue  # no absolute time and no static stop_times to compute one
                if t is None and known and (max(known) < now - GRACE or min(known) > now + ahead):
                    continue  # a cancelled stop without a time, in a trip that runs outside the window
                if t is not None and not (now - GRACE <= t <= now + ahead):
                    continue
                touched = True
                rows[s.stop_id].append({"time": t, "delay": s.delay, "cancelled": cancelled, "trip": tu.trip_id,
                                        "route": route, "dest": headsign, "seq": s.stop_sequence})
            if tu.relationship == rt.CANCELED and not touched and routes and route in routes:
                cancelled_trips.append(tu)

        items: list[Item] = []
        facts: dict[str, Any] = {}
        total = cancelled_n = 0
        shown_routes: set[str] = set()
        for order, stop in enumerate(stops):
            lst = sorted(rows[stop], key=lambda d: (d["time"] is None, d["time"] or 0))[:per_stop]
            stop_name = st["stops"].get(stop, stop)
            seen: set[str] = set()
            for idx, d in enumerate(lst):
                route_name = st["routes"].get(d["route"], d["route"]) or "?"
                shown_routes.add(d["route"])
                # keyed by trip, not time: predictions move every poll, and an acked delay must stay acked
                base = f"dep/{clean(stop, 40)}/{clean(d['trip'], 60) if d['trip'] else clean(route_name, 24) + '@' + str(d['time'] or 0)}"
                key = base if base not in seen else f"{base}/{d['seq'] if d['seq'] is not None else d['time'] or 0}"
                if key in seen:
                    continue
                seen.add(key)
                late = d["delay"] is not None and d["delay"] >= delay_warn
                if d["cancelled"]:
                    s_, why = (Severity.parse(sev["cancelled"]) if idx == 0 else Severity.INFO), "cancelled"
                    cancelled_n += 1
                elif late:
                    s_, why = (Severity.parse(sev["delayed"]) if idx == 0 else Severity.OK), f"delayed {d['delay'] // 60} min"
                else:
                    s_, why = Severity.OK, ""
                mins = "" if d["time"] is None else f"in {max(0, int((d['time'] - now) // 60))} min"
                items.append(Item(key, clean(f"{route_name} {d['dest']}", 60), s_,
                                  why or mins or "on schedule",
                                  labels={"kind": "departure", "stop": stop, "stop_name": stop_name,
                                          "route": route_name, "dest": d["dest"], "order": str(order),
                                          "time": str(d["time"] or ""),
                                          "delay": "" if d["delay"] is None else str(int(d["delay"])),
                                          "cancelled": "1" if d["cancelled"] else "",
                                          "late": "1" if late and not d["cancelled"] else ""}))
            total += len(seen)
            first = next((d["time"] for d in lst if d["time"] and not d["cancelled"]), None)
            if first is not None:
                facts[f"stop/{stop}/next_minutes"] = max(0, int((first - now) // 60))
        for tu in cancelled_trips[:MAX_CANCEL_ITEMS]:
            name = st["routes"].get(tu.route_id or st["trips"].get(tu.trip_id, ("", ""))[0], tu.route_id)
            cancelled_n += 1
            items.append(Item(f"cancel/{clean(tu.trip_id, 60)}", clean(f"{name} trip cancelled", 60),
                              Severity.parse(sev["cancelled"]), f"trip {clean(tu.trip_id, 30)} is cancelled",
                              labels={"kind": "cancellation", "route": name, "dest": "trip cancelled", "cancelled": "1"}))

        alert_items = self._alerts(alerts, now, set(stops), routes, shown_routes, sev, st)
        items += alert_items
        facts.update(departures=total, alerts=len(alert_items), cancelled=cancelled_n,
                     feed_age=int(now - feed.timestamp) if feed.timestamp else 0, static_names=bool(names),
                     stops=[{"id": s, "name": st["stops"].get(s, s)} for s in stops], look_ahead_minutes=ahead // 60)
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _alerts(alerts: list[rt.Alert], now: float, stops: set[str], routes: set[str], shown: set[str],
                sev: Mapping[str, str], st: Mapping[str, Any]) -> list[Item]:
        out: list[Item] = []
        seen: set[str] = set()
        for a in alerts:
            if a.periods and not any((s or 0) <= now and (not e or now <= e) for s, e in a.periods):
                continue
            hit_routes = [r for r in a.routes if r in routes or (not routes and r in shown)]
            hit_stop = any(s in stops for s in a.stops)
            if not (hit_routes or hit_stop or a.agency_wide):
                continue
            if a.severity == rt.SEV_SEVERE:
                s_ = Severity.CRIT
            elif a.severity == rt.SEV_INFO or (a.effect and a.effect not in DISRUPTIVE) or (a.agency_wide and not hit_routes and not hit_stop):
                s_ = Severity.INFO
            else:
                s_ = Severity.parse(sev["alert"])
            head = clean(a.header or rt.EFFECTS.get(a.effect, "service alert"), 80)
            # the entity id stays the same while the agency edits the text, so an ack holds; hashed (untrusted text)
            ident = f"id|{a.entity_id}" if a.entity_id else f"{head}|{a.description}|{sorted(a.routes)}"
            key = "alert/" + hashlib.sha1(ident.encode()).hexdigest()[:12]
            if key in seen:
                continue
            seen.add(key)
            names = ",".join(st["routes"].get(r, r) for r in (hit_routes or a.routes)[:6])
            out.append(Item(key, head, s_, clean(a.description, 140) or rt.EFFECTS.get(a.effect, ""),
                            labels={"kind": "alert", "routes": names, "effect": rt.EFFECTS.get(a.effect, "")}))
        out.sort(key=lambda i: -int(i.severity))
        return out[:MAX_ALERT_ITEMS]

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return (f"connected; {snap.facts['departures']} departures at {len(ctx.config.get('stops') or [])} stops, "
                f"{snap.facts['alerts']} alerts")


# ---- widgets ---------------------------------------------------------------------------------------------------

BOARD_COLUMNS = (
    Column("STOP", 6, 2, "l", 16),
    Column("ROUTE", 5, 8, "l", 8),
    Column("TO", 6, 5),
    Column("MIN", 4, 9, "r"),
    Column("DELAY", 6, 3, "r"),
)


def _minutes(it: Item, now: float) -> str:
    if it.labels.get("cancelled"):
        return "CANC"
    t = it.labels.get("time")
    if not t:
        return "-"
    m = int((float(t) - now) // 60)
    return "now" if m <= 0 else str(m)


def _delay(it: Item) -> str:
    d = it.labels.get("delay")
    if not d or it.labels.get("cancelled"):
        return ""
    m = int(round(int(d) / 60))
    return "on time" if m == 0 else f"{m:+d} min"


class BoardWidget(PixelBoard):
    """Departure board: stop (when several), route, destination, minutes, delay. Options: ``max`` (rows), ``stop`` (one stop),
    ``pixels``. On a graphics display whose client shows pixel boxes it is a picture (``plugins/_transit_board.py``)."""

    size_hints = SizeHints((32, 5), (60, 12), None, "both")
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"},
        "stop": {"type": "string", "title": "Only this stop_id"},
        "stops": {"type": "array", "items": {"type": "string"}, "title": "Only these stop_ids"},
        "hour_format": {"enum": ["24h", "12h"], "default": "24h", "title": "Hours (picture)"},
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.stop = str(o.get("stop") or "")
        self.stops = (self.stop,) if self.stop else tuple(str(s) for s in o.get("stops") or ())
        self.init_pixels(o)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        deps = [i for i in view.items if i.labels.get("kind") in ("departure", "cancellation")]
        if self.stops:
            deps = [i for i in deps if i.labels.get("stop") in self.stops]
        if not deps:
            notice(canvas, view, "no departures")
            return
        deps.sort(key=lambda i: (int(i.labels.get("order", "999")), not i.labels.get("time"), float(i.labels.get("time") or 0)))
        multi = len({i.labels.get("stop") for i in deps}) > 1
        rows = []
        for it in deps[: self.max] if self.max else deps:
            fg = SEV_FG.get(it.severity, C_GREY) if it.severity >= Severity.WARN else C_WHITE
            mins = _minutes(it, view.now)
            late = bool(it.labels.get("delay")) and int(it.labels["delay"]) >= 300
            rows.append((Cell(it.labels.get("stop_name", "") if multi else "", C_DIM),
                         Cell(it.labels.get("route", ""), C_WHITE, True),
                         Cell(it.labels.get("dest", ""), C_WHITE),
                         Cell(mins, C_RED if mins == "CANC" else fg, True),
                         Cell(_delay(it), SEV_FG[Severity.WARN] if late else C_GREY)))
        draw_table(canvas, BOARD_COLUMNS, rows)


ALERT_COLUMNS = (
    Column("SEV", 4, 10),
    Column("ROUTES", 6, 3, "l", 14),
    Column("ALERT", 10, 9),
)


class AlertsWidget:
    """Service alerts that affect your stops and routes, worst first. Options: ``max`` (rows)."""

    size_hints = SizeHints((32, 5), (80, 10), None, "both")
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        alerts = sorted((i for i in view.items if i.labels.get("kind") == "alert"), key=lambda i: (-int(i.severity), i.title))
        if not alerts:
            notice(canvas, view, "no service alerts" if view.items else "no data")
            return
        rows = []
        for it in alerts[: self.max] if self.max else alerts:
            fg = SEV_FG.get(it.severity, C_GREY)
            text = it.title + (f": {it.detail}" if it.detail and it.detail != it.title else "")
            rows.append((Cell(SEV_WORD[it.severity], fg, True), Cell(it.labels.get("routes", ""), C_WHITE),
                         Cell(text, C_GREY)))
        draw_table(canvas, ALERT_COLUMNS, rows)


TransitPlugin.widgets = {"board": BoardWidget, "alerts": AlertsWidget}
