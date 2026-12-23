"""Parts of the ``adsb`` plugin shared with its widgets: geometry, the aircraft facts and how to read them back,
number formatting, auto range, and the ``list`` and ``stats`` widgets. Internal to the built-ins, like ``_common``.

Privacy (docs/plugins/adsb.md): no latitude or longitude of the receiver or of an aircraft ever leaves the plugin.
Positions are converted to east/north kilometres relative to the receiver on arrival; the facts hold only those.

Facts (all optional except ``kind``): ``kind`` ("adsb"), ``units`` (``aviation`` | ``metric``, how widgets show
numbers; every fact is stored in km, ft, kt), ``count``, ``with_position``, ``max_range_km`` (farthest now),
``max_range_today_km``, ``messages_per_s``, ``count_series``, ``rate_series``, ``rssi_best`` (dBFS),
``range_auto_km`` (the auto range with hysteresis), ``tracks``, ``names``, ``trails``; with a public feed also
``via`` (its attribution line), ``fetched_at`` (epoch s of the answer) and ``period_s`` (seconds between answers).

``tracks`` is a flat list of ``STRIDE`` (10) numbers per aircraft, nearest first: east km, north km, altitude ft
(``ALT_GROUND`` on the ground, ``ALT_UNKNOWN`` when not sent), ground speed kt (-1 unknown), track deg (-1
unknown), vertical rate ft/min, squawk as decimal digits (-1 none), position age s, flags (``F_*``), rssi dBFS
(0 unknown). ``names`` is one string, a line per aircraft in the same order: ``hex flight type registration``
separated by single spaces, ``-`` for an empty field. ``trails`` is a flat list of triples (aircraft index, east
km, north km), oldest point of an aircraft first.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ttywall.plugin_api import Canvas, Column, SourceView, TermProfile
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, Tile, draw_table, fmt_age,
                                     notice, spark)

NM_KM = 1.852
FT_M = 0.3048
EARTH_KM = 6371.0088
STRIDE = 10
ALT_GROUND = -1
ALT_UNKNOWN = -9999
F_NOPOS, F_GROUND, F_MIL, F_INT, F_EMERG, F_STALE, F_WATCH = 1, 2, 4, 8, 16, 32, 64
C_ACCENT = 13  # theme role accent (bright magenta): aircraft on the watch list
STALE_POSITION_S = 15.0
EMERGENCY_SQUAWKS = {7500: "hijack", 7600: "radio failure", 7700: "emergency"}
EMERGENCY_CODES = {"general", "minfuel", "nordo", "unlawful", "downed"}  # ``emergency`` values of aircraft.json
RANGE_STEPS = (10, 20, 30, 50, 75, 100, 150, 200, 300, 400)  # in the display unit (nm or km)
SHRINK_MARGIN = 0.85  # zoom in only when the traffic fits in 85% of the smaller range
MAX_AIRCRAFT = 500


# ---- geometry ---------------------------------------------------------------------------------------------------


_HOMES: dict[str, tuple[float, float]] = {}


def remember_home(source_id: str, home: tuple[float, float] | None) -> None:
    """The receiver's (or observer's) position of a source, for the map of the radar and satellites pages. Process memory only: it is not a fact, so
    it is in no state, API, metric, export, backup or log (privacy rules of docs/plugins/adsb.md)."""
    if home is None:
        _HOMES.pop(source_id, None)
    else:
        _HOMES[source_id] = home


def home_of(source_id: str) -> tuple[float, float] | None:
    return _HOMES.get(source_id)


def offset_km(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """(east, north) km of (lat, lon) relative to (lat0, lon0): great-circle distance and initial bearing."""
    p1, p2 = math.radians(lat0), math.radians(lat)
    dl = math.radians(lon - lon0)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    d = 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))
    b = math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))
    return d * math.sin(b), d * math.cos(b)


def polar_km(dist_km: float, bearing_deg: float) -> tuple[float, float]:
    """(east, north) km of a point ``dist_km`` away on ``bearing_deg`` (0 = north, clockwise)."""
    b = math.radians(bearing_deg)
    return dist_km * math.sin(b), dist_km * math.cos(b)


def distance_km(e: float, n: float) -> float:
    return math.hypot(e, n)


def bearing_deg(e: float, n: float) -> float:
    """Compass bearing 0 <= b < 360 of an east/north offset (0 for the origin)."""
    return math.degrees(math.atan2(e, n)) % 360.0


class AutoRange:
    """The smallest of ``steps_km`` that holds the 95th percentile of the distances, changed only after the
    wish for a different one has lasted ``hold`` seconds (a range change repaints the scope, so it must not flap).
    Zooming in also needs a margin: the smaller range must hold the traffic within ``SHRINK_MARGIN`` of its radius,
    so traffic near a step boundary does not flip the range back and forth."""

    def __init__(self, steps_km: Sequence[float], hold: float = 60.0) -> None:
        self.steps = sorted(steps_km)
        self.hold = hold
        self.current: float | None = None
        self._want: tuple[float, float] | None = None

    def wanted(self, dists: Sequence[float]) -> float | None:
        if not dists:
            return None
        s = sorted(dists)
        p95 = s[max(0, math.ceil(0.95 * len(s)) - 1)]
        return next((x for x in self.steps if x >= p95), self.steps[-1])

    def update(self, now: float, dists: Sequence[float]) -> float:
        want = self.wanted(dists)
        if self.current is None:
            self.current = want if want is not None else self.steps[min(5, len(self.steps) - 1)]
            return self.current
        if want is not None and want < self.current:
            want = self.wanted([d / SHRINK_MARGIN for d in dists])
        if want is None or want == self.current:
            self._want = None
        elif self._want is None or self._want[0] != want:
            self._want = (want, now)
        elif now - self._want[1] >= self.hold:
            self.current, self._want = want, None
        return self.current


def range_steps_km(units: str) -> tuple[float, ...]:
    k = NM_KM if units == "aviation" else 1.0
    return tuple(s * k for s in RANGE_STEPS)


# ---- facts back to aircraft -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Aircraft:
    index: int
    hex: str
    flight: str
    type: str
    reg: str
    e: float
    n: float
    alt: int
    gs: float
    track: float
    vs: float
    squawk: int
    age: float
    flags: int
    rssi: float

    @property
    def has_pos(self) -> bool:
        return not self.flags & F_NOPOS

    @property
    def dist_km(self) -> float:
        return math.hypot(self.e, self.n)

    @property
    def bearing(self) -> float:
        return bearing_deg(self.e, self.n)

    @property
    def ground(self) -> bool:
        return bool(self.flags & F_GROUND)

    @property
    def emergency(self) -> bool:
        return bool(self.flags & F_EMERG)

    @property
    def stale(self) -> bool:
        return bool(self.flags & F_STALE)

    @property
    def watched(self) -> bool:
        return bool(self.flags & F_WATCH)

    @property
    def callsign(self) -> str:
        return self.flight or self.hex


def _nums(v: Any) -> list[float]:
    try:
        return [float(x) for x in v]
    except (TypeError, ValueError):
        return []


def decode(facts: Mapping[str, Any]) -> list[Aircraft]:
    """The aircraft of a view's facts, nearest first as published. Malformed facts give fewer aircraft, never an error."""
    t = _nums(facts.get("tracks"))
    names = str(facts.get("names") or "").split("\n")
    out = []
    for i in range(len(t) // STRIDE):
        r = t[i * STRIDE:(i + 1) * STRIDE]
        nm = (names[i].split(" ") + ["-"] * 4)[:4] if i < len(names) else ["-"] * 4
        nm = ["" if x == "-" else x for x in nm]
        out.append(Aircraft(i, nm[0], nm[1], nm[2], nm[3], r[0], r[1], int(r[2]), r[3], r[4], r[5], int(r[6]), r[7],
                            int(r[8]), r[9]))
    return out


def trails_of(facts: Mapping[str, Any]) -> dict[int, list[tuple[float, float]]]:
    t = _nums(facts.get("trails"))
    out: dict[int, list[tuple[float, float]]] = {}
    for k in range(len(t) // 3):
        out.setdefault(int(t[3 * k]), []).append((t[3 * k + 1], t[3 * k + 2]))
    return out


# ---- formatting -----------------------------------------------------------------------------------------------


def aviation(units: str) -> bool:
    return units != "metric"


def dist_unit(units: str) -> str:
    return "nm" if aviation(units) else "km"


def to_dist(km: float, units: str) -> float:
    return km / NM_KM if aviation(units) else km


def from_dist(value: float, units: str) -> float:
    return value * NM_KM if aviation(units) else value


def fmt_dist(km: float, units: str) -> str:
    v = to_dist(km, units)
    return f"{v:.1f}" if round(v, 1) < 100 else f"{v:.0f}"


def fmt_alt(alt_ft: int, units: str, transition_ft: int = 18000) -> str:
    if alt_ft == ALT_GROUND:
        return "GND"
    if alt_ft == ALT_UNKNOWN:
        return "-"
    if aviation(units):
        return f"FL{alt_ft // 100:03d}" if alt_ft >= transition_ft else str(alt_ft)
    return str(round(alt_ft * FT_M))


def fmt_speed(gs_kt: float, units: str) -> str:
    if gs_kt < 0:
        return "-"
    return str(round(gs_kt if aviation(units) else gs_kt * NM_KM))


def climb_mark(vs: float, gl: str = "^") -> str:
    return gl if vs > 250 else "v" if vs < -250 else "-"


def label_data(a: Aircraft, units: str) -> str:
    """The second line of a data block: altitude in hundreds (ft or m), climb mark, speed in tens (kt or km/h)."""
    if a.alt == ALT_GROUND:
        alt = "GND"
    elif a.alt == ALT_UNKNOWN:
        alt = "---"
    else:
        alt = f"{round(max(0, a.alt if aviation(units) else a.alt * FT_M) / 100):03d}"
    spd = "--" if a.gs < 0 else f"{round((a.gs if aviation(units) else a.gs * NM_KM) / 10):02d}"
    return f"{alt}{climb_mark(a.vs)}{spd}"


def plain_data(a: Aircraft, units: str) -> str:
    """The second line of a data block for people who do not read ATC blocks: "4,475 ft ↑ 243 kt", "FL380 452 kt",
    "GND 12 kt" (metric: "1,364 m ↓ 450 km/h"). The arrow shows a climb or descent over 250 ft/min."""
    alt = fmt_alt(a.alt, units)
    if alt.isdigit():
        alt = f"{int(alt):,} {'ft' if aviation(units) else 'm'}"
    arrow = "\u2191" if a.vs > 250 else "\u2193" if a.vs < -250 else ""
    spd = "" if a.gs < 0 else f"{fmt_speed(a.gs, units)} {'kt' if aviation(units) else 'km/h'}"
    return " ".join(x for x in (alt if alt != "-" else "", arrow, spd) if x)


def aircraft_fg(a: Aircraft) -> int:
    if a.emergency:
        return C_RED
    if a.watched:
        return C_ACCENT
    if a.ground:
        return C_CYAN
    return C_DIM if a.stale else C_WHITE


# ---- widgets --------------------------------------------------------------------------------------------------


def _opt_num(v: Any) -> float | None:
    return None if v is None or isinstance(v, bool) else float(v)


def filtered(view: SourceView, o: Mapping[str, Any]) -> list[Aircraft]:
    """The aircraft a widget shows: ``hide_ground``, ``max_range``, ``min_altitude``, ``max_altitude`` (display
    units) and ``only`` (``watch``: on the source's watch list, ``military``: the decoder's military flag) applied."""
    units = str(view.facts.get("units") or "aviation")
    mr = _opt_num(o.get("max_range"))
    lo, hi = _opt_num(o.get("min_altitude")), _opt_num(o.get("max_altitude"))
    k = 1.0 if aviation(units) else 1 / FT_M  # option altitude -> ft
    out = []
    only = o.get("only")
    for a in decode(view.facts):
        if (only == "watch" and not a.watched) or (only == "military" and not a.flags & F_MIL):
            continue
        if o.get("hide_ground") and a.ground:
            continue
        if mr and (not a.has_pos or a.dist_km > from_dist(mr, units)):
            continue
        if lo is not None or hi is not None:
            alt = 0 if a.ground else a.alt  # on the ground counts as altitude 0
            if alt == ALT_UNKNOWN or (lo is not None and alt < lo * k) or (hi is not None and alt > hi * k):
                continue
        out.append(a)
    return out


SORTS = ("distance", "altitude", "callsign", "speed")


def sort_aircraft(acs: Sequence[Aircraft], how: str) -> list[Aircraft]:
    if how == "altitude":
        return sorted(acs, key=lambda a: (-a.alt if a.alt != ALT_UNKNOWN else 1, a.dist_km if a.has_pos else 1e9))
    if how == "callsign":
        return sorted(acs, key=lambda a: (a.callsign.lower(), a.hex))
    if how == "speed":
        return sorted(acs, key=lambda a: (-a.gs, a.hex))
    return sorted(acs, key=lambda a: (not a.has_pos, a.dist_km, a.hex))


LIST_COLUMNS = (Column("FLIGHT", 6, 10, max_width=9), Column("ALT", 5, 9, "r", max_width=6),
                Column("DIST", 4, 8, "r", max_width=6), Column("BRG", 3, 6, "r"), Column("SPD", 3, 5, "r"),
                Column("TYPE", 4, 4), Column("SQWK", 4, 3))


def list_rows(acs: Sequence[Aircraft], units: str, transition: int = 18000) -> list[tuple[Cell, ...]]:
    rows = []
    for a in acs:
        fg = aircraft_fg(a)
        dim = C_DIM if a.stale else C_GREY
        sq = f"{a.squawk:04d}" if a.squawk >= 0 else "-"
        rows.append((Cell(a.callsign, fg, a.emergency),
                     Cell(fmt_alt(a.alt, units, transition) + (climb_mark(a.vs, "^") if a.vs and abs(a.vs) > 250 else ""), fg if a.ground else dim),
                     Cell(fmt_dist(a.dist_km, units) if a.has_pos else "-", dim),
                     Cell(f"{round(a.bearing) % 360:03d}" if a.has_pos else "-", dim),
                     Cell(fmt_speed(a.gs, units), dim), Cell(a.type or "-", dim),
                     Cell(sq, C_RED if a.emergency else dim, a.emergency)))
    return rows


def draw_via(canvas: Canvas, facts: Mapping[str, Any]) -> Canvas:
    """The attribution of a public feed (fact ``via``) on the box's last row; returns the room left above it."""
    via = str(facts.get("via") or "")
    if not via or canvas.h < 3:
        return canvas
    canvas.text_ellipsis(max(0, canvas.w - len(via)), canvas.h - 1, via, canvas.w, C_DIM)
    return canvas.sub(0, 0, canvas.w, canvas.h - 1)


def draw_list(canvas: Canvas, view: SourceView, o: Mapping[str, Any]) -> None:
    f = view.facts
    if "tracks" not in f:
        notice(canvas, view, "no data")
        return
    canvas = draw_via(canvas, f)
    units = str(f.get("units") or "aviation")
    acs = sort_aircraft(filtered(view, o), str(o.get("sort") or "distance"))
    if o.get("max"):
        acs = acs[: int(o["max"])]
    if not acs:
        notice(canvas, view, "no aircraft")
        return
    draw_table(canvas, LIST_COLUMNS, list_rows(acs, units))


class ListWidget:
    """Nearby aircraft as a table, nearest first: flight, altitude (flight level above 18000 ft), distance, bearing,
    speed, type, squawk; columns drop when narrow. Options: ``sort``, ``max`` (rows), ``hide_ground``, ``max_range``,
    ``min_altitude``, ``max_altitude`` (display units), ``only`` (``watch`` | ``military``)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "sort": {"enum": list(SORTS), "default": "distance", "title": "Sort by"},
        "max": {"type": "integer", "minimum": 1, "title": "Most rows"},
        "hide_ground": {"type": "boolean", "default": False, "title": "Hide aircraft on the ground"},
        "max_range": {"type": "number", "minimum": 0, "title": "Only within (nm or km)"},
        "min_altitude": {"type": "number", "title": "Only above (ft or m)"},
        "max_altitude": {"type": "number", "title": "Only below (ft or m)"},
        "only": {"enum": ["watch", "military"], "title": "Only aircraft",
                 "description": "watch: on the source's watch list; military: the decoder's military flag"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        draw_list(canvas, view, self.o)


class StatsWidget:
    """KPI tiles: aircraft (with position) and its sparkline, farthest now and today, messages per second and its
    sparkline, strongest signal, the FR24 feeder and receiver state."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "count" not in f:
            notice(canvas, view, "no data")
            return
        canvas = draw_via(canvas, f)
        units = str(f.get("units") or "aviation")
        u = dist_unit(units)
        stale = view.status.state.value != "fresh"
        far = f.get("max_range_km")
        tiles: list[tuple[Tile, Sequence[float]]] = [
            (Tile("aircraft", str(f.get("count", 0)), C_WHITE, f"{f.get('with_position', 0)} with position"),
             f.get("count_series") or ()),
            (Tile("farthest", f"{fmt_dist(far, units)} {u}" if far is not None else "-", C_WHITE,
                  f"today {fmt_dist(f['max_range_today_km'], units)} {u}" if "max_range_today_km" in f else ""), ()),
        ]
        rate = f.get("messages_per_s")
        tiles.append((Tile("messages/s", f"{rate:.0f}" if rate is not None else "-", C_WHITE, ""), f.get("rate_series") or ()))
        if "rssi_best" in f:
            tiles.append((Tile("strongest", f"{f['rssi_best']:.1f} dBFS", C_WHITE, "signal"), ()))
        feeder = view.item("feeder/fr24")
        if feeder is not None:
            tiles.append((Tile("FR24 feeder", "connected" if feeder.severity.name == "OK" else "DOWN",
                               C_WHITE if feeder.severity.name == "OK" else C_YELLOW, feeder.detail), ()))
        if stale:
            tiles[0] = (Tile("state", "STALE", C_YELLOW, f"data {fmt_age(view.age)} old" if view.age is not None else ""), ())
        tile_w = 14 if canvas.w < 60 else 18
        cols = max(1, canvas.w // tile_w)
        w = canvas.w // cols
        th = 4 if canvas.h >= 8 else 3
        shown = tiles[: cols * max(1, canvas.h // th)]
        for n, (t, series) in enumerate(shown):
            x, y = (n % cols) * w, (n // cols) * th
            iw = max(1, w - 1)
            canvas.text_ellipsis(x, y, t.label, iw, C_DIM)
            if y + 1 < canvas.h:
                canvas.text_ellipsis(x, y + 1, t.value, iw, t.fg, bold=True)
            if y + 2 < canvas.h and t.note:
                canvas.text_ellipsis(x, y + 2, t.note, iw, C_DIM)
            if th == 4 and y + 3 < canvas.h and len(series) >= 2:
                spark(canvas, x, y + 3, iw, series)
            elif th == 3 and not t.note and y + 2 < canvas.h and len(series) >= 2:
                spark(canvas, x, y + 2, iw, series)
        hidden = len(tiles) - len(shown)
        if hidden > 0:
            canvas.text_ellipsis(max(0, canvas.w - 8), canvas.h - 1, f"+{hidden}", 8, C_DIM)
