"""What the River levels page shows (#810), read from a ``rivers`` source. Hashable, so a part of the picture is drawn
again only when its values change. A reading older than its limit is marked old and carries no trend. Pure: no Pillow,
no I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.core.messages import clean
from ttywall.core.state import SourceState
from ttywall.plugins.rivers import UNITS, fmt_change, fmt_flow, fmt_level, typical_sentence

TILES = 3
STEADY_WORDS = {"rising": "RISING", "falling": "FALLING", "steady": "STEADY"}


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:   # noqa: BLE001 a bad name from a source or an option: UTC
        return ZoneInfo("UTC")


def clock(d: datetime, hf: str) -> str:
    if hf != "12h":
        return f"{d:%H:%M}"
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


@dataclass(frozen=True)
class Board:
    """The staff gauge: from ``lo`` to ``hi``, a number every ``major``, ten E marks between two numbers."""
    lo: float
    hi: float
    major: float


def board_of(values: list[float], unit: str) -> Board:
    """A board that holds every value: from zero where the level is a depth on the gauge, else from just below the
    lowest value (a level above a survey datum can be hundreds of metres)."""
    metre = UNITS.get(unit, UNITS["m"])[0]
    low, high = min(values, default=0.0), max(values, default=metre)
    if 0.0 <= low <= 0.7 * high:
        lo, top = 0.0, high * 1.08
    else:
        margin = max(0.25 * (high - low), metre * 0.5)
        lo, top = low - margin, high + margin
    span = max(top - lo, metre * 0.8)
    base = 10 ** math.floor(math.log10(span / 6))
    major = next(base * m for m in (1, 2, 5, 10) if base * m >= span / 6 * 0.999)
    lo = math.floor(lo / major + 1e-9) * major
    hi = math.ceil(top / major - 1e-9) * major
    return Board(round(lo, 6), round(max(hi, lo + major), 6), round(major, 6))


@dataclass(frozen=True)
class Gauge:
    key: str
    name: str
    river: str
    unit: str
    error: str
    level: float | None = None
    old: bool = False
    at: float = 0.0
    when: str = ""                      # "09:15", "Mon 09:00"
    trend: str = ""                     # rising | falling | steady, "" when old or unknown
    rate: str = ""                      # "+4 cm per hour"
    sentence: str = ""                  # "within the typical range"
    typical: tuple[float, float] | None = None
    typical_by: str = ""
    marks: tuple[tuple[float, str, bool], ...] = ()     # (level, name, the provider's own)
    record: float | None = None
    record_year: int = 0
    flow: str = ""                      # m3/s
    change_24h: str = ""
    week_low: float | None = None
    week_low_when: str = ""
    board: Board = Board(0.0, 4.0, 1.0)
    datum: bool = False

    @property
    def text(self) -> str:
        return "–" if self.level is None else fmt_level(self.level, self.unit)

    @property
    def word(self) -> str:
        return STEADY_WORDS.get(self.trend, "")


def gauge_of(g: Mapping[str, Any], unit: str, now: float, tz: ZoneInfo, hf: str, fresh: bool) -> Gauge:
    level, at = _num(g.get("level")), _num(g.get("at"))
    name = clean(g.get("name"), 40) or "gauge"
    out: dict[str, Any] = {"key": str(g.get("key")), "name": name, "river": clean(g.get("river"), 40), "unit": unit,
                           "error": clean(g.get("error"), 60), "datum": bool(g.get("datum"))}
    low, high = _num(g.get("typical_low")), _num(g.get("typical_high"))
    if low is not None and high is not None and high > low:
        out.update(typical=(low, high), typical_by=clean(g.get("typical_by"), 40))
    marks = tuple((float(m["level"]), clean(m.get("name"), 40), bool(m.get("provider")))
                  for m in g.get("marks") or [] if _num(m.get("level")) is not None)[:4]
    record = _num(g.get("record"))
    year = g.get("record_year")
    out.update(marks=marks, record=record, record_year=year if isinstance(year, int) else 0)
    values = [v for v in (level, low, high, record, _num(g.get("week_low")), *(m[0] for m in marks if not m[2]))
              if v is not None]
    out["board"] = board_of(values, unit)
    if level is None or at is None:
        return Gauge(**out)
    d = datetime.fromtimestamp(at, tz)
    today = datetime.fromtimestamp(now, tz).date()
    when = clock(d, hf)
    if d.date() != today:
        when = f"{d:%a} {when}" if (today - d.date()).days < 7 else f"{d.day} {d:%b} {when}"
    old = not fresh or now - at > (_num(g.get("old_after")) or 10800)
    out.update(level=level, at=at, when=when, old=old)
    flow = _num(g.get("flow"))
    week = _num(g.get("week_low"))
    if week is not None:
        w = datetime.fromtimestamp(_num(g.get("week_low_at")) or at, tz)
        out.update(week_low=week, week_low_when=f"{w:%A} {clock(w, hf)}")
    if not old:
        trend = str(g.get("trend") or "")
        rate = _num(g.get("rate"))
        if trend in STEADY_WORDS and rate is not None:
            out.update(trend=trend, rate="no change" if trend == "steady" else f"{fmt_change(rate, unit)} per hour")
        day = _num(g.get("change_24h"))
        if day is not None:
            out["change_24h"] = f"{fmt_change(day, unit)} in 24 hours"
        if flow is not None:
            out["flow"] = fmt_flow(flow)
        out["sentence"] = typical_sentence(g) if "typical" in out else ""
    return Gauge(**out)


@dataclass(frozen=True)
class Model:
    title: str
    tz: str
    hour_format: str
    now: float
    live: bool
    live_word: str
    info: str
    strip: str
    pills: tuple[tuple[str, str], ...]
    unit: str
    days: int
    reason: str = ""                                    # why there is nothing to show
    focal: Gauge | None = None
    others: tuple[Gauge, ...] = ()
    more: int = 0                                       # gauges that have no card
    history: tuple[tuple[float, float], ...] = ()       # of the focal gauge


def _strip(g: Gauge) -> str:
    if g.level is None:
        return f"{g.name.upper()} NO READING"
    head = f"{g.name.upper()} {g.text} {g.unit}"
    if g.old:
        return f"{head} OLD"
    return head + (f" {g.word}" if g.word else "")


def build(view: Any, t: float, options: Mapping[str, Any]) -> Model:
    """``view``: the rivers source (None: there is no such source)."""
    now = t // 60 * 60
    f: Mapping[str, Any] = {} if view is None else view.facts
    tz_name = options.get("tz") or f.get("tz") or options.get("server_tz") or "UTC"
    tz = zone(tz_name)
    hf = "12h" if options.get("hour_format") == "12h" else "24h"
    state = None if view is None else view.status.state
    fresh = state is SourceState.FRESH
    live_word = "" if fresh else {SourceState.FAILED: "Failed", SourceState.AUTH_FAILED: "Failed"}.get(state, "Stale")
    unit = str(f.get("unit") or "m")
    title = options.get("title") or "River levels"
    base = dict(title=title, tz=tz.key, hour_format=hf, now=now, live=fresh, live_word=live_word, unit=unit,
                days=int(options.get("days") or 5))
    raw = f.get("gauges")
    if not isinstance(raw, (list, tuple)) or not raw:
        error = "" if view is None else clean(view.status.last_error or "", 120)
        if view is None:
            reason = "source not found"
        elif f and "gauges" not in f:
            reason = "not a rivers source"
        else:
            reason = error or "waiting for data"
        if reason == "waiting for data":
            return Model(info="", strip="", pills=(), reason=reason, **{**base, "live_word": "Waiting"})
        return Model(info="", strip="", pills=(("unknown", "no data"),), reason=reason,
                     **{**base, "live": False, "live_word": "No data"})
    gauges = [gauge_of(g, unit, now, tz, hf, fresh) for g in raw]
    wanted = str(options.get("gauge") or "").lower()
    first = next((i for i, (g, r) in enumerate(zip(gauges, raw))
                  if wanted and wanted in (g.name.lower(), str(r.get("id") or "").lower(), g.key)), 0)
    focal = gauges[first]
    others = [g for i, g in enumerate(gauges) if i != first]
    series = view.series.get(f"level.{focal.key}")
    since = now // 900 * 900 - base["days"] * 86400
    history = tuple(p for p in (series.points if series else ()) if p[0] >= since)
    rivers = list(dict.fromkeys(g.river for g in gauges if g.river))
    latest = max((g for g in gauges if g.level is not None), key=lambda g: g.at, default=None)
    info = "  ·  ".join(x for x in (
        focal.river or (rivers[0] if rivers else ""), f"{len(gauges)} gauge{'s' if len(gauges) != 1 else ''}",
        f"latest reading {latest.when}" if latest else "no readings") if x)
    parts = [_strip(focal) + (f" {focal.rate.replace(' per hour', '/h')}" if focal.trend not in ("", "steady") else "")]
    if focal.flow:
        parts.append(f"FLOW {focal.flow} m3/s")
    if focal.typical:
        parts.append(f"TYPICAL {fmt_level(focal.typical[0], unit)}-{fmt_level(focal.typical[1], unit)} {unit}")
    parts += [_strip(g) for g in others]
    pills = []
    if not fresh:
        pills.append(("unknown", "data is old"))
    for item in sorted(view.problems, key=lambda i: -int(i.severity)):
        kind = item.key.split("/")[0]
        pills.append((item.severity.label, clean(f"{item.title} {'old reading' if kind == 'stale' else 'your mark'}",
                                                 40)))
    return Model(info=info, strip="   ".join(parts), pills=tuple(pills[:6]), focal=focal,
                 others=tuple(others[:TILES]), more=max(0, len(others) - TILES), history=history, **base)
