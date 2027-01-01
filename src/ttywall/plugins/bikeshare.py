"""bikeshare plugin: bikes and free docks at your stations of a docked bike share system, from its public GBFS 2.x or
3.x feed (docs/plugins/bikeshare.md, #821).

Read-only, ``GET`` only, the feed's ``ttl`` is honoured. The place for walking distances is the write-only secret
``location``: it is used only for the calculation, and only rounded distances leave the plugin. Which stations you
follow is not put into logs.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
from typing import Any, Callable, Mapping

import ttywall.plugins._gbfs as G
from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot,
                                SourceView, TermProfile)
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREY, C_WHITE, C_YELLOW, Cell, MeterCell, PoliteError,
                                     PoliteFetch, distance_bearing, draw_table, notice, parse_location, private_url)
from ttywall.render import bikesharemodel as M

MAX_STATIONS = 8
WARN = ("none", "empty", "full", "both")
STATIC_TTL, STATUS_TTL = (3600, 86400), (30, 3600)     # the least and the most a file is kept, in seconds
FEED_OLD = 900                                         # a status file older than this is not current
HISTORY = 7200
SINCE_KEPT = 900                                       # "empty since" survives a restart shorter than this
WALK = 80.0                                            # metres per minute
HEADER = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]{1,60}):[ \t]*([^\r\n]{1,1000})")


def key_of(name: str, sid: str, taken: set[str]) -> str:
    """The word for a station in item keys and facts: its name in small letters, never twice."""
    plain = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:24] or "s" + hashlib.sha1(sid.encode()).hexdigest()[:8]
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    taken.add(key)
    return key


def parse_headers(value: str | None) -> dict[str, str]:
    """``Name: value``, one per line. The error never quotes the secret."""
    out: dict[str, str] = {}
    for line in str(value or "").splitlines():
        if not line.strip():
            continue
        m = HEADER.fullmatch(line.strip())
        if not m:
            raise ValueError("the headers secret must be lines of 'Name: value'")
        out[m.group(1)] = m.group(2).strip()
    return out


def walk_of(here: tuple[float, float], there: tuple[float, float]) -> tuple[int, int]:
    """``(metres rounded to 10, minutes)`` in a straight line."""
    metres = int(round(distance_bearing(*here, *there)[0] * 100)) * 10
    return metres, max(1, math.ceil(metres / WALK))


def mark_of(st: Mapping[str, Any], low: int) -> str:
    """What is wrong at a station for a person who wants a bike or a dock; "" when nothing is."""
    if not st["installed"] or not (st["renting"] or st["returning"]):
        return "closed"
    bikes, docks = st["bikes"], st["docks"]
    if not st["renting"]:
        return "no_rentals"
    if bikes == 0:
        return "empty"
    if not st["returning"]:
        return "no_returns"
    if docks == 0:
        return "full"
    if bikes is not None and bikes <= low:
        return "few_bikes"
    if docks is not None and docks <= low:
        return "few_docks"
    return ""


def trend_of(history: list[tuple[int, int]], now: float, bikes: int | None) -> list[int] | None:
    """``[change, since epoch]``: bikes now against the last full hour that is a quarter of an hour or more ago."""
    if bikes is None:
        return None
    at = int((now - 900) // 3600 * 3600)
    then = min(history, key=lambda p: abs(p[0] - at), default=None)
    if then is None or abs(then[0] - at) > 600 or abs(bikes - then[1]) < 2:
        return None
    return [bikes - then[1], at]


class StationsWidget:
    """One row per station: name, bikes, e-bikes, free docks, a bar of how full it is."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (70, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view, view.now)
        if not m.rows:
            notice(canvas, view, m.reason)
            return
        head = f"{m.system or 'Bike share'}"
        word = m.old or M.clock(m.updated, M.zone(view.tz), "24h")
        canvas.text_ellipsis(0, 0, head, max(0, canvas.w - len(word) - 1), C_WHITE, bold=True)
        canvas.text_ellipsis(max(0, canvas.w - len(word)), 0, word, canvas.w, C_YELLOW if m.old else C_DIM)
        electric = any(r.ebikes is not None for r in m.rows)
        walk = any(r.walk_min is not None for r in m.rows)
        cols = [Column("STATION", 10, 10, max_width=28), Column("BIKES", 5, 9, "r")]
        if electric:
            cols.append(Column("E", 2, 6, "r"))
        cols += [Column("DOCKS", 5, 8, "r"), Column("", 9, 3), Column("", 8, 7)]
        if walk:
            cols.append(Column("WALK", 6, 2, "r"))
        rows = []
        for r in m.rows:
            old = m.old or r.silent
            show = not m.old

            def num(v: int | None, fg: int = C_WHITE) -> Cell:
                return Cell("-" if v is None or not show else str(v), C_GREY if old else fg)

            word = r.word
            row: list[Any] = [Cell(r.name, C_WHITE), num(r.bikes, C_YELLOW if r.mark in ("empty", "few_bikes") else C_WHITE)]
            if electric:
                row.append(num(r.ebikes, C_CYAN))
            total = (r.bikes or 0) + (r.docks or 0)
            row.append(num(r.docks, C_YELLOW if r.mark in ("full", "few_docks") else C_WHITE))
            row.append(MeterCell("", C_CYAN, fraction=r.bikes / total, width=8)
                       if show and r.bikes is not None and r.docks is not None and total else "")
            row.append(Cell(word, C_YELLOW if r.mark and r.mark != "closed" else C_GREY))
            if walk:
                row.append(Cell("" if r.walk_min is None else f"{r.walk_min} min", C_DIM))
            rows.append(row)
        draw_table(canvas.sub(0, 1, canvas.w, canvas.h - 1), cols, rows, hide_empty=False, gap=1)


class BikesharePlugin(Plugin):
    api = 1
    name = "bikeshare"
    title = "Bike share"
    category = "transport"
    summary = "Bikes and free docks at your stations, from a bike share system's public GBFS feed."
    keywords = ("gbfs", "bicycle", "bike share", "docks", "station", "ebike", "velo", "cycle hire", "micromobility")
    page_scenes = ("bikeshare",)
    default_interval = 60.0
    secrets = {"headers": "For the few feeds that need a key: lines of 'Name: value', sent only to the feed's own host",
               "location": "Where the screen is, as 'lat,lon' in decimal degrees, for walking distances (write-only; "
                           "only rounded distances are shown)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["feed"],
        "properties": {
            "feed": {"type": "string", "format": "uri", "title": "Feed address",
                     "description": "The system's gbfs.json. The operator's own terms of use apply",
                     "x-ttywall": {"order": 1}},
            "stations": {
                "type": "array", "maxItems": MAX_STATIONS, "title": "Stations",
                "description": "To find a station id, fill 'Find a station' and press Test. With the location secret "
                               "they are shown nearest first, else in this order",
                "items": {"type": "object", "additionalProperties": False, "required": ["id"], "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 128, "title": "Station id"},
                    "name": {"type": "string", "maxLength": 40, "title": "Your name"},
                    "warn": {"type": "string", "enum": list(WARN), "default": "none", "title": "Warn when"}}},
                "x-ttywall": {"order": 2}},
            "search": {"type": "string", "maxLength": 40, "title": "Find a station",
                       "description": "A part of a name: Test lists the matching stations and their ids",
                       "x-ttywall": {"order": 3}},
            "low": {"type": "integer", "minimum": 0, "maximum": 20, "default": 0, "title": "Mark at or below",
                    "description": "Marks a station with this many bikes or docks or fewer. 0: only empty and full",
                    "x-ttywall": {"order": 4}},
            "language": {"type": "string", "pattern": "^[a-z]{2,3}(-[A-Za-z]{2,8})?$", "title": "Language",
                         "description": "For names, when the feed has more than one", "x-ttywall": {"order": 5}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._polite = PoliteFetch(per_hour=180, max_bytes=8_000_000, entries=5)
        self._cache: dict[str, tuple[float, Any]] = {}          # file -> (good until, parsed)
        self._history: dict[str, list[tuple[int, int]]] = {}
        self._since: dict[str, tuple[str, int]] = {}
        self._seen: dict[str, tuple[str, int]] = {}             # station -> (mark, time of the poll)
        self._saved: Any = None

    @classmethod
    def check_config(cls, opts: Mapping[str, Any]) -> Any:
        if opts.get("feed") and not G.web_url(opts["feed"]):
            return ("feed",), "an http or https address"
        seen = set()
        for i, row in enumerate(opts.get("stations") or []):
            if row.get("id") in seen:
                return ("stations", i, "id"), "this station is listed twice"
            seen.add(row.get("id"))
        return None

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, url: str, what: str) -> Any:
        headers = parse_headers(ctx.secret("headers"))
        if headers and G.origin(url) != G.origin(str(ctx.config["feed"])):
            headers = {}                        # a key is for the feed's own host only
        try:
            with private_url(what):
                body = await self._polite.get(ctx.http(), url, headers={"Accept": "application/json", **headers},
                                              what=what, redirects=not headers)
        except PoliteError as e:
            if e.status in (401, 403):
                raise AuthError(f"{what} answered {e.status}") from None
            raise
        try:
            doc = json.loads(body)
        except (ValueError, RecursionError):
            raise ValueError(f"{what}: the answer is not JSON") from None
        if not isinstance(doc, Mapping):
            raise ValueError(f"{what}: not a GBFS file")
        return doc

    async def _file(self, ctx: Context, name: str, url: str, parse: Callable[[Any], Any],
                    bounds: tuple[int, int] = STATIC_TTL) -> Any:
        """The parsed file, asked for again only when its ``ttl`` has passed (within ``bounds``)."""
        now = self._now()
        hit = self._cache.get(name)
        if hit and now < hit[0]:
            return hit[1]
        doc = await self._get(ctx, url, name)
        value = parse(doc)
        self._cache[name] = (now + min(bounds[1], max(bounds[0], G.ttl(doc))), value)
        return value

    async def _system(self, ctx: Context) -> tuple[dict[str, str], dict[str, Any], Any, Any]:
        """``(feeds, station information, credit, electric type ids)``."""
        lang = str(ctx.config.get("language") or "")
        files = await self._file(ctx, "gbfs", str(ctx.config["feed"]), lambda d: G.feeds(d, lang))
        info = await self._file(ctx, "station_information", files["station_information"],
                                lambda d: G.information(d, lang))
        who = {"system": "", "credit": "", "licence": "", "licence_url": "", "credit_required": False}
        if "system_information" in files:
            who = await self._file(ctx, "system_information", files["system_information"], lambda d: G.credit(d, lang))
        electric = None
        if "vehicle_types" in files:
            electric = await self._file(ctx, "vehicle_types", files["vehicle_types"], G.electric_types)
        return files, info, who, electric

    async def _status(self, ctx: Context, url: str) -> tuple[dict[str, Mapping[str, Any]], int | None]:
        wanted = {str(r["id"]) for r in ctx.config.get("stations") or []}

        def parse(doc: Any) -> tuple[dict[str, Mapping[str, Any]], int | None]:
            rows = {G.ident(r["station_id"]): r for r in G.stations_of(doc, "station_status")}
            return {k: v for k, v in rows.items() if k in wanted}, G.stamp(doc.get("last_updated"))

        return await self._file(ctx, "station_status", url, parse, STATUS_TTL)

    # ---- what changed over time -------------------------------------------------------------------------------

    def _load(self, ctx: Context, now: float) -> None:
        if self._saved is not None:
            return
        self._saved = ctx.load_state() or {}
        try:
            if now - self._saved["t"] <= SINCE_KEPT:
                for h, (mark, since) in self._saved["marks"].items():
                    self._seen[h] = (mark, int(self._saved["t"]))
                    if since:
                        self._since[h] = (mark, int(since))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

    def _since_of(self, h: str, mark: str, reported: int | None, now: int) -> int | None:
        """When the station became empty or full; None when that was not seen."""
        before = self._seen.get(h)
        self._seen[h] = (mark, now)
        if mark not in ("empty", "full"):
            self._since.pop(h, None)
            return None
        if before is not None and before[0] != mark:
            at = reported if reported is not None and before[1] < reported <= now else now
            self._since[h] = (mark, at)
        have = self._since.get(h)
        return have[1] if have and have[0] == mark else None

    def _save(self, ctx: Context, now: int) -> None:
        marks = {h: [m, self._since[h][1] if h in self._since else 0] for h, (m, _t) in self._seen.items()}
        old = self._saved if isinstance(self._saved, dict) else {}
        if marks != old.get("marks") or now - (old.get("t") or 0) >= 300:
            self._saved = {"t": now, "marks": marks}
            ctx.save_state(self._saved)

    # ---- the snapshot -----------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        wanted = ctx.config.get("stations") or []
        if not wanted:
            raise ValueError("add your stations (fill 'Find a station' and press Test for the ids)")
        secret = ctx.secret("location")
        here = parse_location(secret) if secret else None
        files, info, who, electric = await self._system(ctx)
        rows, updated = await self._status(ctx, files["station_status"])
        now = int(self._now())
        if updated is None:
            raise ValueError("station_status: no last_updated")
        if now - updated > FEED_OLD:
            raise ValueError(f"station_status has not been updated for {(now - updated) // 60} minutes")
        if not any(str(r["id"]) in info or str(r["id"]) in rows for r in wanted):
            raise ValueError("none of your stations is in the feed: check the station ids")
        self._load(ctx, now)
        low = int(ctx.config.get("low") or 0)
        out: list[dict[str, Any]] = []
        items: list[Item] = []
        facts: dict[str, Any] = {}
        taken: set[str] = set()
        for row in wanted:
            sid = str(row["id"])
            h = hashlib.sha1(sid.encode()).hexdigest()[:10]
            station = info.get(sid, {})
            name = G.text(row.get("name")) or station.get("name") or sid[:40]
            key = key_of(name, sid, taken)
            entry: dict[str, Any] = {"key": key, "name": name, "bikes": None, "ebikes": None, "docks": None,
                                     "broken": 0, "mark": "missing", "reported": None, "since": None, "trend": None,
                                     "metres": None, "walk_min": None}
            if here is not None and station.get("at"):
                entry["metres"], entry["walk_min"] = walk_of(here, station["at"])
            if sid in rows:
                st = G.status(rows[sid], electric)
                silent = st["reported"] is not None and now - st["reported"] > M.SILENT
                entry.update({k: st[k] for k in ("bikes", "ebikes", "docks", "broken", "reported")})
                entry["mark"] = mark_of(st, low)
                if not silent:
                    entry["since"] = self._since_of(h, entry["mark"], st["reported"], now)
                    if st["bikes"] is not None:
                        hist = [p for p in self._history.get(h, []) if now - p[0] < HISTORY]
                        entry["trend"] = trend_of(hist, now, st["bikes"])
                        if not hist or now - hist[-1][0] >= 120:
                            hist.append((now, st["bikes"]))
                        self._history[h] = hist
                    warn = str(row.get("warn") or "none")
                    for mark, words in (("empty", "no bikes"), ("full", "no free dock")):
                        if entry["mark"] == mark and warn in (mark, "both"):
                            items.append(Item(f"{ctx.id}/station/{key}", f"{name}: {words}", Severity.WARN))
                for fact, value in (("bikes", st["bikes"]), ("ebikes", st["ebikes"]), ("docks", st["docks"])):
                    if value is not None and not silent:
                        facts[f"{fact}_{key}"] = value
            out.append(entry)
        if here is not None:
            out.sort(key=lambda e: (e["metres"] is None, e["metres"] or 0))
        self._save(ctx, now)
        facts.update(who)
        facts.update(stations=out, updated=updated)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        files, info, who, _electric = await self._system(ctx)
        parts = [f"{who['system'] or 'GBFS'}: {len(info)} stations, licence {who['licence'] or 'not stated'}"]
        if who["licence_url"]:
            parts.append(f"the operator's terms apply: {who['licence_url']}")
        search = str(ctx.config.get("search") or "").strip().lower()
        if search:
            hits = [f"{sid} = {s['name']}" for sid, s in info.items() if search in s["name"].lower()]
            parts.append("; ".join(hits[:12]) + (f"; +{len(hits) - 12} more" if len(hits) > 12 else "")
                         if hits else "no station matches")
        wanted = ctx.config.get("stations") or []
        if wanted:
            rows, _updated = await self._status(ctx, files["station_status"])
            parts.append(f"{sum(str(r['id']) in rows for r in wanted)} of {len(wanted)} of your stations report")
        return ". ".join(parts)


BikesharePlugin.widgets = {"stations": StationsWidget}
