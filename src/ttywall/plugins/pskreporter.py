"""pskreporter plugin: digital-mode reception reports for a shack wall (docs/plugins/pskreporter.md).

Read-only, receive-only: one ``GET`` of PSK Reporter's public retrieval API (``<url>/query``,
https://pskreporter.info/pskdev.html) with ``callsign=``, which answers both directions at once: who heard the station
and whom it heard. Nothing is uploaded, logged in or transmitted. **The callsign is sent to that service**, nothing
else about the station: the locator stays here and only serves to compute distance and bearing to the others.

PSK Reporter asks clients to retrieve no more often than once every five minutes. This plugin asks far less often:
once in 15 minutes per callsign, at least 6 minutes between any two requests to one server, and an hour of silence
after HTTP 429 or 503. The callsign never appears in an error, a log line or a published value.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from typing import Any, AsyncIterator, Callable, Mapping
from xml.parsers import expat

import aiohttp

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_WHITE, C_YELLOW, Cell, LocationError,
                                     distance_bearing, draw_table, fmt_age, locator_to_position, notice,
                                     parse_location, read_capped)

MAX_BYTES = 8_000_000
ASK_REPORTS = 1000          # asked of the service (rptlimit), which may send more
MAX_REPORTS = 25_000        # the most read from one answer: about what fits in MAX_BYTES, in no assumed order
MAX_SPOTS = 150             # newest spot items published
MIN_QUERY = 900.0           # seconds between two requests for one callsign (the service asks for 300 or more)
MIN_GAP = 360.0             # seconds between any two requests to one server, whatever the callsign
BLOCKED_FOR = 3600.0        # seconds of silence after HTTP 429 or 503
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
CONTACT = "https://github.com/mzac/ttywall"  # appcontact: the project, never anyone's address
CALL_RE = re.compile(r"(?=.*[0-9])(?=.*[A-Z])[A-Z0-9/]{3,15}")  # the configured callsign
OTHER_RE = re.compile(r"[A-Z0-9][A-Z0-9/.\-]{1,19}")            # callsigns (and listener names) in an answer
MODE_RE = re.compile(r"[A-Z0-9\-]{1,10}")
BANDS = (  # name, low Hz, high Hz (the widest of the IARU regions)
    ("2200m", 135_700, 137_800), ("630m", 472_000, 479_000), ("160m", 1_800_000, 2_000_000),
    ("80m", 3_500_000, 4_000_000), ("60m", 5_250_000, 5_450_000), ("40m", 7_000_000, 7_300_000),
    ("30m", 10_100_000, 10_150_000), ("20m", 14_000_000, 14_350_000), ("17m", 18_068_000, 18_168_000),
    ("15m", 21_000_000, 21_450_000), ("12m", 24_890_000, 24_990_000), ("10m", 28_000_000, 29_700_000),
    ("6m", 50_000_000, 54_000_000), ("4m", 70_000_000, 70_500_000), ("2m", 144_000_000, 148_000_000),
    ("70cm", 420_000_000, 450_000_000), ("23cm", 1_240_000_000, 1_300_000_000),
)
BAND_ORDER = {name: n for n, (name, _, _) in enumerate(BANDS)}
FIELDS = ("senderCallsign", "senderLocator", "receiverCallsign", "receiverLocator", "frequency", "flowStartSeconds",
          "mode", "sNR")  # all that is kept of a report
BY, RX = "heard_by", "heard"  # who hears the station / whom the station hears


def band_of(hz: float) -> str:
    return next((name for name, lo, hi in BANDS if lo <= hz <= hi), "other")


def base_call(call: str) -> str:
    """The callsign without prefix or suffix parts: ``VE0/N0CALL/P`` -> ``N0CALL``."""
    parts = call.upper().split("/")  # a suffix such as MOBILE can be longer than the call, but has no digit
    return max(parts, key=lambda p: (any(c.isdigit() for c in p) and any(c.isalpha() for c in p), len(p)))


def parse_callsign(text: str) -> str:
    """The configured callsign in upper case. The message never quotes the value."""
    call = text.strip().upper()
    if not CALL_RE.fullmatch(call):
        raise ValueError("the callsign secret is not a callsign (letters, digits and '/', 3 to 15 characters)")
    return call


def parse_own_location(text: str) -> tuple[float, float]:
    try:
        return parse_location(text)
    except LocationError:
        raise ValueError("the locator secret must be a grid square of 4, 6 or 8 characters (or 'lat,lon')") from None


def parse_reports(raw: bytes) -> list[dict[str, str]]:
    """The ``receptionReport`` attributes of an answer. A document with a DOCTYPE or entity declaration is refused;
    anything that is not a ``receptionReports`` document raises ``ValueError``."""
    reports: list[dict[str, str]] = []
    root: list[str] = []

    def refuse(*_: Any) -> None:
        raise ValueError("unexpected answer from PSK Reporter (a document with declarations)")

    def start(name: str, attrs: dict[str, str]) -> None:
        if not root:
            root.append(name)
        elif name == "receptionReport" and len(reports) < MAX_REPORTS:
            reports.append({k: attrs[k] for k in FIELDS if k in attrs})

    p = expat.ParserCreate()
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    p.StartDoctypeDeclHandler = refuse
    p.EntityDeclHandler = refuse
    p.ExternalEntityRefHandler = refuse
    p.StartElementHandler = start
    try:
        p.Parse(raw, True)
    except expat.ExpatError:
        raise ValueError("unexpected answer from PSK Reporter") from None
    if root != ["receptionReports"]:
        raise ValueError("unexpected answer from PSK Reporter")
    return reports


def _number(v: str | None, lo: float, hi: float) -> float | None:
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and lo <= f <= hi else None


def spots_of(reports: list[dict[str, str]], call: str, here: tuple[float, float] | None, now: float,
             window: float) -> list[dict[str, Any]]:
    """The newest report per (direction, other station, band) within ``window`` seconds, newest first."""
    mine = base_call(call)
    best: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in reports:
        sender, receiver = r.get("senderCallsign", "").upper(), r.get("receiverCallsign", "").upper()
        if base_call(sender) == mine:
            direction, other, locator = BY, receiver, r.get("receiverLocator", "")
        elif base_call(receiver) == mine:
            direction, other, locator = RX, sender, r.get("senderLocator", "")
        else:
            continue
        at = _number(r.get("flowStartSeconds"), 0, now + 3600)
        hz = _number(r.get("frequency"), 1, 3e11)
        if not OTHER_RE.fullmatch(other) or base_call(other) == mine or at is None or hz is None or now - at > window:
            continue
        band = band_of(hz)
        key = (direction, other, band)
        if key in best and best[key]["at"] >= at:
            continue
        mode = r.get("mode", "").upper()
        snr = _number(r.get("sNR"), -100, 100)
        spot: dict[str, Any] = {"direction": direction, "call": other, "band": band, "at": at,
                                "mode": mode if MODE_RE.fullmatch(mode) else "", "snr": snr, "km": None, "deg": None}
        if here is not None:
            try:  # their locator may be longer than 8 characters, or nonsense
                there = locator_to_position(locator.strip()[:8])
            except LocationError:
                pass
            else:
                km, deg = distance_bearing(*here, *there)
                spot["km"], spot["deg"] = round(km), round(deg) % 360
        best[key] = spot
    return sorted(best.values(), key=lambda s: (-s["at"], s["call"], s["band"], s["direction"]))


def snapshot_of(spots: list[dict[str, Any]], window_minutes: int, credit: str | None = None) -> Snapshot:
    facts: dict[str, Any] = {"window_minutes": window_minutes, "reports": len(spots),
                             "credit": credit or CREDIT, "credit_required": True}     # #805
    for d in (BY, RX):
        facts[d] = len({s["call"] for s in spots if s["direction"] == d})
    bands: dict[str, list[dict[str, Any]]] = {}
    for s in spots:
        bands.setdefault(s["band"], []).append(s)
    facts["bands"] = len(bands)
    items: list[Item] = []
    for band in sorted(bands, key=lambda b: BAND_ORDER.get(b, len(BANDS))):
        counts = {d: len({s["call"] for s in bands[band] if s["direction"] == d}) for d in (BY, RX)}
        far = max((s["km"] for s in bands[band] if s["km"] is not None), default=None)
        for d in (BY, RX):
            facts[f"{d}_{band}"] = counts[d]
        items.append(Item(f"band/{band}", band, Severity.OK,
                          f"{counts[BY]} hear you, you hear {counts[RX]}" + (f", to {far} km" if far is not None else ""),
                          labels={"kind": "band", "band": band, BY: str(counts[BY]), RX: str(counts[RX]),
                                  "km": "" if far is None else str(far)}))
    for d, suffix in ((BY, ""), (RX, "_heard")):
        located = [s for s in spots if s["direction"] == d and s["km"] is not None]
        if located:
            far_spot = max(located, key=lambda s: s["km"])
            facts[f"farthest_km{suffix}"], facts[f"farthest_call{suffix}"] = far_spot["km"], far_spot["call"]
    if facts[BY]:
        facts["best_band"] = max(bands, key=lambda b: (facts[f"{BY}_{b}"], -BAND_ORDER.get(b, len(BANDS))))
    for s in spots[:MAX_SPOTS]:
        words = ["hears you" if s["direction"] == BY else "you hear", f"{s['band']} {s['mode']}".strip()]
        if s["snr"] is not None:
            words.append(f"{s['snr']:g} dB")
        if s["km"] is not None:
            words.append(f"{s['km']} km at {s['deg']} deg")
        items.append(Item(f"spot/{s['direction']}/{s['band']}/{s['call'].replace('/', '_')}", s["call"], Severity.OK,
                          ", ".join(words),
                          labels={"kind": "spot", "direction": s["direction"], "call": s["call"], "band": s["band"],
                                  "mode": s["mode"], "snr": "" if s["snr"] is None else f"{s['snr']:g}",
                                  "km": "" if s["km"] is None else str(s["km"]),
                                  "deg": "" if s["deg"] is None else str(s["deg"]), "at": str(int(s["at"]))}))
    return Snapshot(items=tuple(items), facts=facts)


class Gate:
    """When a server may be asked again, and the last answer per callsign (memory only). One per process, so the
    Test button, a second source and a restarted source all count against the same limits."""

    def __init__(self, min_query: float = MIN_QUERY, min_gap: float = MIN_GAP) -> None:
        self.min_query, self.min_gap = min_query, min_gap
        self.server: dict[str, float] = {}
        self.query: dict[tuple[str, str], float] = {}
        self.cache: dict[tuple[str, str], tuple[float, list[dict[str, str]]]] = {}

    def wait(self, url: str, call: str, now: float) -> float:
        return max(0.0, self.server.get(url, 0.0) - now, self.query.get((url, call), 0.0) - now)

    def asked(self, url: str, call: str, now: float) -> None:
        self.server[url] = max(self.server.get(url, 0.0), now + self.min_gap)
        self.query[url, call] = now + self.min_query

    def answer(self, url: str, call: str, now: float) -> list[dict[str, str]] | None:
        got = self.cache.get((url, call))
        return got[1] if got and 0 <= now - got[0] < self.min_query else None


class PskReporterPlugin(Plugin):
    api = 1
    name = "pskreporter"
    title = "Digital-mode spots (PSK Reporter)"
    category = "space"
    summary = "Who hears your station and whom it hears (FT8 and other digital modes), from PSK Reporter."
    keywords = ("ham", "amateur radio", "psk reporter", "pskreporter", "ft8", "ft4", "js8", "spots", "reception reports",
                "propagation", "digital modes")
    default_interval = MIN_QUERY
    secrets = {"callsign": "Your callsign (required; write-only, sent to PSK Reporter in the query)",
               "locator": "Your grid square (locator, such as JJ00aa) or 'lat,lon', for distance and bearing to the "
                          "others (optional; write-only, never sent anywhere)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "window": {"type": "integer", "minimum": 15, "maximum": 360, "default": 60, "title": "Minutes of reports",
                       "description": "Reports older than this are not shown or counted", "x-ttywall": {"order": 1}},
            "url": {"type": "string", "format": "uri", "default": "https://retrieve.pskreporter.info",
                    "title": "Retrieval URL", "description": "Change only for a mirror or a test server",
                    "x-ttywall": {"order": 2, "advanced": True}},
        },
    }

    GATE = Gate()
    # what a subclass for another reporting service replaces (plugins/wspr.py), with ``_request`` and ``_parse``
    SERVICE = "PSK Reporter"
    DEFAULT_URL = "https://retrieve.pskreporter.info"
    PATH = "/query"

    def __init__(self, now: Callable[[], float] = time.time, gate: Gate | None = None) -> None:
        self._now = now
        self._gate = gate if gate is not None else self.GATE

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        if name == "callsign":
            parse_callsign(text)
        elif name == "locator":
            parse_own_location(text)

    def _settings(self, ctx: Context) -> tuple[str, str, tuple[float, float] | None, int]:
        call = parse_callsign(ctx.secret("callsign", required=True) or "")
        locator = (ctx.secret("locator") or "").strip()
        here = parse_own_location(locator) if locator else None
        url = str(ctx.config.get("url") or self.DEFAULT_URL).rstrip("/") + self.PATH
        return url, call, here, int(ctx.config.get("window") or 60)

    def _restore(self, ctx: Context, url: str, call: str) -> None:
        """A restart of ttywall keeps the pause (only the time of the next allowed request is saved)."""
        state = ctx.load_state()
        until = state.get("next") if isinstance(state, dict) else None
        if isinstance(until, (int, float)) and not isinstance(until, bool):
            until = min(float(until), self._now() + BLOCKED_FOR)
            self._gate.query[url, call] = max(self._gate.query.get((url, call), 0.0), until)

    async def _fetch(self, ctx: Context, url: str, call: str) -> list[dict[str, str]]:
        now = self._now()
        self._restore(ctx, url, call)
        wait = self._gate.wait(url, call, now)
        if wait > 1.0:  # a second of slack for the timer of a 15 minute interval
            cached = self._gate.answer(url, call, now)
            if cached is None:
                raise ConnectionError(f"waiting {math.ceil(wait / 60)} min before {self.SERVICE} may be asked again")
            return cached
        self._gate.asked(url, call, now)
        ctx.save_state({"next": now + self._gate.min_query})
        params, accept = self._request(call, int(ctx.config.get("window") or 60), now)
        try:
            async with ctx.http().get(url, params=params, allow_redirects=False,
                                      headers={"Accept": accept, "User-Agent": USER_AGENT}) as r:
                if r.status in (429, 503):
                    self._gate.server[url] = now + BLOCKED_FOR
                    ctx.save_state({"next": now + BLOCKED_FOR})
                if r.status != 200:
                    raise ConnectionError(f"{self.SERVICE} answered HTTP {r.status}")
                raw = await read_capped(r, MAX_BYTES, f"the {self.SERVICE} answer")
        except (aiohttp.ClientError, TimeoutError) as e:  # its text can quote the URL, and so the callsign
            raise ConnectionError(f"{self.SERVICE} request failed ({type(e).__name__})") from None
        reports = await asyncio.to_thread(self._parse, raw)  # megabytes for a busy station
        self._gate.cache[url, call] = (now, reports)
        return reports

    def _request(self, call: str, window: int, now: float) -> tuple[dict[str, str], str]:
        """The query parameters and the ``Accept`` type of the one ``GET``."""
        return {"callsign": call, "flowStartSeconds": str(-60 * window), "rronly": "1", "rptlimit": str(ASK_REPORTS),
                "appcontact": CONTACT}, "application/xml"

    _parse = staticmethod(parse_reports)

    async def poll(self, ctx: Context) -> Snapshot:
        url, call, here, window = self._settings(ctx)
        reports = await self._fetch(ctx, url, call)
        return snapshot_of(spots_of(reports, call, here, self._now(), window * 60.0), window)

    async def collect(self, ctx: Context) -> AsyncIterator[Snapshot]:
        while True:
            url, call, _, _ = self._settings(ctx)
            self._restore(ctx, url, call)
            now = self._now()
            wait = self._gate.wait(url, call, now)
            if wait > 1.0 and self._gate.answer(url, call, now) is None:
                await asyncio.sleep(wait)  # nothing to show yet: stay "pending" instead of failing
                continue
            yield await self.poll(ctx)
            await asyncio.sleep(ctx.interval)

    async def test(self, ctx: Context) -> str:
        url, call, here, _ = self._settings(ctx)
        now = self._now()
        self._restore(ctx, url, call)
        wait = self._gate.wait(url, call, now)
        if wait > 1.0 and self._gate.answer(url, call, now) is None:
            return (f"not asked: {self.SERVICE} may be asked again in {math.ceil(wait / 60)} min; "
                    "the settings are readable")
        snap = await self.poll(ctx)
        where = "" if here else "; no locator, so no distances"
        return f"connected; {snap.facts[BY]} hear you, you hear {snap.facts[RX]}{where}"


# ---- widgets ---------------------------------------------------------------------------------------------------

CREDIT = "PSK Reporter"
MILES = 0.621371


def _distance(km: str, units: str) -> str:
    if not km:
        return "-"
    return f"{round(int(km) * MILES)} mi" if units == "mi" else f"{km} km"


def _table(canvas: Canvas, columns: tuple[Column, ...], rows: list[Any], credit: str) -> None:
    """The table with the credit on the last row, which a full table does not push out (from 6 rows on)."""
    if canvas.h < 6:
        draw_table(canvas, columns, rows)
        return
    draw_table(canvas.sub(0, 0, canvas.w, canvas.h - 1), columns, rows)
    canvas.text_ellipsis(0, canvas.h - 1, credit, canvas.w, C_DIM)


UNITS_OPTION = {"enum": ["km", "mi"], "default": "km", "title": "Distance unit"}

SPOT_COLUMNS = (Column("", 2, 9), Column("CALL", 8, 10), Column("BAND", 4, 8), Column("MODE", 4, 3),
                Column("SNR", 3, 2, "r"), Column("DIST", 7, 6, "r"), Column("BRG", 3, 4, "r"),
                Column("AGE", 3, 5, "r"))


class SpotsWidget:
    """The newest reception reports: ``TX`` your signal was heard there, ``RX`` you heard them. Options: ``direction``,
    ``max``, ``units``."""

    size_hints = SizeHints((40, 8), (72, 20), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "direction": {"enum": ["both", BY, RX], "default": "both", "title": "Direction",
                      "description": "heard_by: who hears you; heard: whom you hear"},
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"},
        "units": UNITS_OPTION}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.direction = o.get("direction") or "both"
        self.max = int(o["max"]) if o.get("max") else None
        self.units = o.get("units") or "km"

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        spots = [i for i in view.items if i.labels.get("kind") == "spot"
                 and self.direction in ("both", i.labels.get("direction"))]
        spots.sort(key=lambda i: (-int(i.labels.get("at", "0")), i.title))
        if self.max:
            spots = spots[: self.max]
        if not spots:
            notice(canvas, view, "no reports" if "reports" in view.facts else "no data")
            return
        rows = []
        for i in spots:
            d = i.labels
            by = d.get("direction") == BY
            rows.append((Cell("TX" if by else "RX", C_GREEN if by else C_CYAN, True), Cell(i.title, C_WHITE),
                         Cell(d.get("band", ""), C_YELLOW), d.get("mode") or "-", d.get("snr") or "-",
                         _distance(d.get("km", ""), self.units), d.get("deg") or "-",
                         Cell(fmt_age(view.now - int(d.get("at", "0"))), C_GREY)))
        _table(canvas, SPOT_COLUMNS, rows, str(view.facts.get("credit") or CREDIT))


BAND_COLUMNS = (Column("BAND", 5, 9), Column("HEAR YOU", 8, 8, "r"), Column("YOU HEAR", 8, 7, "r"),
                Column("FARTHEST", 8, 3, "r"))


class BandsWidget:
    """Per band: how many stations hear the station, how many it hears, the farthest of them. Options: ``units``."""

    size_hints = SizeHints((32, 8), (48, 14), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {"units": UNITS_OPTION}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.units = (options or {}).get("units") or "km"

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        bands = [i for i in view.items if i.labels.get("kind") == "band"]
        if not bands:
            notice(canvas, view, "no reports" if "reports" in view.facts else "no data")
            return
        bands.sort(key=lambda i: BAND_ORDER.get(i.title, len(BANDS)))
        rows = [(Cell(i.title, C_YELLOW), Cell(i.labels.get(BY, "0"), C_GREEN, True), Cell(i.labels.get(RX, "0"), C_CYAN),
                 _distance(i.labels.get("km", ""), self.units)) for i in bands]
        _table(canvas, BAND_COLUMNS, rows, str(view.facts.get("credit") or CREDIT))


PskReporterPlugin.widgets = {"spots": SpotsWidget, "bands": BandsWidget}
