"""rivers plugin: level and flow of your river gauges (docs/plugins/rivers.md, #810).

Read-only, ``GET`` only. Four providers behind one row model (``plugins/_rivers.py``): the Environment Agency
(England), PEGELONLINE (German federal waterways), the Water Survey of Canada and the U.S. Geological Survey.
Information from public gauges, shown with their age: not a flood warning. Official warnings are not read.
"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from datetime import datetime
from typing import Any, Callable, Mapping

import aiohttp

import ttywall.plugins._rivers as R
from ttywall.plugin_api import (Canvas, Context, Item, Plugin, Series, Severity, SizeHints, Snapshot, SourceView,
                                TermProfile)
from ttywall.plugins._common import (C_BLUE, C_CYAN, C_DIM, C_GREY, C_WHITE, PoliteFetch, ProblemsWidget, draw_big,
                                     fmt_age, notice, zone as zoneinfo)

PROVIDERS = ("ea", "pegelonline", "wsc", "usgs")
UNITS = {"m": (1.0, 2), "cm": (100.0, 0), "ft": (3.280839895, 2)}
MAX_STATIONS = 12
DAYS = 7                       # of history kept
META_EVERY = 86400.0
OLD_AFTER = 180                # minutes
STEADY = 0.005                 # metres per hour
NOT_A_WARNING = "Information only, not a flood warning"
CREDITS = {
    "ea": ("this uses Environment Agency flood and river level data from the real-time data API (Beta)",
           "OGL-UK-3.0", True),
    "pegelonline": ("PEGELONLINE, WSV", "DL-DE Zero 2.0", False),
    "wsc": ("Data Source: Environment and Climate Change Canada", "ECCC End-use Licence", True),
    "usgs": ("U.S. Geological Survey (provisional data, subject to revision)", "public domain", True),
}
ID_HELP = {"ea": "the station reference, such as 1234TH", "pegelonline": "the station's name or number",
           "wsc": "the station number, such as 00AA001",
           "usgs": "the monitoring location number, 8 to 15 digits, such as 00000000"}
ID_RE = {"ea": r"[A-Za-z0-9_.-]{1,30}", "pegelonline": r"[^/\\?#]{1,64}", "wsc": r"[0-9]{2}[A-Za-z]{2}[0-9]{3}",
         "usgs": R.USGS_ID}
ERRORS = (ValueError, OSError, TimeoutError, aiohttp.ClientError, KeyError, TypeError, IndexError, AttributeError)


def key_of(name: str, sid: str, taken: set[str]) -> str:
    """The word for a gauge in item keys, facts and series: its name in small letters, never twice."""
    plain = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:24] \
        or "g" + hashlib.sha1(sid.encode()).hexdigest()[:8]
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    taken.add(key)
    return key


def nearest(points: list[tuple[float, float]], t: float, within: float) -> tuple[float, float] | None:
    best = min(points, key=lambda p: abs(p[0] - t), default=None)
    return best if best is not None and abs(best[0] - t) <= within else None


def rate_of(points: list[tuple[float, float]]) -> float | None:
    """Change per hour over the last hour of readings; None when there is no reading 45 minutes to 3 hours before."""
    if len(points) < 2:
        return None
    t, v = points[-1]
    then = nearest([p for p in points if 2700 <= t - p[0] <= 3 * 3600], t - 3600, 2 * 3600)
    return None if then is None else (v - then[1]) * 3600 / (t - then[0])


def trend_of(rate_m: float | None) -> str | None:
    if rate_m is None:
        return None
    return "steady" if abs(rate_m) < STEADY else "rising" if rate_m > 0 else "falling"


def fmt_level(v: float, unit: str) -> str:
    v = round(v, UNITS.get(unit, UNITS["m"])[1]) + 0.0          # never "-0.00"
    return f"{v:.{UNITS.get(unit, UNITS['m'])[1]}f}".replace("-", "−")


def fmt_change(v: float, unit: str) -> str:
    """A change of a level: centimetres for metres and centimetres, feet for feet."""
    if unit == "ft":
        n, word = round(v, 2), "ft"
        text = f"{abs(n):.2f}"
    else:
        n, word = round(v * (1 if unit == "cm" else 100)), "cm"
        text = f"{abs(n)}"
    sign = "+" if n > 0 else "−" if n < 0 else ""
    return f"{sign}{text} {word}"


def fmt_flow(v: float) -> str:
    return f"{v:.0f}" if abs(v) >= 20 else f"{v:.1f}" if abs(v) >= 1 else f"{v:.2f}"


class RiversPlugin(Plugin):
    api = 1
    name = "rivers"
    title = "Rivers"
    category = "weather"
    summary = "How high your river is, rising or falling: public gauges in England, Germany, Canada and the USA."
    keywords = ("river", "water level", "flow", "gauge", "flood", "paddling", "fishing", "environment agency",
                "pegel", "hydrometric", "usgs")
    secrets = {"api_key": "Only for provider usgs, optional: an API key for a higher hourly limit "
                          "(api.waterdata.usgs.gov/signup)"}
    default_interval = 900.0
    page_scenes = ("rivers",)
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "provider": {"type": "string", "enum": list(PROVIDERS), "default": "ea", "title": "Provider",
                         "description": "ea: Environment Agency (England). pegelonline: German federal waterways. "
                                        "wsc: Water Survey of Canada. usgs: U.S. Geological Survey (USA)",
                         "x-ttywall": {"order": 1}},
            "stations": {
                "type": "array", "maxItems": MAX_STATIONS, "title": "Gauges",
                "description": "One row each, in river order. Every column but the station is optional; levels are "
                               "in the unit below. To find a station, fill 'Find a station' and press Test",
                "items": {"type": "object", "additionalProperties": False, "required": ["id"], "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 64, "title": "Station"},
                    "name": {"type": "string", "maxLength": 40, "title": "Your name"},
                    "typical_low": {"type": "number", "title": "Typical low"},
                    "typical_high": {"type": "number", "title": "Typical high"},
                    "mark": {"type": "number", "title": "Your mark"},
                    "mark_name": {"type": "string", "maxLength": 30, "title": "Mark means"},
                    "warn_above": {"type": "number", "title": "Warn above"},
                    "crit_above": {"type": "number", "title": "Critical above"},
                    "warn_below": {"type": "number", "title": "Warn below"},
                    "stale_after": {"type": "integer", "minimum": 15, "maximum": 20160,
                                    "title": "Warn when older (minutes)"}}},
                "x-ttywall": {"order": 2}},
            "search": {"type": "string", "maxLength": 40, "title": "Find a station",
                       "description": "A river or town name (usgs: or a station number): Test lists the matching "
                                      "stations and their numbers",
                       "x-ttywall": {"order": 3}},
            "unit": {"type": "string", "enum": list(UNITS), "default": "m", "title": "Level unit",
                     "x-ttywall": {"order": 4}},
            "old_after": {"type": "integer", "minimum": 15, "maximum": 20160, "default": OLD_AFTER,
                          "title": "Reading is old after", "description": "An older reading is shown grey with its "
                                                                          "time, never as the level now",
                          "x-ttywall": {"order": 5, "unit": "minutes"}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "For the times shown. Empty: the server's", "x-ttywall": {"order": 6}},
            "url": {"type": "string", "format": "uri", "title": "Service URL",
                    "description": "Only for a mirror of your own or a test server",
                    "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._polite = PoliteFetch(per_hour=300, max_bytes=4_000_000)
        self._meta: dict[str, tuple[float, R.Station]] = {}
        self._levels: dict[str, dict[float, float]] = {}
        self._flows: dict[str, dict[float, float]] = {}

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        provider = str(options.get("provider") or "ea")
        seen = set()
        for i, row in enumerate(options.get("stations") or []):
            sid = str(row.get("id") or "").strip()
            sid = sid.upper() if provider == "wsc" else sid        # asked for in capitals
            if provider == "usgs" and re.fullmatch(ID_RE[provider], sid):
                sid = R.usgs_number(sid)
            if provider in ID_RE and (not re.fullmatch(ID_RE[provider], sid) or not sid.strip(".")):
                return ["stations", i, "id"], f"a {provider} station is {ID_HELP[provider]}"
            if sid in seen:
                return ["stations", i, "id"], "this station is listed twice"
            seen.add(sid)
            low, high = row.get("typical_low"), row.get("typical_high")
            if (low is None) != (high is None):
                return ["stations", i, "typical_low" if low is None else "typical_high"], \
                    "give both typical values or none"
            if low is not None and not high > low:
                return ["stations", i, "typical_high"], "the typical high is above the typical low"
        return None

    # ---- requests ---------------------------------------------------------------------------------------------

    @staticmethod
    def _provider(ctx: Context) -> str:
        p = str(ctx.config.get("provider") or "ea")
        if p not in PROVIDERS:
            raise ValueError("unknown provider")
        return p

    def _base(self, ctx: Context, provider: str) -> str:
        return str(ctx.config.get("url") or R.URLS[provider]).rstrip("/")

    async def _station(self, ctx: Context, provider: str, sid: str) -> R.Station:
        now = self._now()
        have = self._meta.get(sid)
        if have and now - have[0] < META_EVERY:
            return have[1]
        fetch = {"ea": R.ea_station, "pegelonline": R.peg_station, "wsc": R.wsc_station,
                 "usgs": R.usgs_station}[provider]
        try:
            st = await fetch(ctx, self._polite, self._base(ctx, provider), sid)
        except ERRORS:
            if have:                       # yesterday's description still holds
                return have[1]
            raise
        if have and have[1].level_id != st.level_id:     # another sensor, maybe with another zero: never one curve
            self._levels.pop(sid, None)
        self._meta[sid] = (now, st)
        return st

    async def _read(self, ctx: Context, provider: str, sid: str) -> R.Station:
        """Brings the kept readings of one station up to date."""
        now = self._now()
        st = await self._station(ctx, provider, sid)
        base = self._base(ctx, provider)
        levels, flows = self._levels.setdefault(sid, {}), self._flows.setdefault(sid, {})
        start = now - DAYS * 86400
        since = max(start, max(levels) - 3 * 3600) if levels else start
        recent = max(start, max(flows) - 3 * 3600) if flows else now - 86400
        if provider == "ea":
            levels.update(await R.ea_readings(ctx, self._polite, base, st.level_id, since))
            if st.flow_id:
                try:
                    flows.update(await R.ea_readings(ctx, self._polite, base, st.flow_id, recent))
                except ERRORS:
                    pass                   # the level is the point: flow is extra
        elif provider == "pegelonline":
            factor = 1.0 if st.datum else 0.01
            levels.update(await R.peg_readings(ctx, self._polite, base, sid, "W", since, factor))
            if st.flow_id:
                try:
                    flows.update(await R.peg_readings(ctx, self._polite, base, sid, "Q", recent, 1.0))
                except ERRORS:
                    pass
        else:
            if provider == "usgs":
                got, q = await R.usgs_readings(ctx, self._polite, base, sid, st, since)
            else:
                got, q = await R.wsc_readings(ctx, self._polite, base, sid, since)
            levels.update(got)
            flows.update(q)
        if not levels and st.latest:       # nothing in the window: the last one the station names, shown as old
            levels.update(st.latest)
        for table in (levels, flows):
            for t in [t for t in table if t > now + 900]:        # a clock that runs ahead
                del table[t]
            newest = max(table, default=0.0)                    # kept however old: it is shown as old
            for t in [t for t in table if t < start and t != newest]:
                del table[t]
        return st

    # ---- publishing -------------------------------------------------------------------------------------------

    def _gauge(self, ctx: Context, row: Mapping[str, Any], st: R.Station | None, error: str, key: str,
               provider: str) -> tuple[dict[str, Any], tuple[tuple[float, float], ...]]:
        sid = str(row.get("id")).strip()
        unit = str(ctx.config.get("unit") or "m")
        scale, digits = UNITS[unit]
        conv = lambda m: None if m is None else round(m * scale, digits)  # noqa: E731
        raw = sorted(self._levels.get(sid, {}).items())
        points: list[tuple[float, float]] = []
        for t, v in raw:                   # a quarter of an hour apart is enough for a week
            if points and int(t // 900) == int(points[-1][0] // 900):
                points[-1] = (t, v)
            else:
                points.append((t, v))
        limit = int(row.get("stale_after") or ctx.config.get("old_after") or OLD_AFTER) * 60
        g: dict[str, Any] = {"key": key, "id": sid, "name": str(row.get("name") or "").strip()
                             or (st.name if st else sid), "river": st.river if st else "", "old_after": limit,
                             "datum": bool(st and st.datum), "error": error, "level": None, "at": None}
        low, high, by = row.get("typical_low"), row.get("typical_high"), "yours"
        if low is None and st and st.typical_low is not None:
            low, high, by = conv(st.typical_low), conv(st.typical_high), R.NAMES[provider]
        if low is not None and high > low:          # a very narrow range can round to one value
            g.update(typical_low=low, typical_high=high, typical_by=by)
        marks = []
        if row.get("mark") is not None:
            marks.append({"level": row["mark"], "name": R.text(row.get("mark_name"), 30) or "your mark",
                          "provider": False})
        if st:
            marks += [{"level": conv(m), "name": n, "provider": True} for m, n in st.marks]
            if st.record is not None:
                g.update(record=conv(st.record), record_year=st.record_year)
        g["marks"] = marks
        if not raw:
            return g, ()
        at, value = raw[-1]
        g.update(level=conv(value), at=int(at))
        rate = rate_of(points)
        if rate is not None:
            g.update(rate=round(rate * scale, 3), trend=trend_of(rate))
        day = nearest(points, at - 86400, 5400)
        if day:
            g["change_24h"] = round((value - day[1]) * scale, 3)
        low_at, low_v = min(raw, key=lambda p: (p[1], -p[0]))
        if at - raw[0][0] > 2 * 86400:
            g.update(week_low=conv(low_v), week_low_at=int(low_at))
        flows = self._flows.get(sid) or {}
        if flows:
            t = max(flows)
            if self._now() - t <= limit:
                g.update(flow=round(flows[t], 2), flow_at=int(t))
        return g, tuple((t, round(v * scale, 3)) for t, v in points)

    def _items(self, row: Mapping[str, Any], g: Mapping[str, Any], unit: str, now: float) -> list[Item]:
        level, at = g.get("level"), g.get("at")
        old = at is None or now - at > g["old_after"]
        found: tuple[Severity, str] | None = None
        if level is not None:
            when = f" (reading {fmt_age(now - at)} old)" if old else ""
            for option, sev, word, above in (("crit_above", Severity.CRIT, "critical", True),
                                             ("warn_above", Severity.WARN, "warning", True),
                                             ("warn_below", Severity.WARN, "low", False)):
                mark = row.get(option)
                if mark is None or not (level > mark if above else level < mark):
                    continue
                found = sev, (f"level {fmt_level(level, unit)} {unit} is {'above' if above else 'below'} your "
                              f"{word} mark {fmt_level(mark, unit)} {unit}{when}")
                break
        out = [Item(f"level/{g['key']}", g["name"], found[0], found[1])] if found else []
        if row.get("stale_after") and old:
            age = "no reading" if at is None else f"no reading for {fmt_age(now - at)}"
            out.append(Item(f"stale/{g['key']}", g["name"], Severity.WARN, age))
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        provider = self._provider(ctx)
        rows = [r for r in ctx.config.get("stations") or [] if str(r.get("id") or "").strip()]
        if not rows:
            raise ValueError("no station is set: list your gauges under 'stations' ('Find a station' and Test)")
        unit = str(ctx.config.get("unit") or "m")
        if unit not in UNITS:
            raise ValueError("unknown unit")
        read: list[tuple[Mapping[str, Any], R.Station | None, str]] = []
        failures: list[Exception] = []
        for row in rows[:MAX_STATIONS]:
            sid = str(row["id"]).strip()
            try:
                read.append((row, await self._read(ctx, provider, sid), ""))
            except ERRORS as e:
                failures.append(e)
                known = self._meta.get(sid)
                missing = getattr(e, "status", 0) == 404
                read.append((row, known[1] if known else None,
                             "no such station" if missing else "could not be read"))
        if len(failures) == len(read):
            raise failures[0]
        now = self._now()
        gauges, series, items, taken = [], [], [], set()
        for row, st, error in read:
            name = str(row.get("name") or "").strip() or (st.name if st else str(row["id"]))
            g, points = self._gauge(ctx, row, st, error, key_of(name, str(row["id"]), taken), provider)
            gauges.append(g)
            if points:
                series.append(Series(f"level.{g['key']}", unit, points))
            items += self._items(row, g, unit, now)
        credit, licence, required = CREDITS[provider]
        facts: dict[str, Any] = {"provider": provider, "unit": unit, "tz": str(ctx.config.get("timezone") or ""),
                                 "gauges": gauges, "count": len(gauges), "credit": credit, "licence": licence,
                                 "credit_required": required}
        for g in gauges:        # for value widgets: only what is current, so an old level never looks like now
            if g["at"] is None or now - g["at"] > g["old_after"]:
                continue
            for fact in ("level", "rate", "flow"):
                if g.get(fact) is not None:
                    facts[f"{fact}_{g['key']}"] = g[fact]
        return Snapshot(items=tuple(items), facts=facts, series=tuple(series))

    async def test(self, ctx: Context) -> str:
        provider = self._provider(ctx)
        words = " ".join(str(ctx.config.get("search") or "").split())
        if words:
            base = self._base(ctx, provider)
            if provider == "usgs":
                found = await R.usgs_search(ctx, self._polite, base, words, self._now())
            else:
                search = {"ea": R.ea_search, "pegelonline": R.peg_search, "wsc": R.wsc_search}[provider]
                found = await search(ctx, self._polite, base, words)
            if not found:
                return f"no station found for '{words}'"
            return "stations: " + "; ".join(
                f"{sid} = {name}" + (f" ({river})" if river else "") for sid, name, river in found)
        snap = await self.poll(ctx)
        parts = [f"{g['name']} " + (f"{fmt_level(g['level'], g_unit)} {g_unit}" if g["level"] is not None
                                    else g["error"] or "no reading")
                 for g in snap.facts["gauges"] for g_unit in (snap.facts["unit"],)]
        return "connected; " + ", ".join(parts)


# ---- widgets -------------------------------------------------------------------------------------------------------

def _old(view: SourceView, g: Mapping[str, Any]) -> bool:
    return view.status.state.value != "fresh" or g.get("at") is None or view.now - g["at"] > g["old_after"]


def _arrow(g: Mapping[str, Any], canvas: Canvas) -> str:
    up, down, level = ("↑", "↓", "→") if canvas.glyphs.arrows else ("^", "v", "=")
    return {"rising": up, "falling": down, "steady": level}.get(str(g.get("trend")), " ")


def _age(view: SourceView, g: Mapping[str, Any]) -> str:
    return "-" if g.get("at") is None else fmt_age(view.now - g["at"])


def typical_sentence(g: Mapping[str, Any]) -> str:
    level, low, high = g.get("level"), g.get("typical_low"), g.get("typical_high")
    if level is None or low is None:
        return ""
    return "above the typical range" if level > high else "below the typical range" if level < low \
        else "within the typical range"


def _range_bar(canvas: Canvas, x: int, y: int, w: int, g: Mapping[str, Any], old: bool) -> None:
    """``----====O==----``: the typical range inside a scale half a range wider on each side, and the level."""
    low, high, level = g.get("typical_low"), g.get("typical_high"), g.get("level")
    if w < 5 or low is None or level is None or not high > low:
        return
    a, b = low - (high - low) / 2, high + (high - low) / 2
    at = lambda v: max(0, min(w - 1, int((v - a) / (b - a) * (w - 1) + 0.5)))  # noqa: E731
    first, last = at(low), at(high)
    for i in range(w):
        inside = first <= i <= last
        canvas.text(x + i, y, "=" if inside else "-", C_BLUE if inside and not old else C_DIM)
    canvas.text(x + at(level), y, "O", C_GREY if old else C_WHITE, bold=True)


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (60, 16), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.options = dict(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.facts.get("gauges"):
            notice(canvas, view, "waiting for data" if view.status.state.value == "fresh" else "no data")
            return
        self.draw(view, canvas)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        raise NotImplementedError


class LevelsWidget(_Widget):
    """One row per gauge: name, level, arrow and change per hour, age of the reading, where it is in the typical
    range."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        unit = str(f.get("unit") or "m")
        gauges = list(f["gauges"])
        room = canvas.h - 1
        foot = room > min(len(gauges), 4)
        room -= 1 if foot else 0
        shown = gauges if len(gauges) <= room else gauges[:max(0, room - 1)]
        levels = [f"{fmt_level(g['level'], unit)} {unit}" if g.get("level") is not None else "-" for g in shown]
        rates = [f"{_arrow(g, canvas)} {fmt_change(g['rate'], unit)}/h"
                 if g.get("rate") is not None and not _old(view, g) else
                 ("old reading" if g.get("at") is not None else g.get("error") or "no reading")
                 if _old(view, g) else "" for g in shown]
        ages = [_age(view, g) for g in shown]
        lw = max([5, *map(len, levels)])
        rw = min(max([9, *map(len, rates)]), 14)
        aw = max([3, *map(len, ages)])
        nw = max(6, min(max([6, *(len(g["name"]) for g in shown)]), canvas.w - lw - rw - aw - 3))
        bar = canvas.w - nw - lw - rw - aw - 4
        double = bar < 8 and room >= 2 * len(gauges)
        canvas.text_ellipsis(0, 0, "GAUGE", nw, C_DIM)
        canvas.text_ellipsis(nw + 1 + lw - 5, 0, "LEVEL", 5, C_DIM)
        canvas.text_ellipsis(nw + lw + 2, 0, "PER HOUR", rw, C_DIM)
        canvas.text_ellipsis(nw + lw + rw + 3, 0, "AGE", aw, C_DIM)
        if bar >= 8:
            canvas.text_ellipsis(canvas.w - bar, 0, "TYPICAL RANGE", bar, C_DIM)
        y = 1
        for g, level, rate, age in zip(shown, levels, rates, ages):
            old = _old(view, g)
            canvas.text_ellipsis(0, y, g["name"], nw, C_GREY if old else C_WHITE, bold=not old)
            canvas.text_ellipsis(nw + 1 + lw - len(level), y, level, len(level), C_GREY if old else C_WHITE)
            canvas.text_ellipsis(nw + lw + 2, y, rate, rw, C_DIM if old else C_CYAN)
            canvas.text_ellipsis(nw + lw + rw + 3, y, age, aw, C_WHITE if old else C_DIM)
            if bar >= 8:
                _range_bar(canvas, canvas.w - bar, y, bar, g, old)
            y += 1
            if double:
                _range_bar(canvas, 2, y, min(40, canvas.w - 2), g, old)
                y += 1
        if len(shown) < len(gauges) and y < canvas.h:
            canvas.text_ellipsis(0, y, f"+{len(gauges) - len(shown)} more", canvas.w, C_DIM)
        if foot:
            canvas.text_ellipsis(0, canvas.h - 1, NOT_A_WARNING, canvas.w, C_DIM)


class GaugeWidget(_Widget):
    """One gauge large, with its trend, flow and the last three days. Option ``gauge``: its name or station (the first
    one without it)."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "gauge": {"type": "string", "maxLength": 64, "title": "Gauge (name or station; empty: the first)"}}}
    size_hints = SizeHints((40, 8), (60, 20), None, "both")

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        unit = str(f.get("unit") or "m")
        g = pick(f["gauges"], str(self.options.get("gauge") or ""))
        canvas.text_ellipsis(0, 0, g["name"] + (f"  {g['river']}" if g.get("river") else ""), canvas.w, C_WHITE,
                             bold=True)
        if g.get("level") is None:
            canvas.text_ellipsis(0, 2, g.get("error") or "no reading", canvas.w, C_GREY)
            return
        old = _old(view, g)
        lines: list[tuple[str, int]] = []
        if old:
            when = datetime.fromtimestamp(g["at"], zoneinfo(f.get("tz") or view.tz))
            lines.append((f"old reading of {when:%a %H:%M} ({_age(view, g)} ago)", C_WHITE))
        else:
            rate = f"  {fmt_change(g['rate'], unit)} per hour" if g.get("rate") is not None else ""
            word = str(g.get("trend") or "").upper()
            lines.append((f"{_arrow(g, canvas)} {word}{rate}".strip(), C_CYAN))
            extra = typical_sentence(g)
            flow = f"flow {fmt_flow(g['flow'])} m3/s" if g.get("flow") is not None else ""
            lines.append(("  ".join(x for x in (extra, flow, f"{_age(view, g)} ago") if x), C_GREY))
        foot = canvas.h >= 8
        spark = view.series.get(f"level.{g['key']}")
        chart = min(6, canvas.h - 1 - 3 - len(lines) - (1 if foot else 0))
        big = canvas.h - 1 - len(lines) - (1 if foot else 0) - (chart if spark and chart >= 2 else 0)
        text = fmt_level(g["level"], unit).replace("−", "-")
        colour = C_GREY if old else C_WHITE
        drawn = draw_big(canvas, 0, 1, text, colour, canvas.w - 4, big, max_scale=8) if big >= 3 else None
        if drawn:
            canvas.text_ellipsis(drawn[0] + 1, drawn[1], unit, 3, colour)
            y = 1 + drawn[1]
        else:
            canvas.text_ellipsis(0, 1, f"{text} {unit}", canvas.w, colour, bold=True)
            y = 2
        for text, fg in lines:
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, text, canvas.w, fg)
            y += 1
        rows = canvas.h - y - (1 if foot else 0)
        if spark and rows >= 1:
            _spark(canvas, y, min(6, rows), spark.points, view.now, old)
        if foot:
            canvas.text_ellipsis(0, canvas.h - 1, NOT_A_WARNING, canvas.w, C_DIM)


def pick(gauges: list, wanted: str) -> Mapping[str, Any]:
    w = wanted.strip().lower()
    return next((g for g in gauges if w and w in (g["name"].lower(), g["id"].lower(), g["key"])), gauges[0])


def _spark(canvas: Canvas, y: int, rows: int, points: Any, now: float, old: bool) -> None:
    """The last three days as columns, scaled between their lowest and highest."""
    label = "3 days "
    width = canvas.w - len(label)
    start = now - 3 * 86400
    columns: list[float | None] = [None] * max(0, width)
    for t, v in points:
        if start <= t <= now and width > 0:
            columns[min(width - 1, int((t - start) / (now - start) * width))] = v
    have = [v for v in columns if v is not None]
    if not have:
        return
    lo, span = min(have), max(max(have) - min(have), 0.01)
    levels = canvas.glyphs.spark
    canvas.text_ellipsis(0, y + rows - 1, label, len(label), C_DIM)
    for x, v in enumerate(columns):
        if v is None:
            continue
        eighths = (0.1 + 0.9 * (v - lo) / span) * rows * len(levels)
        for r in range(rows):
            fill = eighths - r * len(levels)
            if r and fill <= 0:
                continue
            glyph = levels[max(0, min(len(levels) - 1, int(fill + 0.5) - 1))]
            canvas.text(len(label) + x, y + rows - 1 - r, glyph, C_DIM if old else C_BLUE)


RiversPlugin.widgets = {"levels": LevelsWidget, "gauge": GaugeWidget, "problems": ProblemsWidget}
