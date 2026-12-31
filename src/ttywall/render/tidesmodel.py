"""What the tide and surf page shows (#786), read from a ``tides`` source and its optional companions (``marine``, a
weather source): used by the graphics page and the ``tides.board`` pixel box (``render/gfx/tides.py``). Everything is in
the page's units and already worded; hashable, so a part of the picture is drawn again only when its values change.
Nothing here holds a position. Pure: no Pillow, no I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import ttywall.core.astro as astro
import ttywall.core.shore as sh
import ttywall.plugins._tides as td
from ttywall.core.credit import credit_of
from ttywall.core.state import SourceState
from ttywall.plugins.weather import compass

DISCLAIMER = "Predictions only. Not for navigation or safety decisions."
OLD_AFTER = 6 * 3600.0          # a companion this long without data is no longer shown
FETCHED_OLD = 36 * 3600.0
BUOY_OLD = 3600.0               # a buoy reading older than this is greyed with its time
SLACK = 600                     # within 10 minutes of the event: "high water" / "low water"
CHART_BEFORE = 6                # hours of the picture left of "now"
WEEK_POINTS = 48                # samples of a day's small curve
TEMP_UNIT = {"c": "°C", "f": "°F"}
WIND = {"kn": (1 / 1.852, "kn"), "kmh": (1.0, "km/h"), "mph": (1 / 1.609344, "mph"), "ms": (1 / 3.6, "m/s")}
TO_KMH = {"kmh": 1.0, "mph": 1.609344, "kn": 1.852, "ms": 3.6}


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def zone(name: str) -> ZoneInfo:
    return td.zone(name)


def clock(t: float, tz: str, hf: str) -> str:
    d = datetime.fromtimestamp(t + 30, zone(tz))      # to the nearest minute
    if hf != "12h":
        return f"{d:%H:%M}"
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def countdown(seconds: float) -> str:
    m = max(0, int(round(seconds / 60)))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d}"


def height_text(h: float | None, unit: str) -> str:
    """One decimal; feet of 10 and more without."""
    if h is None:
        return "-"
    if unit == "ft" and abs(h) >= 9.95:
        return f"{h:.0f}"
    return td.height_text(h)


def convert(h: float | None, src: str, dst: str) -> float | None:
    if h is None or src == dst:
        return h
    return h * td.FEET if dst == "ft" else h / td.FEET


@dataclass(frozen=True)
class Sun:
    """One civil day: instants or None; ``sky`` is what the sun does at noon (day, twilight, night)."""
    date: str
    first: float | None
    rise: float | None
    sset: float | None
    last: float | None
    moonrise: float | None
    moonset: float | None
    sky: str


@dataclass(frozen=True)
class Table:
    """The tide table in the page's unit (the same for hours: built once per answer of the source)."""
    events: tuple[tuple[float, str, float], ...]
    t0: float
    step: float
    heights: tuple[float | None, ...]
    lo: float
    hi: float
    sun: tuple[Sun, ...]

    def height_at(self, t: float) -> float | None:
        return td.height_at(t, {"t0": self.t0, "step": self.step, "heights": self.heights}, self.events)

    def sun_of(self, day: date) -> Sun | None:
        """The day's sun; past the days of the source the nearest one shifted by whole days (a few minutes off)."""
        if not self.sun:
            return None
        best = min(self.sun, key=lambda s: abs((date.fromisoformat(s.date) - day).days))
        n = (day - date.fromisoformat(best.date)).days
        if not n:
            return best

        def move(v: float | None) -> float | None:
            return None if v is None else v + n * 86400

        return Sun(day.isoformat(), move(best.first), move(best.rise), move(best.sset), move(best.last), None, None,
                   best.sky)


@dataclass(frozen=True)
class Hero:
    word: str                    # RISING, FALLING, HIGH WATER, LOW WATER
    arrow: int                   # 1 up, -1 down, 0 level
    height_now: str
    next_word: str               # "High tide in"
    countdown: str
    at: str
    height: str
    then: str
    then_height: str


@dataclass(frozen=True)
class Surf:
    """Swell and wind. ``reason``: why there is no swell; ``stale``: "as of" time of an old marine answer."""
    swell: str = "-"
    period: str = "-"
    from_word: str = ""
    swell_from: float | None = None
    reason: str = ""
    stale: str = ""
    source: str = ""
    second: str = ""
    has_marine: bool = False
    has_weather: bool = False
    wind: str = "-"
    wind_unit: str = "kn"
    gust: str = ""
    wind_from: float | None = None
    wind_reason: str = ""
    wind_stale: str = ""
    word: str = ""               # OFFSHORE, CROSS-SHORE, ... ("" without a beach direction)
    facing: int | None = None
    level: str = "ok"
    badge: str = ""


@dataclass(frozen=True)
class Water:
    temp: str
    unit: str
    line: str
    stale: str = ""
    note: str = ""
    air: str = ""
    level: str = "ok"


@dataclass(frozen=True)
class Day:
    """The daylight card: clock strings and fractions of the local day (bar)."""
    rise: str = "-"
    sset: str = "-"
    first: str = "-"
    last: str = "-"
    twilight: tuple[float, float] | None = None
    day: tuple[float, float] | None = None
    now: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class Moon:
    lit: int
    waxing: bool
    name: str
    next_line: str
    tides: str
    strong: bool
    rises: str
    sets: str


@dataclass(frozen=True)
class WeekDay:
    label: str
    today: bool
    lit: float
    waxing: bool
    curve: tuple[float | None, ...]        # heights, ``WEEK_POINTS`` + 1 samples of the day
    daylight: tuple[float, float] | None
    value: str
    unit: str
    note: str


@dataclass(frozen=True)
class Model:
    now: float
    tz: str
    hour_format: str
    unit: str
    title: str
    info: str
    name: str
    live: bool
    estimate: bool
    strip: str
    pills: tuple[tuple[str, str], ...]
    table: Table | None
    hero: Hero | None
    reason: str                            # why there is no tide data
    hours: int
    surf: Surf | None
    water: Water | None
    day: Day
    moon: Moon
    week: tuple[WeekDay, ...]
    credits: tuple[str, ...]
    notice: str                            # the CHS licence notice, in full


# ---- the tide source ------------------------------------------------------------------------------------------


@lru_cache(maxsize=8)
def _table(events: tuple, t0: float, step: float, heights: tuple, sun: tuple, src: str, unit: str) -> Table:
    ev = tuple((t, k, convert(h, src, unit)) for t, k, h in events)
    hs = tuple(convert(h, src, unit) for h in heights)
    known = [h for h in hs if h is not None] + [e[2] for e in ev]
    lo, hi = (min(known), max(known)) if known else (0.0, 1.0)
    return Table(ev, t0, step, hs, lo, hi, tuple(Sun(*row) for row in sun))


def table_of(facts: Mapping[str, Any], unit: str) -> Table | None:
    """The tide table of a ``tides`` source's facts, or None."""
    try:
        events = tuple((float(e["t"]), str(e["type"]), float(e["height"])) for e in facts["events"])
        curve = facts.get("curve") or {}
        heights = tuple(_num(h) for h in curve.get("heights") or ())
        sun = tuple((str(r["date"]), _num(r.get("first_light")), _num(r.get("sunrise")), _num(r.get("sunset")),
                     _num(r.get("last_light")), _num(r.get("moonrise")), _num(r.get("moonset")),
                     str(r.get("sky") or "")) for r in facts.get("sun") or ())
        for row in sun:
            date.fromisoformat(row[0])
        src = "ft" if facts.get("unit") == "ft" else "m"
        return _table(events, float(curve.get("t0") or 0), float(curve.get("step") or 0), heights, sun, src, unit or src)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _fresh(view: Any) -> bool:
    return view is not None and view.status.state is SourceState.FRESH


def _old(view: Any, now: float, tz: str, hf: str, what: str) -> tuple[str, str]:
    """``(reason the values are gone, "as of" time)`` of a companion source."""
    if view is None:
        return "source not found", ""
    if not view.facts:
        return view.status.last_error or "waiting for data", ""
    if _fresh(view):
        return "", ""
    last = view.status.last_ok
    if last is None or now - last > OLD_AFTER:
        return view.status.last_error or f"no new {what} data", ""
    return "", clock(last, tz, hf)


# ---- the companions -------------------------------------------------------------------------------------------


def _surf(o: Mapping[str, Any], marine: Any, weather: Any, now: float, tz: str, hf: str, unit: str) -> Surf | None:
    if not (o.get("marine") or o.get("weather")):
        return None
    kw: dict[str, Any] = {"has_marine": bool(o.get("marine")), "has_weather": bool(o.get("weather"))}
    facing = o.get("beach_facing")
    if facing is None and marine is not None:
        f = _num(marine.facts.get("beach_facing"))
        facing = None if f is None else int(f) % 360
    kw["facing"] = facing
    if o.get("marine"):
        reason, stale = _old(marine, now, tz, hf, "marine")
        f = {} if reason else marine.facts
        if f.get("no_data"):
            reason, f = "no marine data for this place", {}
        prefix = "swell" if _num(f.get("swell_height")) is not None else "wave"
        height = convert(_num(f.get(f"{prefix}_height")), "m", unit)
        period, direction = _num(f.get(f"{prefix}_period")), _num(f.get(f"{prefix}_direction"))
        if not reason and height is None:
            reason = "no wave height for this place"
        second = convert(_num(f.get("swell2_height")), "m", unit)
        buoy = f.get(f"{prefix}_from") == "buoy"
        kw.update(swell=height_text(height, unit), period="-" if period is None else f"{period:.0f} s",
                  from_word="" if direction is None else f"from {compass(direction)}", swell_from=direction,
                  reason=reason, stale=stale, source=("buoy" if buoy else "model · open water") if f else "",
                  second="" if not second else (f"{height_text(second, unit)} {unit} "
                                                 f"{'' if _num(f.get('swell2_period')) is None else format(f['swell2_period'], '.0f') + ' s '}"
                                                 f"{compass(_num(f.get('swell2_direction'))) or ''}").strip())
    wind_unit = o.get("wind_unit") or "kn"
    kw["wind_unit"] = WIND[wind_unit][1]
    if o.get("weather"):
        reason, stale = _old(weather, now, tz, hf, "weather")
        f = {} if reason else weather.facts
        src = str(f.get("wind_unit") or "km/h").replace("/", "")

        def speed(v: Any) -> str:
            n = _num(v)
            return "" if n is None else f"{n * TO_KMH.get(src, 1.0) * WIND[wind_unit][0]:.0f}"

        direction = _num(f.get("wind_dir"))
        wind = speed(f.get("wind"))
        if not reason and not wind:
            reason = "no wind from this source"
        word = sh.shore(direction, facing) if wind else None
        kw.update(wind=wind or "-", gust=speed(f.get("wind_gust")), wind_from=direction if wind else None,
                  wind_reason=reason, wind_stale=stale, word=(word or "").upper())
    return Surf(**kw)


def _temp(celsius: float | None, unit: str) -> str:
    return "-" if celsius is None else f"{celsius * 9 / 5 + 32 if unit == 'f' else celsius:.0f}"


def _celsius(v: Any, unit: Any) -> float | None:
    n = _num(v)
    if n is None:
        return None
    return (n - 32) * 5 / 9 if str(unit or "").strip("° ").upper() == "F" else n


def _water(o: Mapping[str, Any], tide: Mapping[str, Any], marine: Any, weather: Any, now: float, tz: str, hf: str,
           unit: str) -> Water | None:
    tide_temp = _celsius(tide.get("water_temp"), tide.get("temp_unit"))
    if not o.get("marine") and tide_temp is None:
        return None
    celsius, line, stale, note = None, "", "", ""
    if o.get("marine"):
        reason, stale = _old(marine, now, tz, hf, "marine")
        f = {} if reason else marine.facts
        celsius = _num(f.get("water_temp"))
        if celsius is not None and f.get("water_temp_from") == "buoy":
            seen = _num(f.get("buoy_time"))
            age = None if seen is None else max(0, int(now - seen) // 300 * 5)
            line = "buoy" if age is None else f"buoy · {age} min ago"
            if seen is not None and now - seen > BUOY_OLD and not stale:
                stale, note = clock(seen, tz, hf), "buoy not reporting"
        elif celsius is not None:
            line = "model"
        else:
            note = reason or "no water temperature for this place"
        if stale and marine is not None and any(i.labels.get("kind") == "buoy" for i in marine.items):
            note = "buoy not reporting"
    if celsius is None and tide_temp is not None:
        celsius, line, stale, note = tide_temp, "tide station", "", ""
    air = ""
    if weather is not None and _fresh(weather):
        a = _celsius(weather.facts.get("temperature"), weather.facts.get("temp_unit"))
        if a is not None:
            air = f"air {_temp(a, unit)} {TEMP_UNIT[unit]}"
    return Water(_temp(celsius, unit), TEMP_UNIT[unit], line, stale, note, air, "unknown" if stale else "ok")


# ---- sun, moon, week ------------------------------------------------------------------------------------------


def _day(table: Table | None, now: float, tz: str, hf: str) -> Day:
    z = zone(tz)
    today = datetime.fromtimestamp(now, z).date()
    row = table.sun_of(today) if table else None
    if row is None:
        return Day(reason="no sun times")
    mid = td.midnight(today, tz)
    length = td.midnight(today + timedelta(days=1), tz) - mid

    def frac(v: float) -> float:
        return max(0.0, min(1.0, (v - mid) / length))

    def text(v: float | None) -> str:
        return "-" if v is None else clock(v, tz, hf)

    day = twilight = None
    if row.rise is not None or row.sset is not None:
        day = (frac(row.rise if row.rise is not None else mid), frac(row.sset if row.sset is not None else mid + length))
    elif row.sky == "day":
        day = (0.0, 1.0)
    if row.first is not None or row.last is not None:
        twilight = (frac(row.first if row.first is not None else mid),
                    frac(row.last if row.last is not None else mid + length))
    elif day is not None or row.sky == "twilight":
        twilight = (0.0, 1.0)
    reason = ""
    if row.rise is None and row.sset is None:
        reason = "the sun does not set today" if row.sky == "day" else "the sun does not rise today"
    return Day(text(row.rise), text(row.sset), text(row.first), text(row.last), twilight, day,
               round(frac(now // 600 * 600), 4), reason)


def _tides_word(table: Table | None, state: str, now: float, tz: str) -> tuple[str, bool]:
    if state == "springs":
        return "SPRING TIDES", True
    if state == "neaps":
        return "NEAP TIDES", True
    ranges: list[float] = []
    if table is not None:
        curve = {"t0": table.t0, "step": table.step, "heights": table.heights}
        today = td.local_date(now, tz)
        for n in range(12):
            r = td.day_range(today + timedelta(days=n), tz, curve, table.events)
            if r is None:
                break
            ranges.append(r)
    inner = range(1, len(ranges) - 1)
    peak = next((i for i in inner if ranges[i - 1] < ranges[i] >= ranges[i + 1]), 0)
    dip = next((i for i in inner if ranges[i - 1] > ranges[i] <= ranges[i + 1]), 0)
    if peak and (not dip or peak < dip):
        return f"springs in {peak} d", False
    if dip:
        return f"neaps in {dip} d", False
    cue = astro.spring_neap(now)
    a, b = max(1, round(cue.to_springs)), max(1, round(cue.to_neaps))
    return (f"springs in {a} d", False) if a < b else (f"neaps in {b} d", False)


def _moon(table: Table | None, facts: Mapping[str, Any], now: float, tz: str, hf: str) -> Moon:
    hour = now // 3600 * 3600
    lit, waxing, name = astro.moon_phase(hour)
    z = zone(tz)
    today = datetime.fromtimestamp(now, z).date()
    line = ""
    for kind, when in astro.moon_events(td.midnight(today, tz), 4):
        if kind in ("new", "full"):
            day = datetime.fromtimestamp(when, z).date()
            word = "Full moon" if kind == "full" else "New moon"
            line = f"{word} {'tonight' if kind == 'full' else 'today'}" if day == today else f"{word} {day:%a} {day.day}"
            break
    row = table.sun_of(today) if table else None
    tides, strong = _tides_word(table, str(facts.get("springs_neaps") or ""), now, tz)
    return Moon(round(lit * 100), waxing, name, line, tides, strong,
                f"rises {clock(row.moonrise, tz, hf)}" if row and row.moonrise is not None else "",
                f"sets {clock(row.moonset, tz, hf)}" if row and row.moonset is not None else "")


def _week(table: Table | None, marine: Any, named: bool, now: float, tz: str, hf: str, unit: str,
          ) -> tuple[WeekDay, ...]:
    if table is None:
        return ()
    today = td.local_date(now, tz)
    daily: Mapping[str, Any] = {}
    if named and marine is not None and (_fresh(marine) or (marine.status.last_ok is not None
                                                          and now - marine.status.last_ok <= OLD_AFTER)):
        daily = marine.facts.get("daily") or {}
    dates = list(daily.get("date") or ())

    def value(key: str, i: int) -> float | None:
        col = daily.get(key) or ()
        return _num(col[i]) if i < len(col) else None

    out = []
    for n in range(7):
        day = today + timedelta(days=n)
        a, b = td.midnight(day, tz), td.midnight(day + timedelta(days=1), tz)
        curve = tuple(table.height_at(a + (b - a) * k / WEEK_POINTS) for k in range(WEEK_POINTS + 1))
        sun = table.sun_of(day)
        light = None
        if sun is not None:
            if sun.rise is not None or sun.sset is not None:      # one of them: the first or last day of a polar day
                light = tuple(max(0.0, min(1.0, (v - a) / (b - a))) for v in (
                    a if sun.rise is None else sun.rise, b if sun.sset is None else sun.sset))
            elif sun.sky == "day":
                light = (0.0, 1.0)
        lit, waxing, _ = astro.moon_phase(a + 43200)
        big, small = None, ""
        if named:
            if day.isoformat() in dates:
                i = dates.index(day.isoformat())
                key = "swell_height" if value("swell_height", i) is not None else "wave_height"
                big = convert(value(key, i), "m", unit)
                swell = key == "swell_height"
                period = value("swell_period" if swell else "period", i)
                direction = value("swell_direction" if swell else "direction", i)
                small = " ".join(x for x in ("" if period is None else f"{period:.0f} s",
                                             compass(direction) or "") if x)
        else:
            highs = [e for e in td.day_events(table.events, day, tz) if e[1] == "H"]
            if highs:
                best = max(highs, key=lambda e: e[2])
                big, small = best[2], clock(best[0], tz, hf)         # the day's highest water and when
        out.append(WeekDay("Today" if not n else f"{day:%a} {day.day}", not n, round(lit, 2), waxing,
                           tuple(None if v is None else round(v, 3) for v in curve), light,
                           height_text(big, unit), unit, small))
    return tuple(out)


# ---- the whole page -------------------------------------------------------------------------------------------


def _pills(views: Sequence[Any], table: Table | None, water: "Water | None", now: float) -> list[tuple[str, str]]:
    found: list[tuple[int, str, str]] = []
    for view in views:
        if view is None or not _fresh(view):
            continue
        for it in view.items:
            kind = it.labels.get("kind", "")
            level = it.severity.label
            if kind in ("high_water", "low_water") and level != "ok":
                text = f"{'high' if kind == 'high_water' else 'low'} water {it.detail}"
            elif level in ("warn", "crit"):
                text = it.title if kind == "alert" else f"{it.title}: {it.detail}" if it.detail else it.title
            elif level == "unknown" and kind in ("buoy", "alerts"):
                text = "buoy not reporting" if kind == "buoy" else "alerts unknown"
            else:
                continue
            found.append((int(it.severity), level, text[:60]))
    out = [(level, text) for _, level, text in sorted(found, key=lambda x: -x[0])]
    if water is not None and water.stale:
        out.append(("unknown", "water temp stale"))
    if table is not None and table.events and table.events[-1][0] < now + 86400:
        out.append(("warn", "tide table ends soon"))
    return out


def _credits(views: Mapping[str, Any]) -> tuple[str, ...]:
    out: list[str] = []
    tide = views.get("tide")
    f = tide.facts if tide is not None else {}
    c = credit_of(f)
    if c:
        datum = str(f.get("datum") or "")[:8]
        line = c.line if not c.licence or c.licence.lower() in c.text.lower() else f"{c.text.rstrip('.')}, {c.licence}"
        out.append(f"Tides: {line}" + (f", heights above {datum}" if datum else ""))
    for key, word in (("marine", "Waves"), ("weather", "Weather")):
        view = views.get(key)
        c = None if view is None else credit_of(view.facts)
        if c:
            out.append(f"{word}: {c.line}")
    return tuple(out)


def build(view: Any, t: float, o: Mapping[str, Any], companions: Mapping[str, Any] | None = None) -> Model:
    """``view``: the tide source (None: there is no such source); ``companions``: the views of the named companion
    sources (None for one that is not there); ``o``: the page's options (``core/tidesopts.py``)."""
    companions = companions or {}
    marine, weather = companions.get("marine"), companions.get("weather")
    now = t // 60 * 60
    facts: Mapping[str, Any] = {} if view is None else view.facts
    tz = o.get("tz") or str(facts.get("tz") or "") or o.get("server_tz") or "UTC"
    hf = o.get("hour_format") or "24h"
    if hf == "inherit":
        hf = str(facts.get("hour_format") or "24h")
    preset = o.get("units") or "inherit"
    unit = o.get("height_unit") or {"metric": "m", "imperial": "ft"}.get(preset) or \
        ("ft" if facts.get("unit") == "ft" else "m")
    temp_unit = o.get("temperature_unit") or {"metric": "c", "imperial": "f"}.get(preset) or \
        ("f" if str(facts.get("temp_unit") or "").upper() == "F" or facts.get("unit") == "ft" else "c")
    table = table_of(facts, unit) if facts else None
    name = str(facts.get("station_name") or "")[:40]
    title = o.get("title") or name or "Tides"
    estimate = bool(facts.get("estimate"))

    events = [] if table is None else [e for e in table.events if e[0] > now - SLACK]
    hero, reason = None, ""
    if view is None:
        reason = "source not found"
    elif table is None:
        reason = view.status.last_error or ("waiting for data" if not facts or "events" not in facts
                                            else "not a tides source")
        if facts and "events" not in facts:
            reason = "not a tides source"
    elif not events:
        reason = view.status.last_error or "no predictions for now"
    else:
        e = events[0]
        nxt = events[1] if len(events) > 1 else None
        height = table.height_at(now)
        if abs(e[0] - now) <= SLACK:
            word, arrow = ("HIGH WATER" if e[1] == "H" else "LOW WATER"), 0
        else:
            word, arrow = ("RISING", 1) if e[1] == "H" else ("FALLING", -1)
        hero = Hero(word, arrow, height_text(height, unit), f"{'High' if e[1] == 'H' else 'Low'} tide in",
                    countdown(e[0] - now), f"at {clock(e[0], tz, hf)}", height_text(e[2], unit),
                    "" if nxt is None else f"then {'high' if nxt[1] == 'H' else 'low'}  {clock(nxt[0], tz, hf)}",
                    "" if nxt is None else f"{height_text(nxt[2], unit)} {unit}")

    surf = _surf(o, marine, weather, now, tz, hf, unit)
    water = _water(o, facts, marine, weather, now, tz, hf, temp_unit)
    moon = _moon(table, facts, now, tz, hf)
    pills = _pills((view, marine, weather), table, water, now) if o.get("alerts", True) else []
    if surf is not None and surf.has_marine and marine is not None and _fresh(marine):
        bad = sorted((i for i in marine.items if i.severity.label in ("warn", "crit")), key=lambda i: -int(i.severity))
        if bad and o.get("alerts", True):
            surf = Surf(**{**surf.__dict__, "level": bad[0].severity.label,
                           "badge": bad[0].title if bad[0].labels.get("kind") == "alert" else "high waves"})

    parts = []
    if estimate:
        parts.append("MODEL ESTIMATE")
    if hero is None:
        parts.append(f"NO TIDE DATA ({reason})")
    else:
        e = events[0]
        parts.append(f"{hero.word}  {'HIGH' if e[1] == 'H' else 'LOW'} {hero.at[3:]} {hero.height} {unit}")
    if surf is not None:
        if surf.has_marine and not surf.reason:
            parts.append(f"SWELL {surf.swell} {unit} {surf.period} {surf.from_word[5:]}".rstrip())
        if surf.has_weather and not surf.wind_reason:
            d = "" if surf.wind_from is None else f" {compass(surf.wind_from)}"
            parts.append(f"WIND {surf.wind} {surf.wind_unit}{d} {surf.word}".rstrip())
    if water is not None and water.temp != "-":
        parts.append(f"WATER {water.temp}{water.unit}")
    if hero is not None:
        parts.append(moon.tides.upper())

    info = [name] if name and name != title else []
    if o.get("subtitle"):
        info.append(o["subtitle"])
    fetched = _num(facts.get("fetched"))
    if fetched is not None and now - fetched >= FETCHED_OLD:
        info.append(f"predictions fetched {int((now - fetched) // 86400)} d ago")
    views = {"tide": view, "marine": marine, "weather": weather}
    hours = int(o.get("hours") or 48)
    return Model(now=now, tz=tz, hour_format=hf, unit=unit, title=title, info="  ·  ".join(info), name=name,
                 live=_fresh(view), estimate=estimate, strip="    ".join(parts), pills=tuple(pills), table=table,
                 hero=hero, reason=reason, hours=hours, surf=surf, water=water, day=_day(table, now, tz, hf),
                 moon=moon, week=_week(table, marine, bool(o.get("marine")), now, tz, hf, unit),
                 credits=_credits(views), notice=str(facts.get("notice") or "") if facts.get("provider") == "chs" else "")
