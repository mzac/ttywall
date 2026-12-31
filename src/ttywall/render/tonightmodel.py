"""What the Tonight page shows (#800), read from a ``sky`` source and its optional companions (``skycast``,
``satellites``, ``hazards``). Hashable, so a card is drawn again only when what it shows changes. Pure: no Pillow, no
I/O. Every time and altitude is the source's own; nothing is calculated from a position here."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.render.satmodel import clean, pass_time

HOUR = 3600
OLD_AFTER = 12 * HOUR           # a forecast older than this is marked old
GOOD_MIN = 1800                 # a shorter good stretch is not worth naming
PLANET_ORDER = ("Jupiter", "Venus", "Mars", "Saturn", "Mercury", "Uranus", "Neptune")
EVENTS = ("sunset", "civil_end", "nautical_end", "astro_end", "astro_start", "nautical_start", "civil_start", "sunrise")
ISS = 25544


@dataclass(frozen=True)
class Series:
    id: str
    kind: str                               # moon | planet | target
    colour: int                             # pinned targets: 0..4; else -1
    t0: int
    step: int
    alt: tuple[float, ...]

    def at(self, t: float) -> float | None:
        x = (t - self.t0) / self.step
        i = math.floor(x)
        if i < 0 or i >= len(self.alt) - 1:
            return self.alt[-1] if self.alt and i == len(self.alt) - 1 and x == i else None
        return self.alt[i] + (self.alt[i + 1] - self.alt[i]) * (x - i)


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    const: str
    kind: str                               # planet | target
    colour: int                             # as Series.colour; -1: the drawn planet, None below: not drawn
    drawn: bool
    best: float
    best_text: str
    alt: int
    start_text: str
    end_text: str
    hours: float
    moon: int


@dataclass(frozen=True)
class Cell:
    t: int                                  # start of the hour
    text: str
    q: float | None                         # 0 (bad) .. 1 (good); None: unknown
    warn: bool = False                      # the dew margin under the limit


@dataclass(frozen=True)
class Cond:
    state: str = "none"                     # none (no source named) | missing (``note``) | ok
    note: str = ""                          # why there is nothing, or "forecast 14 h old"
    old: bool = False
    age: str = ""
    rows: tuple[tuple[str, str, tuple[Cell, ...]], ...] = ()      # (label, unit, cells)
    good: tuple[tuple[float, float], ...] = ()
    best: tuple[float, float] | None = None
    verdict: str = ""                       # the words of the lane
    end: str = ""                           # what ends the best stretch
    past: bool = False                      # every good stretch is over


@dataclass(frozen=True)
class Moon:
    lit: int
    waxing: bool
    name: str
    event: str = ""                         # "sets" | "rises" | ""
    event_text: str = ""
    free: str = ""                          # moon-free dark hours
    free_note: str = ""


@dataclass(frozen=True)
class Model:
    clock: str
    weekday: str
    date: str
    tz: str
    twelve: bool
    reason: str = ""                        # not empty: a notice instead of the page
    live: bool = True
    state_word: str = ""                     # why it is not live, in a few words, for the header
    name: str = ""
    info: str = ""
    now: int = 0                            # the minute
    t0: int = 0                             # the chart's time axis
    t1: int = 1
    events: tuple[tuple[str, float, str], ...] = ()     # (event, epoch, time text) of the Sun
    levels: tuple[tuple[float, float, int], ...] = ()   # (from, to, 0 day .. 4 night)
    dark: tuple[tuple[float, float], ...] = ()
    dark_kind: str = "none"
    min_alt: float = 30.0
    head: str = ""                          # the hero's caps line
    big: str = ""
    line: str = ""
    sub: str = ""
    moon: Moon | None = None
    series: tuple[Series, ...] = ()
    rows: tuple[Row, ...] = ()
    ticks: tuple[tuple[float, str], ...] = ()
    cond: Cond = Cond()
    strip: str = ""
    alarms: tuple[tuple[str, str], ...] = ()


def zone(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except (ValueError, KeyError, OSError):
        return ZoneInfo("UTC")


def duration(seconds: float) -> str:
    m = max(0, int(round(seconds / 60)))
    return f"{m // 60} h {m % 60:02d}" if m >= 60 else f"{m} min"


def _num(v: Any) -> float | None:
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) else float(v)


def _spans(v: Any) -> tuple[tuple[float, float], ...]:
    out = []
    for a in v if isinstance(v, (list, tuple)) else ():
        if isinstance(a, (list, tuple)) and len(a) == 2 and _num(a[0]) is not None and _num(a[1]) is not None and a[1] > a[0]:
            out.append((float(a[0]), float(a[1])))
    return tuple(out)


def intersect(a: Any, b: Any) -> list[tuple[float, float]]:
    return [(max(x0, y0), min(x1, y1)) for x0, x1 in a for y0, y1 in b if min(x1, y1) > max(x0, y0)]


def _curve(c: Any) -> tuple[int, int, tuple[float, ...]] | None:
    if not isinstance(c, Mapping):
        return None
    t0, step, alt = _num(c.get("t0")), _num(c.get("step")), c.get("alt")
    if t0 is None or not step or step <= 0 or not isinstance(alt, (list, tuple)) or len(alt) < 2:
        return None
    vals = [_num(a) or 0.0 for a in alt[:1000]]
    # whole degrees: take the steps out of the line
    smooth = vals
    for _ in range(4):
        smooth = [smooth[0], *((a + 2 * b + c_) / 4 for a, b, c_ in zip(smooth, smooth[1:], smooth[2:])), smooth[-1]]
    return int(t0), int(step), tuple(round(v, 2) for v in smooth)


class _Clock:
    def __init__(self, tz: Any, twelve: bool) -> None:
        self.tz, self.twelve = tz, twelve

    def at(self, t: float) -> datetime:
        return datetime.fromtimestamp(round(t / 60) * 60, self.tz)

    def __call__(self, t: float | None) -> str:
        return "-" if t is None else pass_time(self.at(t), "12h" if self.twelve else "24h")

    def hour(self, t: float) -> str:
        d = self.at(t)
        return f"{d.hour % 12 or 12} {'AM' if d.hour < 12 else 'PM'}" if self.twelve else f"{d.hour:02d}"


def _levels(f: Mapping[str, Any], dark: Any, t0: float, t1: float) -> tuple[tuple[float, float, int], ...]:
    """The sky's brightness over the axis in flat steps: 0 day, 1 civil, 2 nautical, 3 astronomical twilight, 4 night.
    A step is the deepest of the stretches the Sun's events give."""
    start, end = float(f.get("night_start", t0)), float(f.get("night_end", t1))
    layers: list[tuple[float, float, int]] = []
    for level, evening, morning in ((1, "sunset", "sunrise"), (2, "civil_end", "civil_start"),
                                    (3, "nautical_end", "nautical_start"), (4, "astro_end", "astro_start")):
        a, b = _num(f.get(evening)), _num(f.get(morning))
        if a is None and b is None:
            if not (f.get("sun_state") == "polar_night" and level == 1):
                continue
        layers.append((start if a is None else a, end if b is None else b, level))
    deep = {"astronomical": 4, "nautical": 3}.get(str(f.get("dark_kind")))
    layers += [(a, b, deep) for a, b in dark if deep]
    edges = sorted({t0, t1, *(x for a, b, _ in layers for x in (a, b) if t0 < x < t1)})
    out: list[tuple[float, float, int]] = []
    for a, b in zip(edges, edges[1:]):
        mid = (a + b) / 2
        level = max((lv for x, y, lv in layers if x <= mid < y), default=0)
        if out and out[-1][2] == level:
            out[-1] = (out[-1][0], b, level)
        else:
            out.append((a, b, level))
    return tuple(out)


def _hero(f: Mapping[str, Any], dark: Any, now: float, clock: _Clock) -> tuple[str, str, str, str]:
    """(caps line, big value, line, second line) of the hero card."""
    kind = str(f.get("dark_kind") or "none")
    fallback = kind == "nautical" and f.get("dark_wanted") == "astronomical"
    word = "Nautical" if kind == "nautical" else "Astronomical"
    note = "No astronomical darkness tonight" if fallback else ""
    if not dark:
        if f.get("sun_state") == "polar_day":
            return "No darkness tonight", "Day", "The Sun does not set.", ""
        sub = "" if f.get("dark_wanted") == "nautical" else "Not even nautical darkness."
        return ("No astronomical darkness tonight" if f.get("dark_wanted") != "nautical"
                else "No nautical darkness tonight"), "None", "The sky does not get dark.", sub
    first, last = dark[0][0], dark[-1][1]
    whole = f.get("sun_state") == "polar_night" and first <= f["night_start"] and last >= f["night_end"]
    span = "dark all day" if whole else f"dark {clock(first)} to {clock(last)}"
    length = f"{duration(sum(b - a for a, b in dark))} of darkness"
    ahead = [s for s in dark if s[1] > now]
    if not ahead:
        return note or "Darkness is over", "Over", span, length
    if ahead[0][0] <= now:
        return (f"{word} dark for another" if fallback else "Dark for another"), duration(ahead[0][1] - now), span, \
            note or length
    wait = ahead[0][0] - now
    sunset = _num(f.get("sunset"))
    if sunset is not None and now < sunset and wait > 8 * HOUR:        # by day, long before: the time, not a countdown
        return f"Tonight: {word.lower()} dark from", clock(first), span, note or length
    return (f"{word} darkness in"), duration(wait), span, note or length


def _moon(f: Mapping[str, Any], now: float, clock: _Clock, dark: Any) -> Moon:
    events = sorted((float(f[k]), w) for k, w in (("moonrise", "rises"), ("moonset", "sets"))
                    if _num(f.get(k)) is not None and f[k] > now)
    event, text = (events[0][1], clock(events[0][0])) if events else ("", "")
    free = _spans(f.get("moonfree"))
    if not dark:
        value, note = "-", "no darkness"
    elif not free:
        value, note = "none", "the Moon is up all the dark"
    else:
        value = duration(sum(b - a for a, b in free))
        note = "all the dark" if sum(b - a for a, b in free) >= sum(b - a for a, b in dark) - 60 \
            else f"from {clock(free[0][0])}"
    return Moon(int(_num(f.get("moon_lit")) or 0), bool(f.get("moon_waxing")), clean(f.get("moon_name") or "Moon", 24),
                event, text, value, note)


def _objects(f: Mapping[str, Any], pinned: tuple[str, ...], clock: _Clock, dark: Any) -> tuple[list[Series], list[Row]]:
    targets = [t for t in f.get("targets") or () if isinstance(t, Mapping) and t.get("id")]
    planets = [p for p in f.get("planets") or () if isinstance(p, Mapping) and p.get("id")]
    by_id = {str(t["id"]).replace(" ", "").upper(): t for t in targets}
    chosen = [by_id[k] for k in (p.replace(" ", "").upper() for p in pinned) if k in by_id]
    if not chosen:      # the first of the source's list that the night has something of
        chosen = ([t for t in targets if (_num(t.get("hours")) or 0) > 0] or targets)[:5]
    colours = {str(t["id"]): i for i, t in enumerate(chosen[:5])}
    order = {n: i for i, n in enumerate(PLANET_ORDER)}
    up = sorted((p for p in planets if (_num(p.get("hours")) or 0) > 0), key=lambda p: order.get(str(p["id"]), 9))
    planet = up[0] if up else None
    series: list[Series] = []
    moon = _curve(f.get("moon_curve"))
    if moon:
        series.append(Series("Moon", "moon", -1, *moon))
    if planet is not None and (c := _curve(planet.get("curve"))):
        series.append(Series(clean(planet["id"], 24), "planet", -1, *c))
    for t in chosen[:5]:
        if c := _curve(t.get("curve")):
            series.append(Series(clean(t["id"], 24), "target", colours[str(t["id"])], *c))
    rows: list[Row] = []
    for kind, o in [("target", t) for t in targets] + [("planet", p) for p in planets]:
        hours, best = _num(o.get("hours")) or 0.0, _num(o.get("best"))
        if hours <= 0 or best is None or not dark:
            continue
        ident = str(o["id"])
        colour = colours.get(ident, -1) if kind == "target" else -1
        drawn = (kind == "target" and ident in colours) or (planet is not None and o is planet)
        rows.append(Row(clean(ident, 24), clean(o.get("name") if kind == "target" and o.get("name") else
                                                (o.get("type") or "") if kind == "target" else "planet", 40),
                        clean(o.get("const"), 4), kind, colour, drawn, best, clock(best),
                        int(_num(o.get("best_alt")) or 0), clock(_num(o.get("start"))), clock(_num(o.get("end"))),
                        hours, int(_num(o.get("moon_sep")) or 0)))
    rows.sort(key=lambda r: r.best)
    return series, rows


def altitude_series(f: Mapping[str, Any], ids: Any) -> tuple[Series, ...]:
    """The curves of the ``sky.altitude`` box: the Moon, then the targets ``ids`` in that order, each with its own
    colour."""
    out: list[Series] = []
    if moon := _curve(f.get("moon_curve")):
        out.append(Series("Moon", "moon", -1, *moon))
    by_id = {str(t["id"]): t for t in f.get("targets") or () if isinstance(t, Mapping) and t.get("id")}
    for i, ident in enumerate(ids):
        if c := _curve(by_id.get(str(ident), {}).get("curve")):
            out.append(Series(clean(ident, 24), "target", i, *c))
    return tuple(out)


# ---- the conditions ------------------------------------------------------------------------------------------------


def _quality(v: float | None, at_0: float, at_1: float) -> float | None:
    return None if v is None else max(0.0, min(1.0, (v - at_0) / ((at_1 - at_0) or 1)))


def _column(hourly: Mapping[str, Any], name: str) -> list[Any]:
    col = hourly.get(name)
    return list(col) if isinstance(col, (list, tuple)) else []


def _why(i: int, hourly: Mapping[str, Any], limits: Mapping[str, Any]) -> list[str]:
    """Which limits hour ``i`` is over: cloud, wind, dew, seeing; ["no forecast"] when a value is missing."""
    out, unknown = [], False
    for word, key, limit, over in (("cloud", "cloud", "max_cloud", lambda v, m: v > m),
                                   ("wind", "wind", "max_wind", lambda v, m: v > m),
                                   ("dew", "margin", "min_dew_margin", lambda v, m: v < m)):
        col, lim = _column(hourly, key), _num(limits.get(limit))
        v = _num(col[i]) if i < len(col) else None
        if v is None:
            unknown = True
        elif lim is not None and over(v, lim):
            out.append(word)
    if _num(limits.get("max_seeing")) is not None:
        col = _column(hourly, "seeing_arcsec")
        pair = col[i] if i < len(col) else None
        if not pair:
            unknown = True
        elif pair[1] is None or pair[1] > limits["max_seeing"]:
            out.append("seeing")
    return out or (["no forecast"] if unknown else [])


def _cells(times: list[int], index: Mapping[int, int], col: list[Any], fmt: Any, quality: Any,
           warn: Any = None) -> tuple[Cell, ...]:
    out = []
    for t in times:
        i = index.get(t)
        v = col[i] if i is not None and i < len(col) else None
        if v is None or (not isinstance(v, (list, tuple)) and _num(v) is None):
            out.append(Cell(t, "?", None))
            continue
        out.append(Cell(t, fmt(v), quality(v), bool(warn(v)) if warn else False))
    return tuple(out)


def _arcsec(v: Any) -> str:
    lo, hi = (list(v) + [None, None])[:2]
    if _num(hi) is None:
        return f">{lo:g}" if _num(lo) is not None else "?"
    return f"{'<' if lo is None else ''}{hi:.1f}"


def conditions(view: Any, now: float, t0: float, t1: float, dark: Any, clock: _Clock, *, full: bool = False) -> Cond:
    """``full`` (the ``skycast`` boxes): the jet stream also beside a seeing provider, and every value past a limit is
    marked, not only the dew margin."""
    if view is None:
        return Cond("missing", "there is no source with this id")
    f = view.facts
    hourly = f.get("hourly")
    if not isinstance(hourly, Mapping) or not _column(hourly, "t"):
        failed = view.status.state.value != "fresh" and view.status.last_ok is None
        return Cond("missing", "no forecast yet: the conditions source cannot be read" if failed
                    and view.status.state.value != "stale" else "no forecast yet" if view.status.last_ok is None
                    else "the conditions source is not a skycast source")
    updated = _num(f.get("updated"))
    age = "" if updated is None else max(0, now - updated)
    old = view.status.state.value != "fresh" or (age != "" and age > OLD_AFTER)
    age_text = "" if age == "" else f"{int(age // 60)} min old" if age < 2 * HOUR else f"{int(age // HOUR)} h old"
    index = {int(t): i for i, t in enumerate(_column(hourly, "t")) if _num(t) is not None}
    first = int(t0 // HOUR) * HOUR
    times = [t for t in range(first, int(t1), HOUR) if min(t + HOUR, t1) - max(t, t0) >= HOUR / 3]
    limits = f.get("limits") if isinstance(f.get("limits"), Mapping) else {}
    provider = str(f.get("seeing_from") or "")
    wind_unit, temp_unit = clean(f.get("wind_unit"), 6), clean(f.get("temp_unit"), 2)
    max_wind = _num(limits.get("max_wind")) or 20.0
    min_dew = _num(limits.get("min_dew_margin"))
    dew_scale = max(1.0, 5 * (min_dew or 1.0))

    def whole(v: Any) -> str:
        return f"{v:.0f}"

    def over(limit: str) -> Any:
        lim = _num(limits.get(limit)) if full else None
        if lim is None:
            return None
        if limit == "max_seeing":
            return lambda v: v[1] is None or v[1] > lim
        return lambda v: v > lim

    rows = [("Cloud", "%", _cells(times, index, _column(hourly, "cloud"), whole, lambda v: _quality(v, 100, 0),
                                  over("max_cloud")))]
    if provider == "7timer":
        rows.append(("Seeing", "arcsec, at most", _cells(times, index, _column(hourly, "seeing_arcsec"), _arcsec,
                     lambda v: _quality(v[1] if v[1] is not None else 3.5, 3.2, 1.0), over("max_seeing"))))
        rows.append(("Transparency", "1-8, 1 = best", _cells(times, index, _column(hourly, "transparency"), whole,
                     lambda v: _quality(v, 8, 1))))
    elif provider == "geomet":
        rows.append(("Seeing", "0-5, 5 = best", _cells(times, index, _column(hourly, "seeing_index"), whole,
                     lambda v: _quality(v, 0, 5))))
        rows.append(("Transparency", "0-5, 5 = best", _cells(times, index, _column(hourly, "transparency"), whole,
                     lambda v: _quality(v, 0, 5))))
    if full or provider not in ("7timer", "geomet"):    # no seeing provider: the wind high up, said to be that
        top = {"m/s": 55.0, "mph": 125.0, "kn": 108.0}.get(wind_unit, 200.0)
        rows.append(("Jet stream", f"{wind_unit} at 250 hPa", _cells(times, index, _column(hourly, "jet"), whole,
                     lambda v: _quality(v, top, 0))))
    rows.append(("Wind", wind_unit, _cells(times, index, _column(hourly, "wind"), whole,
                 lambda v: _quality(v, 2 * max_wind, 0), over("max_wind"))))
    rows.append(("Dew margin", f"°{temp_unit}", _cells(times, index, _column(hourly, "margin"), lambda v: f"{v:.1f}",
                 lambda v: _quality(v, 0, dew_scale), None if min_dew is None else lambda v: v < min_dew)))

    good_hours = _spans([[s.get("start"), s.get("end")] for s in f.get("good") or () if isinstance(s, Mapping)])
    good = [(a, b) for a, b in intersect(dark, good_hours) if b - a >= GOOD_MIN]
    # the longest stretch still ahead (what is left of it counts); when all are over, the longest that was
    ahead = [s for s in good if s[1] > now]
    past = bool(good) and not ahead
    best = max(ahead or good, key=lambda s: s[1] - (max(s[0], now) if ahead else s[0]), default=None)
    words = ["dark", "clear"]
    if _num(limits.get("max_seeing")) is not None:
        words.append("steady")
    words += ["calm", "dry"]

    def whys(a: float, b: float) -> list[list[str]]:
        return [_why(index[t], hourly, limits) if t in index else ["no forecast"]
                for t in range(int(a // HOUR) * HOUR, int(math.ceil(b)), HOUR)]

    end = ""
    if not dark:
        verdict = "no darkness tonight"
    elif best is not None:
        verdict = f"{'WAS GOOD' if past else 'GOOD'}  {clock(best[0])} to {clock(best[1])}  ·  {', '.join(words)}"
        after = [(max(a, best[1]), b) for a, b in dark if b > best[1]]
        seen: list[str] = []
        for a, b in after:
            for reasons in whys(a, b):
                seen += [r for r in reasons if r not in seen]
        end = ", then ".join(seen[:3]) if seen else "until the dark ends" if not after else ""
    else:
        count: dict[str, int] = {}
        for a, b in dark:
            for reasons in whys(a, b):
                for r in reasons:
                    count[r] = count.get(r, 0) + 1
        bad = sorted((r for r in count if r != "no forecast"), key=lambda r: -count[r])
        text = {"cloud": "too much cloud", "wind": "too windy", "dew": "dew", "seeing": "poor seeing"}
        if bad:
            verdict = "not tonight: " + ", ".join(text[r] for r in bad[:2])
        elif count:
            verdict = "no forecast for the dark hours"
        else:
            verdict = "no stretch of half an hour within your limits"
    if old:
        verdict = f"old forecast ({age_text or 'not updated'}):  {verdict}"
    return Cond("ok", "", old, age_text, tuple(rows), tuple(good), best, verdict, end, past)


# ---- the pills -------------------------------------------------------------------------------------------------------


def _pills(cond_view: Any, sats: Any, space: Any, now: float, t1: float, clock: _Clock) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if cond_view is not None and cond_view.status.state.value == "fresh":
        dew = next((i for i in cond_view.items if i.key == "dew" and i.severity.label == "warn"), None)
        if dew is not None:             # only with the source's opt-in ``dew_warn``
            f = cond_view.facts
            hourly, limit = f.get("hourly") or {}, _num((f.get("limits") or {}).get("min_dew_margin"))
            at = next((t for t, m in zip(_column(hourly, "t"), _column(hourly, "margin"))
                       if limit is not None and _num(m) is not None and m < limit and t + HOUR > now), None)
            if at is None or at < t1:        # dew after the night is nobody's concern here
                out.append(("warn", "Dew likely" if at is None else "Dew likely now" if at <= now
                        else f"Dew likely from {clock(at)}"))
    if space is not None and space.status.state.value == "fresh":
        kp = next((i for i in space.items if i.key == "space/kp"), None)
        if kp is not None:
            try:
                value = float(kp.labels.get("kp") or 0)
            except ValueError:
                value = 0.0
            level = kp.severity.label
            if level in ("warn", "crit") or value >= 5:         # the source's limit, else a geomagnetic storm
                out.append((level if level in ("warn", "crit") else "info", f"Kp {value:.0f}: aurora activity"))
    if sats is not None and sats.status.state.value == "fresh":
        visible = sorted((p for p in sats.facts.get("passes") or () if isinstance(p, Mapping) and p.get("visible")
                          and _num(p.get("set")) is not None and _num(p.get("rise")) is not None
                          and _num(p.get("peak")) is not None and p["set"] > now and p["rise"] < t1),
                         key=lambda p: p["rise"])
        if visible:
            p = visible[0]
            name = "ISS" if p.get("norad") == ISS else clean(str(p.get("name") or "").split("(")[0], 16)
            out.append(("info", f"{name} {clock(p['rise'])} max {_num(p.get('max_el')) or 0:.0f}°"))
    rank = {"crit": 0, "warn": 1, "info": 2}
    return sorted(out, key=lambda p: rank.get(p[0], 3))


# ---- the model ---------------------------------------------------------------------------------------------------------


def build(view: Any, t: float, *, companions: Mapping[str, Any] | None = None, named: Any = (), tz: str = "",
          server_tz: str = "UTC", hour_format: str = "24h", pinned: tuple[str, ...] = ()) -> Model:
    """``companions``: the views of the named companion sources (``None`` for one that is not there); ``named``: which
    companion options the page gives."""
    companions = companions or {}
    facts = view.facts if view is not None else {}
    zone_name = tz or str(facts.get("tz") or "") or server_tz
    clock = _Clock(zone(zone_name), hour_format == "12h")
    now = int(t // 60) * 60
    local = datetime.fromtimestamp(now, clock.tz)
    base: dict[str, Any] = dict(clock=clock(now), weekday=local.strftime("%A"), date=f"{local.day} {local.strftime('%B %Y')}",
                                tz=clean(zone_name, 32), twelve=clock.twelve, now=now)
    if view is None:
        return Model(reason="there is no source with this id", live=False, state_word="source not found", **base)
    state = view.status.state.value
    live = state == "fresh" and view.status.last_ok is not None
    state_word = "" if live else {"auth_failed": "sign-in failed", "failed": "source cannot be read"}.get(
        state, "waiting for data" if view.status.last_ok is None else "data is stale")
    if "night_start" not in facts or "dark_kind" not in facts:
        if "night_start" not in facts and not live:
            error = str(view.status.last_error or "")
            reason = "the sky source has no position: set its 'location' secret" if "location" in error \
                else "the sky source cannot be read" if state in ("failed", "auth_failed") else "waiting for the first data"
            if "location" in error:
                state_word = "no position set"
            elif state not in ("failed", "auth_failed"):
                state_word = "waiting for data"
        else:
            reason, state_word = "this is not a sky source", "not a sky source"
        return Model(reason=reason, live=False, state_word=state_word, **base)
    start, end = float(facts["night_start"]), float(facts.get("night_end", facts["night_start"] + 24 * HOUR))
    if not live and t >= end:
        return Model(reason="the sky data is from an earlier night", live=False, state_word=state_word, **base)
    sunset, sunrise = _num(facts.get("sunset")), _num(facts.get("sunrise"))
    a, b = (sunset - HOUR, sunrise + HOUR) if sunset is not None and sunrise is not None else (start, end)
    t0, t1 = int(a // 600) * 600, int(math.ceil(b / 600)) * 600
    dark = _spans(facts.get("dark"))
    head, big, line, sub = _hero(facts, dark, t, clock)
    moon = _moon(facts, t, clock, dark)
    series, rows = _objects(facts, pinned, clock, dark)
    events = tuple((k, float(facts[k]), clock(facts[k])) for k in EVENTS if _num(facts.get(k)) is not None)

    ticks: list[tuple[float, str]] = []
    every = 2 if t1 - t0 <= 18 * HOUR else 4
    q = math.ceil(t0 / 900) * 900                    # not every zone is whole hours from UTC
    while q <= t1:
        d = datetime.fromtimestamp(q, clock.tz)
        if d.minute == 0 and d.hour % every == 0:
            ticks.append((float(q), clock.hour(q)))
        q += 900

    cond_view = companions.get("conditions")
    cond = conditions(cond_view, t, t0, t1, dark, clock) if "conditions" in named else Cond()

    strip = []
    if dark:
        word = "DARK" if facts.get("dark_kind") != "nautical" else "NAUTICAL DARK"
        strip.append(f"{word} {clock(dark[0][0])}-{clock(dark[-1][1])}")
    else:
        strip.append("NO DARKNESS")
    strip.append(f"MOON {moon.lit}%" + (f" {moon.event.upper()} {moon.event_text}" if moon.event else ""))
    if cond.state == "ok" and cond_view is not None:
        # the values of the middle of the best stretch (else of this hour)
        f = cond_view.facts
        hourly = f.get("hourly") or {}
        mid = (cond.best[0] + cond.best[1]) / 2 if cond.best and not cond.past else t
        i = next((i for i, h in enumerate(_column(hourly, "t")) if _num(h) is not None and h <= mid < h + HOUR), None)

        def value(key: str) -> Any:
            col = _column(hourly, key)
            return col[i] if i is not None and i < len(col) else None

        if _num(value("cloud")) is not None:
            strip.append(f"CLOUD {value('cloud'):.0f}%")
        if value("seeing_arcsec"):
            strip.append(f'SEEING {_arcsec(value("seeing_arcsec"))}"')
        if _num(value("wind")) is not None and not clock.twelve:     # 12 hour times need the room
            strip.append(f"WIND {value('wind'):.0f} {clean(f.get('wind_unit'), 6)}")
        if cond.best and not cond.old and not cond.past:
            strip.append(f"BEST {clock(cond.best[0])}-{clock(cond.best[1])}")

    info = [clean(facts.get("name") or "Sky", 24)]
    if cond.state == "ok" and cond.age:
        info.append(f"sky forecast {cond.age}")
    info.append(f"times {base['tz']}")
    alarms = _pills(cond_view if "conditions" in named else None,
                    companions.get("satellites") if "satellites" in named else None,
                    companions.get("space") if "space" in named else None, t, t1, clock)
    return Model(**base, live=live, state_word=state_word, name=info[0], info="  ·  ".join(info), t0=t0, t1=t1, events=events,
                 levels=_levels(facts, dark, t0, t1), dark=dark, dark_kind=str(facts.get("dark_kind")),
                 min_alt=float(_num(facts.get("min_altitude")) if _num(facts.get("min_altitude")) is not None else 30),
                 head=head, big=big, line=line, sub=sub, moon=moon, series=tuple(series), rows=tuple(rows),
                 ticks=tuple(ticks), cond=cond, strip="   ".join(strip), alarms=tuple(alarms))


# ---- the ``sky.planets`` box -----------------------------------------------------------------------------------------

Spans = tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Planet:
    name: str
    up: Spans                       # above the horizon
    high: Spans                     # above the lowest useful altitude
    best: float | None              # None: not up at its best
    best_text: str
    alt: int
    rise_text: str
    set_text: str
    observable: bool                # dark and high enough at some time of the night


def _spans_above(curve: tuple[int, int, tuple[float, ...]], limit: float, a: float, b: float) -> Spans:
    """Where the curve is above ``limit`` within ``a`` .. ``b``, the crossings between two samples interpolated."""
    t0, step, alt = curve
    out: list[tuple[float, float]] = []
    start = float(t0) if alt[0] > limit else None
    for i, (x, y) in enumerate(zip(alt, alt[1:])):
        if (x > limit) == (y > limit):
            continue
        t = float(round((t0 + (i + (limit - x) / (y - x)) * step) / 60) * 60)
        if y > limit:
            start = t
        elif start is not None:
            out.append((start, t))
            start = None
    if start is not None:
        out.append((start, float(t0 + (len(alt) - 1) * step)))
    return tuple((max(x, a), min(y, b)) for x, y in out if min(y, b) > max(x, a))


def planet_rows(f: Mapping[str, Any], m: Model) -> tuple[Planet, ...]:
    """The planets of the ``sky.planets`` box over the time axis of ``m``, in the order of its text version."""
    clock = _Clock(zone(m.tz), m.twelve)
    found = [p for p in f.get("planets") or () if isinstance(p, Mapping) and p.get("id")]
    out = []
    for p in sorted(found, key=lambda p: ((_num(p.get("hours")) or 0) <= 0, _num(p.get("best")) or 0)):
        curve = _curve(p.get("curve"))
        alt = int(_num(p.get("best_alt")) or 0)
        best = _num(p.get("best")) if alt > 0 else None
        out.append(Planet(clean(p.get("name") or p["id"], 24),
                          _spans_above(curve, 0.0, m.t0, m.t1) if curve else (),
                          _spans_above(curve, m.min_alt, m.t0, m.t1) if curve else (),
                          best, "-" if best is None else clock(best), alt, clock(_num(p.get("rise"))),
                          clock(_num(p.get("set"))), (_num(p.get("hours")) or 0) > 0))
    return tuple(out)


def jupiter_moons(f: Mapping[str, Any]) -> tuple[tuple[str, float, bool], ...]:
    """(name, distance from Jupiter in its radii, west positive; behind it) when Jupiter is one of the planets."""
    if not any(isinstance(p, Mapping) and p.get("id") == "Jupiter" for p in f.get("planets") or ()):
        return ()
    return tuple((clean(m.get("name"), 12), float(_num(m.get("x")) or 0.0), bool(m.get("hidden")))
                 for m in f.get("jupiter_moons") or () if isinstance(m, Mapping))
