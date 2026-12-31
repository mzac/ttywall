"""What the energy page and box show (#743), read from the facts, items and ``day.*`` series of an ``energy``,
``enphase``, ``fronius``, ``p1``, ``shelly_em``, ``solaredge`` or ``victron`` source (used by ``render/gfx/energy.py``). Hashable, so a picture is drawn
again only when it changes. Pure: no Pillow, no I/O.

Power is in kW (grid positive = import, battery positive = charging), energy in kWh. The day's curve is placed on the
local day: ``x`` = 0..1 from local midnight to the next one, which is 23 or 25 hours long when the clocks change."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

IDLE_KW = 0.03                  # below this a link counts as idle
BUCKET = 300.0                  # seconds of one point of the day series
SERIES = ("pv", "load", "grid", "battery")
PX_STEPS = (40, 30, 25, 20, 15, 10, 8, 5, 4, 2)
MAX_PORT_PX = 120.0             # widest ribbon bundle of the automatic scale

Points = tuple[tuple[float, float], ...]        # (x, kW)


@dataclass(frozen=True)
class Flow:
    a: str                      # "pv" | "bat" | "grid"
    b: str                      # "house" | "bat" | "grid"
    kw: float


@dataclass(frozen=True)
class Now:
    pv: float | None = None
    load: float | None = None
    grid: float | None = None
    bat: float | None = None
    soc: float | None = None
    has_pv: bool = False        # the source measures it (now, or earlier in the day)
    has_load: bool = False
    has_grid: bool = False
    has_bat: bool = False
    outage: bool = False
    why: str = ""               # the outage's cause, from the grid item
    since: str = ""             # "19:05"
    grid_level: str = "ok"
    bat_level: str = "ok"


@dataclass(frozen=True)
class Today:
    pv: float | None = None
    load: float | None = None
    imp: float | None = None
    exp: float | None = None
    sufficiency: float | None = None
    consumption: float | None = None

    @property
    def empty(self) -> bool:
        return all(v is None for v in (self.pv, self.load, self.imp, self.exp, self.sufficiency, self.consumption))


@dataclass(frozen=True)
class Day:
    pv: tuple[Points, ...] = ()                 # segments (a gap in the data breaks the line)
    load: tuple[Points, ...] = ()
    grid: tuple[Points, ...] = ()
    battery: tuple[Points, ...] = ()
    yesterday: tuple[Points, ...] = ()          # yesterday's solar
    outages: tuple[tuple[float, float], ...] = ()
    hours: tuple[tuple[float, str], ...] = ()
    now: float = 0.0
    peak_pv: tuple[float, str] | None = None
    peak_load: tuple[float, str] | None = None
    peak: float = 0.0                           # largest solar or house value of both days
    peak_signed: float = 0.0                    # largest grid or battery value, either way

    @property
    def empty(self) -> bool:
        return not (self.pv or self.load or self.grid or self.battery or self.yesterday)


@dataclass(frozen=True)
class Model:
    state: str                  # "" = current; else a short word why there is nothing current
    reason: str                 # the same in a sentence
    clock: str
    weekday: str
    date: str
    source: str
    kind: str                   # plugin type, "" when unknown
    age: int | None             # seconds since the last update, in steps of 10
    now: Now
    today: Today
    day: Day
    ampm: str = ""              # 12 h: "AM" or "PM", for the page header (a box shows the clock alone)


def zone(tz: str) -> Any:
    try:
        return ZoneInfo(tz)
    except Exception:  # noqa: BLE001
        return timezone.utc


def clock_text(when: datetime, hour_format: str) -> str:
    if hour_format == "12h":
        return f"{when.hour % 12 or 12}:{when.minute:02d}"
    return f"{when.hour:02d}:{when.minute:02d}"


def text(x: Any, limit: int = 100) -> str:
    """Text from a source on one line, printable characters only."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(x or "")[:4 * limit]).split())[:limit]


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return float(v)


def _state(view: Any) -> tuple[str, str]:
    if view is None:
        return "source not found", "there is no source with this id"
    facts = view.facts
    state = view.status.state.value
    detail = next((text(i.detail) for i in view.items if i.key == "data"), "")
    if state != "fresh" or view.status.last_ok is None:
        if view.status.last_ok is None and state == "stale":
            return "waiting for data", "no data from the source yet"
        word = {"auth_failed": "sign-in failed", "failed": "cannot be read"}.get(state, "data is stale")
        return word, "the source did not update: see Sources in the web interface"
    if not facts.get("has_data"):
        if "has_data" in facts:
            return "no current data", detail or "no values from the source yet"
        return "not an energy source", "this source publishes no energy values"
    return "", ""


def _level(view: Any, key: str) -> str:
    it = view.item(key) if view is not None else None
    return it.severity.label if it is not None else "ok"


def _points(view: Any, key: str) -> list[tuple[float, float]]:
    s = view.series.get(f"day.{key}") if view is not None else None
    return list(s.points) if s is not None else []


def _segments(pts: list[tuple[float, float, float]]) -> tuple[Points, ...]:
    """``(ts, x, value)`` in time order -> line segments, broken where buckets are missing."""
    out: list[list[tuple[float, float]]] = []
    last = None
    for ts, x, v in pts:
        if last is None or ts - last > BUCKET * 2.5:
            out.append([])
        out[-1].append((round(x, 5), v))
        last = ts
    return tuple(tuple(s) for s in out)


def read_day(view: Any, t: float, tz: Any, hour_format: str) -> Day:
    today = datetime.fromtimestamp(t, tz).date()

    def midnight(d: Any) -> float:
        return datetime.combine(d, dtime(), tz).timestamp()

    mid, end, ymid = midnight(today), midnight(today + timedelta(days=1)), midnight(today - timedelta(days=1))
    span = end - mid
    xnow = min(1.0, max(0.0, (t - mid) / span))

    def stamp(ts: float) -> str:
        return clock_text(datetime.fromtimestamp(ts, tz), hour_format)

    segs: dict[str, tuple[Points, ...]] = {}
    peaks: dict[str, tuple[float, str]] = {}
    peak = peak_signed = 0.0
    for key in SERIES:
        row = []
        best: tuple[float, float] | None = None
        for ts, w in _points(view, key):
            kw = round(w / 1000.0, 3)
            if key in ("pv", "load") and ymid <= ts < end:      # yesterday's solar is drawn too
                peak = max(peak, kw)
            elif key in ("grid", "battery") and mid <= ts < end:
                peak_signed = max(peak_signed, abs(kw))
            if mid <= ts < end and ts <= t:
                row.append((ts, (min(t, ts + BUCKET / 2) - mid) / span, kw))
                if best is None or kw > best[0]:
                    best = (kw, ts)
        segs[key] = _segments(row)
        if best is not None:
            peaks[key] = (best[0], stamp(best[1]))
    ghost = []
    for ts, w in _points(view, "pv"):           # yesterday, at the same wall-clock time of today
        if ymid <= ts < mid:
            wall = datetime.fromtimestamp(ts + BUCKET / 2, tz).time()
            x = (datetime.combine(today, wall, tz).timestamp() - mid) / span
            ghost.append((x, round(w / 1000.0, 3)))
    ghost.sort()
    yesterday = _segments([(x * span, x, v) for x, v in ghost])
    bands: list[list[float]] = []
    last = None
    for ts, v in _points(view, "outage"):
        if v > 0 and mid <= ts <= t:
            a, b = (ts - mid) / span, (min(t, ts + BUCKET) - mid) / span
            if last is not None and ts - last <= BUCKET * 1.5:
                bands[-1][1] = b
            else:
                bands.append([a, b])
            last = ts
    hours = []
    for h in range(0, 25, 3):
        when = datetime.combine(today, dtime(h), tz).timestamp() if h < 24 else end
        label = f"{h % 12 or 12}{'a' if h % 24 < 12 else 'p'}" if hour_format == "12h" else f"{h:02d}"
        hours.append((round((when - mid) / span, 5), label))
    return Day(pv=segs["pv"], load=segs["load"], grid=segs["grid"], battery=segs["battery"], yesterday=yesterday,
               outages=tuple((round(a, 5), round(b, 5)) for a, b in bands), hours=tuple(hours),
               now=round(xnow, 5), peak_pv=peaks.get("pv"), peak_load=peaks.get("load"), peak=peak,
               peak_signed=peak_signed)


def read(view: Any, t: float, *, source: str = "", tz: str = "UTC", hour_format: str = "24h",
         with_day: bool = True) -> Model:
    """``view``: the source's ``SourceView`` (None: no such source). Current values only of current data."""
    zi = zone(tz)
    when = datetime.fromtimestamp(t, zi)
    state, reason = _state(view)
    facts = view.facts if view is not None else {}
    day = read_day(view, t - t % 60, zi, hour_format) if with_day and view is not None else Day()
    cur = {} if state else facts
    pv, load, grid, bat = (_num(cur.get(f"{k}_kw")) for k in SERIES)
    soc = _num(cur.get("battery_pct"))
    outage = not state and cur.get("grid_ok") == 0
    item = view.item("grid") if view is not None else None
    why = since = ""
    if outage:
        grid = 0.0
        why = text(item.detail if item is not None else "", 60).removeprefix("outage: ")
        ts = _num(facts.get("outage_since"))
        if ts is not None and ts <= t:
            began = datetime.fromtimestamp(ts, zi)
            since = clock_text(began, hour_format)
            if began.date() != when.date():
                since = f"{began.day} {began.strftime('%b')} {since}"

    def has(key: str, *names: str) -> bool:
        return any(n in facts for n in names) or bool(view is not None and view.series.get(f"day.{key}"))

    now = Now(pv=pv, load=load, grid=grid, bat=bat, soc=soc, has_pv=has("pv", "pv_kw"),
              has_load=has("load", "load_kw"), has_grid=has("grid", "grid_kw", "grid_ok"),
              has_bat=has("battery", "battery_kw", "battery_pct"), outage=outage, why=why, since=since,
              grid_level="ok" if state else _level(view, "grid"), bat_level="ok" if state else _level(view, "battery"))
    today = Today(*(_num(cur.get(k)) for k in ("pv_today_kwh", "load_today_kwh", "import_today_kwh",
                                               "export_today_kwh", "self_sufficiency_pct", "self_consumption_pct")))
    age = None
    if view is not None and view.status.last_ok is not None:
        age = max(0, int((t - view.status.last_ok) // 10) * 10)
    return Model(state=state, reason=reason, clock=clock_text(when, hour_format),
                 ampm=("AM" if when.hour < 12 else "PM") if hour_format == "12h" else "", weekday=when.strftime("%A"),
                 date=f"{when.day} {when.strftime('%B %Y')}", source=text(view.source_id if view else source, 40),
                 kind=text(facts.get("source_type"), 20), age=age, now=now, today=today, day=day)


def flows(n: Now) -> tuple[Flow, ...]:
    """Who feeds whom, from the node values: solar serves the house first, then the battery, then the grid; the
    battery, then the grid cover the rest. Only between nodes that have a current value."""
    pv, grid, bat = max(n.pv or 0.0, 0.0), n.grid, n.bat or 0.0
    load = max(n.load or 0.0, 0.0)
    pv_house = min(pv, load)
    rest = pv - pv_house
    pv_bat = min(rest, max(bat, 0.0))
    pv_grid = rest - pv_bat if grid is None else min(rest - pv_bat, max(-grid, 0.0))
    bat_house = min(load - pv_house, max(-bat, 0.0))
    bat_grid = min(max(-bat, 0.0) - bat_house, max(-(grid or 0.0), 0.0))
    importing = grid is not None and grid > 0
    grid_house = max(0.0, load - pv_house - bat_house) if importing else 0.0
    grid_bat = max(0.0, max(bat, 0.0) - pv_bat) if importing else 0.0
    present = {"pv": n.pv is not None, "house": n.load is not None, "grid": n.grid is not None and not n.outage,
               "bat": n.bat is not None}
    return tuple(Flow(a, b, kw) for a, b, kw in (
        ("pv", "house", pv_house), ("pv", "bat", pv_bat), ("pv", "grid", pv_grid), ("bat", "house", bat_house),
        ("bat", "grid", bat_grid), ("grid", "house", grid_house), ("grid", "bat", grid_bat))
        if kw >= IDLE_KW and present[a] and present[b])


def scale(m: Model, option: Any = "auto") -> float:
    """Ribbon width in reference pixels per kW: the option, else fitted to the largest power of the installation."""
    if option != "auto":
        return float(option)
    n = m.now
    peak = max([m.day.peak, m.day.peak_signed] + [abs(v) for v in (n.pv, n.load, n.grid, n.bat) if v is not None])
    if peak <= 0:
        return 20.0
    return next((float(k) for k in PX_STEPS if k * peak <= MAX_PORT_PX), MAX_PORT_PX / peak)
