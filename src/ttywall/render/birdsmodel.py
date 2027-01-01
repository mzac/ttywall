"""What the "Birds heard today" page and widgets (#819) show, read from a ``birds`` source's facts. Pure Python.

The facts hold counts per species and 10 minutes of the local day, not single detections."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ttywall.render.cells import sanitize
from ttywall.render.onthisdaymodel import local_now

BIN_MIN = 10
BINS = 24 * 60 // BIN_MIN
HUES = 9                                # species with a colour of their own (by today's count); the rest are grey


@dataclass(frozen=True)
class Species:
    name: str
    sci: str = ""
    count: int = 0
    first: float = 0.0
    last: float = 0.0
    conf: int | None = None             # of the last detection, percent
    bins: tuple[tuple[int, int], ...] = ()      # (10 minutes of the day, detections)

    def series(self) -> list[int]:
        out = [0] * BINS
        for i, n in self.bins:
            out[i] += n
        return out


@dataclass(frozen=True)
class New:
    name: str
    first: float = 0.0
    count: int = 0
    last_year: str = ""                 # "MM-DD" it was first heard last year


@dataclass(frozen=True)
class Model:
    reason: str = ""                    # why there is nothing to show
    old: str = ""                       # why what is shown is not to be taken as current
    day: str = ""
    tz: str = ""
    hour_format: str = "24h"
    floor: int = 70                     # the confidence floor, percent
    species: tuple[Species, ...] = ()   # the most heard first
    rest: tuple[tuple[int, int], ...] = ()      # the bins of the species beyond the ones listed
    species_count: int = 0
    detections: int = 0
    sun: tuple[float | None, float | None, float | None, float | None] | None = None    # dawn, rise, set, dusk
    yesterday: tuple[int, ...] = ()     # detections of yesterday per 10 minutes
    yesterday_firsts: tuple[int, ...] = ()      # minute of the day each of yesterday's species was first heard
    new: New | None = None              # a species not heard before this year, first heard today
    last_new: tuple[str, str] | None = None     # (name, "MM-DD")
    year: int = 0
    year_count: int = 0
    year_since: str = ""                # "MM-DD" when ttywall began to listen this year; "" = all year
    last_year_by_now: int | None = None

    @property
    def latest(self) -> Species | None:
        return max(self.species, key=lambda s: s.last, default=None)


def _text(v: Any, limit: int = 60) -> str:
    return " ".join(sanitize(v[:limit * 2]).split())[:limit] if isinstance(v, str) else ""


def _int(v: Any, hi: int = 10**9) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= hi else 0


def _time(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1e11 else None


def _bins(raw: Any) -> tuple[tuple[int, int], ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple((int(p[0]), _int(p[1])) for p in raw[:BINS]
                 if isinstance(p, (list, tuple)) and len(p) == 2 and isinstance(p[0], int) and 0 <= p[0] < BINS)


def _species(e: Any) -> Species | None:
    if not isinstance(e, dict) or not _text(e.get("name")) or not _int(e.get("count")):
        return None
    conf = e.get("conf")
    return Species(_text(e["name"]), _text(e.get("sci")), _int(e.get("count")), _time(e.get("first")) or 0.0,
                   _time(e.get("last")) or 0.0, _int(conf, 100) if conf is not None else None, _bins(e.get("bins")))


def model(view: Any, now: float) -> Model:
    if view is None:
        return Model(reason="source not found")
    f = view.facts
    fresh = view.status.state.value == "fresh"
    raw = f.get("birds")
    if not isinstance(raw, (list, tuple)):
        if not fresh:
            return Model(reason="the broker cannot be reached")
        return Model(reason="not a birds source" if view.items or f else "waiting for data")
    tz = str(f.get("tz") or "")
    hf = "12h" if f.get("hour_format") == "12h" else "24h"
    floor = _int(f.get("min_confidence_pct"), 100)
    day = _text(f.get("day"), 10)
    old = "" if fresh else "not connected to the broker"
    year = _int(f.get("year"), 9999)
    common = dict(day=day, tz=tz, hour_format=hf, floor=floor, old=old, year=year,
                  year_count=_int(f.get("year_count")), year_since=_text(f.get("year_since"), 5),
                  last_year_by_now=None if f.get("last_year_by_now") is None else _int(f.get("last_year_by_now")))
    if day != f"{local_now(tz, now):%Y-%m-%d}":
        return Model(reason="no data for today" if old else "nothing heard yet today", **common)
    species = tuple(s for s in map(_species, raw[:60]) if s is not None)
    sun = f.get("sun")
    if isinstance(sun, dict):
        sun = tuple(_time(sun.get(k)) for k in ("dawn", "rise", "set", "dusk"))
    else:
        sun = None
    y = f.get("yesterday")
    y = y if isinstance(y, dict) else {}
    bins = y.get("bins")
    firsts = y.get("firsts")
    new = f.get("new")
    if isinstance(new, dict) and _text(new.get("name")):
        new = New(_text(new["name"]), _time(new.get("first")) or 0.0, _int(new.get("count")),
                  _text(new.get("last_year"), 5))
    else:
        new = None
    last = f.get("last_new")
    last = (_text(last.get("name")), _text(last.get("date"), 5)) if isinstance(last, dict) and _text(
        last.get("name")) else None
    return Model(
        reason="" if species else "nothing heard yet today", species=species, rest=_bins(f.get("rest")),
        species_count=max(_int(f.get("species_count")), len(species)), detections=_int(f.get("detections")), sun=sun,
        yesterday=tuple(_int(v) for v in bins[:BINS]) if isinstance(bins, (list, tuple)) and len(bins) == BINS else (),
        yesterday_firsts=tuple(_int(v, 1440) for v in firsts[:400]) if isinstance(firsts, (list, tuple)) else (),
        new=new, last_new=last, **common)


# ---------------------------------------------------------------- words and sums
def local(t: float, tz: str) -> datetime:
    return local_now(tz, t)


def clock(t: float, tz: str, hour_format: str) -> str:
    d = local(t, tz)
    if hour_format == "12h":
        return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"
    return f"{d:%H:%M}"


def hour_label(h: float, hour_format: str) -> str:
    """A whole or half hour of the day (``04:30``, ``4:30 AM``)."""
    hh, mm = int(h) % 24, round(h % 1 * 60)
    if hour_format == "12h":
        return f"{hh % 12 or 12}:{mm:02d} {'AM' if hh < 12 else 'PM'}"
    return f"{hh:02d}:{mm:02d}"


def ago(t: float, now: float) -> str:
    s = max(0, int(now - t))
    if s < 60:
        return "just now"
    return f"{s // 60} min ago" if s < 7200 else f"{s // 3600} h ago"


def month_day(mmdd: str) -> str:
    """``05-09`` -> ``9 May``."""
    try:
        d = datetime(2000, int(mmdd[:2]), int(mmdd[3:]))
    except (ValueError, IndexError):
        return ""
    return f"{d.day} {d:%B}"


def hour_of(t: float, tz: str) -> float:
    d = local(t, tz)
    return d.hour + d.minute / 60 + d.second / 3600


def total(m: Model) -> list[int]:
    out = [0] * BINS
    for s in m.species:
        for i, n in s.bins:
            out[i] += n
    for i, n in m.rest:
        out[i] += n
    return out


def span(m: Model) -> tuple[int, int]:
    """The hours the page shows, whole: 03 to 22, wider when something was heard or the sun needs it."""
    lo, hi = 3, 22
    heard = [i for i, n in enumerate(total(m)) if n]
    if heard:
        lo, hi = min(lo, heard[0] * BIN_MIN // 60), max(hi, heard[-1] * BIN_MIN // 60 + 1)
    if m.sun:
        if m.sun[0] is not None:
            lo = min(lo, int(hour_of(m.sun[0], m.tz)))
        if m.sun[3] is not None:
            h = int(hour_of(m.sun[3], m.tz)) + 1
            hi = max(hi, h) if h > 12 else hi
    return max(0, lo), min(24, hi)


def per_hour(series: list[int], lo: int, hi: int) -> list[int]:
    n = 60 // BIN_MIN
    return [sum(series[h * n:(h + 1) * n]) for h in range(lo, hi)]


def chorus(m: Model) -> tuple[str, float, float, int] | None:
    """``(title, from hour, to hour, detections)``: two hours around sunrise when a place is set (from half an hour
    before it, on a half hour), else the busiest two hours. None when nothing was heard in them."""
    series = total(m)
    n = 60 // BIN_MIN
    width = 2 * n

    def count(a: int) -> int:
        return sum(series[a:a + width])

    if m.sun and m.sun[1] is not None:
        title = "Dawn chorus"
        start = max(0, min(BINS - width, int((hour_of(m.sun[1], m.tz) - 0.5) * 2) * n // 2))
    else:
        title = "Busiest two hours"
        start = max(range(0, BINS - width + 1, n // 2), key=count)
    c = count(start)
    return (title, start / n, start / n + 2, c) if c else None
