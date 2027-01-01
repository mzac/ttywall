"""What the Field and garden page shows (#817), read from a ``garden`` source. Hashable, so a part of the picture is
drawn again only when its values change. A source that is not fresh keeps the past (water balance, degree days) and
shows no current value. Pure: no Pillow, no I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.core.messages import clean
from ttywall.core.state import SourceState

HOURS = 36


def num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def zone(name: Any) -> ZoneInfo:
    try:
        return ZoneInfo(str(name))
    except Exception:   # noqa: BLE001 a bad name from a source: UTC
        return ZoneInfo("UTC")


def clock(d: datetime, hf: str) -> str:
    if hf != "12h":
        return f"{d:%H:%M}"
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def hour_word(d: datetime, hf: str) -> str:
    return f"{d:%H}" if hf != "12h" else f"{d.hour % 12 or 12} {'AM' if d.hour < 12 else 'PM'}"


def amount(v: float) -> str:
    """A number without its sign, no decimals."""
    return f"{abs(v):.0f}"


def signed(v: float) -> str:
    n = amount(v)
    return n if n == "0" else ("−" if v < 0 else "+") + n


def degrees(v: float | None, digits: int = 0) -> str:
    if v is None:
        return "–"
    s = f"{abs(v):.{digits}f}"
    return ("−" if v < 0 and float(s) else "") + s


def near(v: float | None, limit: float) -> str:
    """A temperature with a decimal near its limit, where "0" would not say on which side it is."""
    return degrees(v, 1 if v is not None and abs(v - limit) < 1 else 0)


@dataclass(frozen=True)
class Layer:
    top: int
    bottom: int
    temp: float | None
    moisture: float | None
    temp_sensor: bool = False
    moisture_sensor: bool = False
    word: str = ""                  # "dry", "moist", "wet": only with the user's thresholds


@dataclass(frozen=True)
class Night:
    start: float = 0.0
    end: float = 0.0
    air: tuple[tuple[float, float], ...] = ()
    ground: tuple[tuple[float, float], ...] = ()
    low: float | None = None
    low_when: str = ""
    ground_low: float | None = None
    frost: bool = False
    ground_frost: bool = False
    below: float = 0.0
    ground_below: float = 0.0
    window: str = ""                # "18:00 to 09:00"

    @property
    def word(self) -> str:
        if self.low is None:
            return "NOT KNOWN"
        return "FROST LIKELY" if self.frost else "GROUND FROST" if self.ground_frost else "NO FROST"


@dataclass(frozen=True)
class Water:
    days: tuple[tuple[str, float | None, float | None], ...] = ()      # (weekday letter, rain, evaporated)
    count: int = 7
    rain: float | None = None
    et0: float | None = None
    balance: float | None = None
    missing: int = 0
    next_rain: str = ""
    deficit: float | None = None

    @property
    def sentence(self) -> str:
        if self.balance is None:
            return f"{self.count} days: not known"
        n = amount(self.balance)
        word = "even" if n == "0" else f"{n} mm {'short' if self.balance < 0 else 'over'}"
        return f"{self.count} days: {word}"


@dataclass(frozen=True)
class Hour:
    t: float
    label: str                      # "06" at every sixth local hour, else ""
    day: str                        # the weekday at midnight
    rain: float | None
    wind: float | None
    calm: bool
    dry: bool
    short: str                      # the hour, for the span of a window
    end_short: str = ""


@dataclass(frozen=True)
class Degrees:
    start: float = 0.0
    since: str = ""                 # "1 March"
    base: str = ""
    started: bool = False
    total: float | None = None
    today: float | None = None
    lead: int | None = None
    this: tuple[tuple[float, float], ...] = ()
    last: tuple[tuple[float, float], ...] = ()
    marks: tuple[tuple[float, str], ...] = ()
    error: str = ""

    @property
    def lead_words(self) -> str:
        if self.lead is None:
            return ""
        n = abs(self.lead)
        if not n:
            return "as last year on this day"
        return f"{n} day{'s' if n != 1 else ''} {'ahead of' if self.lead > 0 else 'behind'} last year"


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
    reason: str = ""                                    # why there is nothing to show
    air: float | None = None
    layers: tuple[Layer, ...] = ()
    night: Night = Night()
    water: Water = Water()
    hours: tuple[Hour, ...] = ()
    rule: str = ""
    max_wind: float = -1.0
    gdd: Degrees = Degrees()
    silent: str = ""


def _layers(f: Mapping[str, Any], fresh: bool) -> tuple[Layer, ...]:
    dry, wet = num(f.get("dry_below")), num(f.get("wet_above"))
    out = []
    for r in list(f.get("layers") or [])[:4]:
        m = num(r.get("moisture")) if fresh else None
        word = ""
        if m is not None and (dry is not None or wet is not None):
            word = "dry" if dry is not None and m < dry else "wet" if wet is not None and m >= wet else "moist"
        out.append(Layer(int(num(r.get("from")) or 0), int(num(r.get("to")) or 0),
                         num(r.get("temp")) if fresh else None, m, bool(r.get("temp_sensor")),
                         bool(r.get("moisture_sensor")), word))
    return tuple(out)


def _night(f: Mapping[str, Any], now: float, tz: ZoneInfo, hf: str, fresh: bool) -> Night:
    n = f.get("night") or {}
    start, end = num(n.get("from")) or 0.0, num(n.get("to")) or 0.0
    window = f"{clock(datetime.fromtimestamp(start, tz), hf)} to {clock(datetime.fromtimestamp(end, tz), hf)}"
    if not fresh or now > end:
        return Night(window=window)
    low, at = num(n.get("low")), num(n.get("low_at"))

    def line(key: str) -> tuple[tuple[float, float], ...]:
        return tuple((float(p[0]), float(p[1])) for p in list(n.get(key) or [])[:48]
                     if num(p[0]) is not None and num(p[1]) is not None)

    return Night(start, end, line("air"), line("ground"), low,
                 clock(datetime.fromtimestamp(at, tz), hf) if at else "", num(n.get("ground_low")),
                 f.get("frost") is True, f.get("ground_frost") is True, num(f.get("frost_below")) or 0.0,
                 num(f.get("ground_frost_below")) or 0.0, window)


def _water(f: Mapping[str, Any], now: float, tz: ZoneInfo, hf: str, fresh: bool) -> Water:
    w = f.get("water") or {}
    days = []
    for r in list(w.get("days") or [])[-14:]:
        try:
            letter = f"{date.fromisoformat(str(r.get('date'))):%a}"[0]
        except ValueError:
            letter = "?"
        days.append((letter, num(r.get("rain")), num(r.get("et0"))))
    when = ""
    t = num(f.get("next_rain"))
    if fresh and t is not None and t + 3600 > now:
        d = datetime.fromtimestamp(t, tz)
        today = datetime.fromtimestamp(now, tz).date()
        day = "today" if d.date() == today else "tomorrow" if d.date() == today + timedelta(days=1) else f"{d:%A}"
        when = f"next rain: {day} {clock(d, hf)}"
    elif fresh:
        when = "no rain in the forecast"
    return Water(tuple(days), int(num(w.get("count")) or len(days) or 7), num(w.get("rain")), num(w.get("et0")),
                 num(w.get("balance")), int(num(w.get("missing")) or 0), when, num(f.get("deficit")))


def _hours(f: Mapping[str, Any], now: float, tz: ZoneInfo, hf: str, fresh: bool) -> tuple[Hour, ...]:
    if not fresh:
        return ()
    out = []
    for r in list(f.get("hours") or [])[:HOURS]:
        t = num(r.get("t"))
        if t is None or t + 3600 <= now:
            continue
        d = datetime.fromtimestamp(t, tz)
        end = datetime.fromtimestamp(t + 3600, tz)
        out.append(Hour(t, hour_word(d, hf) if d.hour % 6 == 0 and len(out) > 2 else "",
                        f"{d:%A}" if d.hour == 0 else "", num(r.get("rain")), num(r.get("wind")),
                        r.get("calm") is True, r.get("dry") is True, hour_word(d, hf), hour_word(end, hf)))
    return tuple(out)


def _degrees(f: Mapping[str, Any], tz: ZoneInfo) -> Degrees:
    g = f.get("gdd") or {}
    try:
        start = date.fromisoformat(str(g.get("start")))
    except ValueError:
        return Degrees()
    at = lambda i: datetime.combine(start + timedelta(days=i), time(), tz).timestamp()  # noqa: E731
    this = tuple((at(i), float(v)) for i, v in enumerate(list(g.get("this") or [])[:400]) if num(v) is not None)
    last = tuple((at(i), float(v)) for i, v in enumerate(list(g.get("last") or [])[:len(this)]) if num(v) is not None)
    base = num(g.get("base"))
    lead = g.get("lead")
    return Degrees(at(0), f"{start.day} {start:%B}", "" if base is None else f"{base:g}", bool(this) or
                   g.get("total") is not None, num(g.get("total")), num(g.get("today")),
                   lead if isinstance(lead, int) else None, this, last,
                   tuple((float(m["at"]), clean(m.get("name"), 20)) for m in list(g.get("marks") or [])[:6]
                         if num(m.get("at")) is not None), clean(g.get("error"), 80))


def _spans(hours: tuple[Hour, ...], key: str) -> str:
    """The first run of yes in the strip: ``17-21``."""
    for i, h in enumerate(hours):
        if getattr(h, key):
            j = i
            while j + 1 < len(hours) and getattr(hours[j + 1], key):
                j += 1
            return f"{h.short}-{hours[j].end_short}"
    return ""


def build(view: Any, t: float, options: Mapping[str, Any]) -> Model:
    """``view``: the garden source (None: there is no such source)."""
    now = t // 60 * 60
    f: Mapping[str, Any] = {} if view is None else view.facts
    tz = zone(f.get("tz") or options.get("server_tz") or "UTC")
    hf = "12h" if options.get("hour_format") == "12h" else "24h"
    state = None if view is None else view.status.state
    fresh = state is SourceState.FRESH
    live_word = "" if fresh else {SourceState.FAILED: "Failed", SourceState.AUTH_FAILED: "Failed"}.get(state, "Stale")
    title = options.get("title") or "Field and garden"
    base = dict(title=title, tz=tz.key, hour_format=hf, now=now, live=fresh, live_word=live_word)
    if not f.get("layers") or not isinstance(f.get("water"), Mapping):
        error = "" if view is None else clean(view.status.last_error or "", 120)
        if view is None:
            reason = "source not found"
        elif f and "layers" not in f:
            reason = "not a garden source"
        else:
            reason = error or "waiting for data"
        if reason == "waiting for data":
            return Model(info="", strip="", pills=(), reason=reason, **{**base, "live_word": "Waiting"})
        return Model(info="", strip="", pills=(("unknown", "no data"),), reason=reason,
                     **{**base, "live": False, "live_word": "No data"})
    layers = _layers(f, fresh)
    night = _night(f, now, tz, hf, fresh)
    water = _water(f, now, tz, hf, fresh)
    hours = _hours(f, now, tz, hf, fresh)
    gdd = _degrees(f, tz)
    read = num(f.get("read"))
    when = ""
    if read is not None:
        d = datetime.fromtimestamp(read, tz)
        when = clock(d, hf) if d.date() == datetime.fromtimestamp(now, tz).date() else f"{d.day} {d:%b} {clock(d, hf)}"
    probes = int(num(f.get("probes")) or 0)
    info = "  ·  ".join(x for x in (
        clean(f.get("place"), 40), f"weather model, read {when}" if when else "weather model",
        f"{probes} probe value{'s' if probes != 1 else ''}" if probes else "") if x)
    parts = []
    if water.balance is not None:
        parts.append(f"{water.count} DAYS {signed(water.balance)} mm")
    soil = int(num(f.get("soil_layer")) or 0)
    if 0 <= soil < len(layers) and layers[soil].temp is not None:
        moist = layers[soil].moisture
        parts.append(f"SOIL 6 cm {degrees(layers[soil].temp)}°C" + ("" if moist is None else f" {moist:.0f}%"))
    if night.low is not None:
        parts.append(f"FROST TONIGHT {'YES' if night.frost or night.ground_frost else 'NO'}  LOW "
                     f"{near(night.low, night.below)}°C")
    calm = _spans(hours, "calm")
    if calm:
        parts.append(f"DRY AND CALM {calm}")
    if gdd.total is not None:
        parts.append(f"GDD {gdd.total:.0f}")
    pills = [("unknown", "data is old")] if not fresh else []
    for item in sorted(view.problems, key=lambda i: -int(i.severity)):
        pills.append((item.severity.label, clean(f"{item.title}", 40)))
    rule = f.get("window") or {}
    wind, after = num(rule.get("max_wind")), num(rule.get("dry_after"))
    text = "" if wind is None or after is None else \
        f"dry and calm: daylight, wind up to {wind:g} km/h, then {after:g} h dry"
    return Model(info=info, strip="   ".join(parts), pills=tuple(pills[:6]), air=num(f.get("air")) if fresh else None,
                 layers=layers, night=night, water=water, hours=hours, rule=text,
                 max_wind=-1.0 if wind is None else wind, gdd=gdd,
                 silent=clean(f.get("probes_silent"), 60) if fresh else "", **base)
