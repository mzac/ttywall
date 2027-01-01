"""What the Grid now page shows (#809), read from a ``gridmix`` source: used by the graphics page and the
``gridmix.mix`` pixel box (``render/gfx/gridmix.py``). Powers are in GW (percent for a provider that only has shares),
times in the page's zone; hashable, so a part of the picture is drawn again only when its values change. Pure: no
Pillow, no I/O."""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from ttywall.core.gridmixopts import STACK
from ttywall.core.messages import clean
from ttywall.core.state import SourceState

GREENEST_HOURS = 4
OLD_AFTER = 6 * 3600.0           # a newest value older than this is shown as old
COVER = 0.75                     # a day counts when this much of it is there
MIX_ROWS = 6
NAMES = {"wind": "Wind", "solar": "Solar", "hydro": "Hydro", "geothermal": "Geothermal", "biomass": "Biomass",
         "other_renewable": "Other renewables", "nuclear": "Nuclear", "gas": "Gas", "coal": "Coal", "oil": "Oil",
         "waste": "Waste", "storage": "Storage", "imports": "Imports", "other": "Other"}
RENEWABLE = ("wind", "solar", "hydro", "geothermal", "biomass", "other_renewable")
FOSSIL = ("gas", "coal", "oil")
SCOPE = {"energy_charts": "whole zone", "carbon_intensity": "Great Britain", "eia": "balancing authority",
         "hydroquebec": "whole province"}
BASIS = {"energy_charts": "net public generation of the zone", "carbon_intensity": "generation mix with imports",
         "eia": "net generation of the balancing authority", "hydroquebec": "generation in Québec"}
Points = tuple[tuple[float, float], ...]


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:   # noqa: BLE001 a bad name from a source or an option: UTC
        return ZoneInfo("UTC")


def midnight(day: date, tz: ZoneInfo) -> float:
    return datetime.combine(day, time(), tz).timestamp()


def hours_text(a: float, b: float, tz: ZoneInfo, hf: str) -> str:
    """``12–16``, or ``12–4 PM`` with the 12 h clock."""
    da, db = datetime.fromtimestamp(a, tz), datetime.fromtimestamp(b, tz)
    if hf != "12h":
        return f"{da:%H}–{'24' if db.hour == 0 and db.date() > da.date() else f'{db:%H}'}"
    pa, pb = ("AM" if d.hour < 12 else "PM" for d in (da, db))
    first = f"{da.hour % 12 or 12}" + ("" if pa == pb else f" {pa}")
    return f"{first}–{db.hour % 12 or 12} {pb}"


def power_text(v: float | None, unit: str) -> str:
    """GW with one decimal (two below 1 GW), or a whole percentage."""
    if v is None:
        return "–"
    if unit == "%":
        return f"{v:.0f}"
    return f"{v:.2f}" if abs(v) < 1 else f"{v:.0f}" if abs(v) >= 1000 else f"{v:.1f}"


@dataclass(frozen=True)
class Window:
    """The best four hours of a day: lane cells ``first`` to ``first + 4``."""
    first: int
    hours: str               # "12–16"
    value: float             # percent renewable, or g CO2/kWh
    so_far: bool = False     # the rest of the day is not known


@dataclass(frozen=True)
class Row:
    key: str
    name: str
    value: str               # "" for a provider with shares only
    pct: str
    frac: float              # of the longest bar


@dataclass(frozen=True)
class Tomorrow:
    share: float | None = None
    today_share: float | None = None
    wind: float | None = None
    today_wind: float | None = None
    solar: float | None = None
    today_solar: float | None = None
    carbon: float | None = None                                 # g CO2/kWh expected, where the lane is carbon


@dataclass(frozen=True)
class Hero:
    mode: str                # renewable | wind_solar | carbon
    value: str
    share_of: str            # "share of load"
    bar: tuple[tuple[str, float], ...]      # (source, part of the whole bar)
    bar_end: float | None    # where the counted part ends (0..1), None without a share
    left: str
    right: str
    wind: str
    solar: str
    unit: str                # "GW" or "%"
    bottom: tuple[tuple[str, str, str], ...]          # (label, value, unit), two at most


@dataclass(frozen=True)
class Model:
    now: float
    tz: str
    hour_format: str
    title: str
    info: str
    live: bool
    live_word: str
    old: bool
    reason: str              # why there is nothing to show ("" when there is)
    pills: tuple[tuple[str, str], ...]
    strip: str
    hero: Hero | None = None
    unit: str = "GW"
    t0: float = 0.0
    mid: float = 0.0         # tomorrow's midnight
    t1: float = 0.0
    stack: tuple[tuple[str, Points, Points], ...] = ()          # (source, measured, forecast), bottom first
    load: Points = ()
    load_ahead: Points = ()
    measure: str = "renewable"                                  # of the lane: renewable | carbon
    lane: tuple[float | None, ...] = ()                         # one value an hour from t0
    ahead_from: int = 0                                         # the first lane cell that is forecast
    windows: tuple[Window | None, Window | None] = (None, None)
    mix: tuple[Row, ...] = ()
    tomorrow: Tomorrow = Tomorrow()
    notes: tuple[str, ...] = ()


def _points(view: Any, name: str, scale: float) -> list[tuple[float, float]]:
    s = view.series.get(name)
    if s is None:
        return []
    return sorted((float(t), v * scale) for t, v in s.points if _num(t) is not None and _num(v) is not None)


def _step(points: Sequence[tuple[float, float]]) -> float:
    steps = sorted(b[0] - a[0] for a, b in zip(points, points[1:]) if b[0] > a[0])
    return steps[len(steps) // 2] if steps else 0.0


def _hourly(points: Sequence[tuple[float, float]], t0: float, n: int) -> list[float | None]:
    sums: list[list[float]] = [[] for _ in range(n)]
    for t, v in points:
        k = int((t - t0) // 3600)
        if 0 <= k < n:
            sums[k].append(v)
    return [sum(s) / len(s) if s else None for s in sums]


def _best(lane: Sequence[float | None], a: int, b: int, lowest: bool) -> tuple[int, float] | None:
    best: tuple[int, float] | None = None
    for i in range(a, b - GREENEST_HOURS + 1):
        run = lane[i:i + GREENEST_HOURS]
        if any(v is None for v in run):
            continue
        mean = sum(run) / GREENEST_HOURS                    # type: ignore[arg-type]
        if best is None or (mean < best[1] if lowest else mean > best[1]):
            best = (i, mean)
    return best


def _mean(values: Sequence[float | None]) -> float | None:
    have = [v for v in values if v is not None]
    return sum(have) / len(have) if values and len(have) >= COVER * len(values) else None


def _peak(points: Sequence[tuple[float, float]], a: float, b: float) -> float | None:
    """The highest value of ``a`` .. ``b``, only when the values cover most of it."""
    seen = [(t, v) for t, v in points if a <= t < b]
    hours = {int((t - a) // 3600) for t, _ in seen}
    return max(v for _, v in seen) if len(hours) >= COVER * (b - a) / 3600 else None


def _age(seconds: float) -> str:
    m = int(max(0.0, seconds) // 60)
    if m < 1:
        return "just now"
    if m < 60:
        return f"{m} min ago"
    if m < 48 * 60:
        return f"{m // 60} h {m % 60} min ago"
    return f"{m // 1440} days ago"


def build(view: Any, t: float, o: Mapping[str, Any]) -> Model:
    """``view``: the gridmix source (None: there is no such source); ``o``: the page's options
    (``core/gridmixopts.py``)."""
    now = t // 60 * 60
    facts: Mapping[str, Any] = {} if view is None else view.facts
    tzname = o.get("tz") or str(facts.get("tz") or "") or o.get("server_tz") or "UTC"
    tz = zone(tzname)
    tzname = tz.key
    hf = o.get("hour_format") or "24h"
    if hf == "inherit":
        hf = str(facts.get("hour_format") or "24h")
    title = o.get("title") or "Grid now"
    raw = facts.get("mix")
    at = _num(facts.get("at"))
    state = None if view is None else view.status.state
    fresh = state == SourceState.FRESH
    error = "" if view is None else clean(str(view.status.last_error or ""), 120)
    if view is None or at is None or not isinstance(raw, (list, tuple)) or not raw:
        if view is None:
            reason = "source not found"
        elif facts and "mix" not in facts:
            reason = "not a grid mix source"
        else:
            reason = error or "waiting for data"
        word = "Waiting" if reason == "waiting for data" else "No data"
        return Model(now, tzname, hf, title, "", False, word, False, reason, (("unknown", reason[:60]),),
                     f"NO DATA ({reason})")

    unit = "%" if facts.get("unit") == "%" else "GW"
    scale = 1.0 if unit == "%" else 0.001
    mix = {str(m["key"]): m for m in raw if isinstance(m, Mapping) and m.get("key") in NAMES}
    renewable = tuple(k for k in STACK if (mix[k].get("renewable") if k in mix else k in RENEWABLE))
    value = {k: max(0.0, _num(m.get("pct" if unit == "%" else "mw")) or 0.0) * scale for k, m in mix.items()}
    load = None if _num(facts.get("load_mw")) is None else facts["load_mw"] * scale
    age = now - at
    old = not fresh or age >= OLD_AFTER
    why = ""
    if not fresh:
        why = error or ("feed failed" if state == SourceState.FAILED else "feed stale")
    elif old:
        why = f"no new values for {int(age // 3600)} h"

    # ---- the curve
    today = datetime.fromtimestamp(now, tz).date()
    t0, mid = midnight(today, tz), midnight(today + timedelta(days=1), tz)
    ahead = {n: [p for p in _points(view, f"forecast.{n}", scale if n in ("wind", "solar", "load") else 1.0)
                 if p[0] > at] for n in ("wind", "solar", "load", "renewable", "carbon")}
    # a forecast of the load alone (USA) says nothing about tomorrow's mix: the chart then ends tonight
    t1 = midnight(today + timedelta(days=2), tz) if any(v for k, v in ahead.items() if k != "load") else mid
    past = {k: [p for p in _points(view, f"day.{k}", scale) if p[0] <= at] for k in STACK}
    times = sorted({t for n in ("wind", "solar") for t, _ in ahead[n]})
    order = [k for k in o.get("stack") or () if k in STACK]
    order = [*order, *(k for k in STACK if k not in order)] if order else list(STACK)
    stack = []
    for k in order:
        if not past[k]:
            continue
        later: list[tuple[float, float]] = []
        if k in ("wind", "solar"):
            later = ahead[k]
        elif k in renewable:                                # no forecast: held at the last value
            later = [(x, past[k][-1][1]) for x in times]
        stack.append((k, tuple(past[k]), tuple(later)))
    load_past = [p for p in _points(view, "day.load", scale) if p[0] <= at] if unit == "GW" else []
    load_ahead = ahead["load"] if unit == "GW" else []

    # ---- the lane: the renewable share (or the carbon intensity) of each hour
    n = int(round((t1 - t0) / 3600))
    measure = "renewable"
    measured = [p for p in _points(view, "day.renewable", 1.0) if p[0] <= at]
    later = ahead["renewable"]
    if not later and ahead["carbon"]:
        measure = "carbon"
        measured = [p for p in _points(view, "day.carbon", 1.0) if p[0] <= at]
        later = ahead["carbon"]
    elif not later and ahead["load"] and times:             # worked out from the forecast of wind, solar and load
        demand = dict(ahead["load"])
        parts = [dict(a) for k, _, a in stack if k in renewable and a]
        needed = [{x for x, _ in ahead[k]} for k in ("wind", "solar") if past[k]]
        later = [(x, 100.0 * sum(p.get(x, 0.0) for p in parts) / demand[x]) for x in times
                 if demand.get(x, 0.0) > 0 and all(x in have for have in needed)]
    lane = _hourly([*measured, *later], t0, n)
    ahead_from = max(0, min(n, int((at - t0) // 3600) + 1))
    split = int(round((mid - t0) / 3600))
    windows: list[Window | None] = []
    for a, b in ((0, split), (split, n)):
        best = _best(lane, a, b, measure == "carbon")
        windows.append(None if best is None else Window(
            best[0], hours_text(t0 + best[0] * 3600, t0 + (best[0] + GREENEST_HOURS) * 3600, tz, hf), best[1],
            a == 0 and not any(v is not None for v in lane[ahead_from:split]) and ahead_from < split))

    # ---- tomorrow
    tomorrow = Tomorrow()
    if t1 > mid:
        share = (lambda a, b: _mean(lane[a:b])) if measure == "renewable" else (lambda a, b: None)
        peaks = {}
        for k in ("wind", "solar"):
            every = [*past[k], *ahead[k]]
            peaks[k], peaks[f"today_{k}"] = _peak(every, mid, t1), _peak(every, t0, mid)
        expected = _mean(lane[split:n]) if measure == "carbon" else None
        tomorrow = Tomorrow(share(split, n), share(0, split), carbon=expected, **peaks)

    # ---- the mix now
    total = sum(value.values())
    rows = sorted(mix, key=lambda k: (-value[k], STACK.index(k)))
    shown = rows if len(rows) <= MIX_ROWS else rows[:MIX_ROWS - 1]
    items = [(k, NAMES[k], value[k]) for k in shown]
    if len(rows) > len(shown):
        items.append(("other", "All others", sum(value[k] for k in rows[len(shown):])))
    most = max((v for _, _, v in items), default=0.0) or 1.0
    mix_rows = tuple(Row(k, name, "" if unit == "%" else power_text(v, unit),
                         f"{v if unit == '%' else 100 * v / total if total else 0:.0f} %", v / most)
                     for k, name, v in items)

    hero = _hero(o, facts, value, renewable, load, total, unit, order)
    scope = SCOPE.get(str(facts.get("provider")), "")
    region = clean(str(facts.get("region") or ""), 40)
    step = _step(past[stack[0][0]]) if stack else 0.0
    every = "15-minute values" if 0 < step <= 900 else "half-hourly values" if step == 1800 else \
        "hourly values" if step else ""
    info = "  ·  ".join(x for x in (region, "" if scope == region else scope, every, _age(age)) if x)

    strip = [f"{'CARBON' if hero.mode == 'carbon' else 'WIND+SOLAR' if hero.mode == 'wind_solar' else 'RENEWABLE'} "
             f"{hero.value}{' g/kWh' if hero.mode == 'carbon' else '%'}"]
    for k in ("solar", "wind"):
        if k in value:
            strip.append(f"{k.upper()} {power_text(value[k], unit)}{'%' if unit == '%' else ' GW'}")
    if load is not None:
        strip.append(f"LOAD {power_text(load, 'GW')} GW")
    for word, w in zip(("GREENEST TODAY", "TOMORROW"), windows):
        if w is not None and not old:
            strip.append(f"{word} {w.hours.replace('–', '-')}")

    provider = str(facts.get("provider") or "")
    notes = [x for x in (f"{BASIS.get(provider, 'generation')}" + (f", {every.replace('values', 'means')}" if every else ""),
                         f"share = renewable generation / {facts.get('share_of')}" if facts.get("share_of") else "",
                         "forecast of carbon intensity, wind and solar by the provider" if ahead["carbon"] else
                         "forecast covers wind, solar and load only" if times else
                         "forecast covers the load only" if load_ahead else "no forecast at the moment") if x]
    pills = (("unknown", why[:60]),) if old else ()
    return Model(now, tzname, hf, title, info, not old, "Stale" if old else "", old, "", pills, "   ".join(strip), hero,
                 unit, t0, mid, t1, tuple(stack), tuple(load_past), tuple(load_ahead), measure, tuple(lane), ahead_from,
                 (windows[0], windows[1]), mix_rows, tomorrow, tuple(notes))


def _hero(o: Mapping[str, Any], facts: Mapping[str, Any], value: Mapping[str, float], renewable: tuple[str, ...],
          load: float | None, total: float, unit: str, order: Sequence[str]) -> Hero:
    mode = str(o.get("hero") or "renewable")
    carbon = _num(facts.get("carbon_g_kwh"))
    if mode == "carbon" and carbon is None:
        mode = "renewable"
    share_of = str(facts.get("share_of") or "generation")
    whole = 100.0 if unit == "%" else load if share_of == "load" and load else total
    counted = tuple(k for k in ("wind", "solar") if k in renewable) if mode == "wind_solar" else renewable
    bar, end = [], 0.0
    for k in order:
        if k in counted and value.get(k, 0.0) > 0 and whole > 0:
            part = min(value[k] / whole, 1.0 - end)
            bar.append((k, part))
            end += part
    share = _num(facts.get("renewable_pct"))
    if mode == "wind_solar":
        # can be more than 100 % of the load: the rest is exported
        share = 100.0 * sum(value.get(k, 0.0) for k in counted) / whole if whole > 0 else None
    rest = sorted((k for k in value if k not in counted and value[k] > 0), key=lambda k: -value[k])
    names = [NAMES[k].lower() for k in rest[:2]]
    if names and set(rest) <= {"gas", "coal"}:
        names = [NAMES[k].lower() for k in ("gas", "coal") if k in rest]
    elif len(rest) > 2:
        names = [names[0], names[1] + " and more"]
    right = ", ".join(names) if len(rest) > 2 else " and ".join(names)
    fossil = sum(value.get(k, 0.0) for k in FOSSIL)
    suffix = "%" if unit == "%" else "GW"
    bottom = []
    if unit == "GW" and load is not None:
        bottom.append(("Load", power_text(load, unit), suffix))
    bottom.append(("Fossil", power_text(fossil, unit), suffix))
    if unit == "%" and carbon is not None:
        bottom.append(("Carbon", f"{carbon:.0f}", "g/kWh"))
    number = f"{carbon:.0f}" if mode == "carbon" else "–" if share is None else f"{share:.0f}"
    return Hero(mode, number, f"share of {share_of}", tuple(bar), end if share is not None else None,
                "wind and solar" if mode == "wind_solar" else "renewable", right,
                power_text(value.get("wind"), unit), power_text(value.get("solar"), unit), suffix, tuple(bottom))
