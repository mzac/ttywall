"""The vessel model of the ``ais`` plugin: cleaned records, what may be shown of a vessel (``identity``), the watch
list, the arrivals and departures, and the three text widgets.

Everything a ship sends is untrusted text. No latitude or longitude is kept: ``normalise`` turns a position into
east/north kilometres relative to the observer and drops the rest.

Facts (the contract of the widgets and of the graphics page to come): ``tracks``, ``STRIDE`` numbers per vessel,
nearest first (east km, north km, speed kn or -1, course or -1, heading or -1, length m or 0, beam m or 0, class code,
status code or -1, position age s, flags, draught m or 0, antenna to bow m or 0, antenna to port m or 0); ``names``, one tab-separated line per vessel in the same order, already
reduced per ``identity`` (label, call sign, type, destination, ETA, flag, MMSI); ``trails`` (index, east, north);
``movements``, newest first, one tab-separated line each (time, ARR/DEP/IN/OUT, label, place).
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

from ttywall.plugin_api import Canvas, Column, SourceView, TermProfile
from ttywall.plugins._adsb import NM_KM, offset_km, polar_km
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, KpiTile, draw_table,
                                     draw_tile_grid, fmt_age, notice, zone)

C_ACCENT = 13  # theme role accent: vessels on the watch list
STRIDE = 14
F_NOPOS, F_STALE, F_WATCH, F_DISTRESS, F_HIDDEN, F_UNDERWAY = 1, 2, 4, 8, 16, 32
STALE_S = 180.0
CLASSES = ("other", "unknown", "cargo", "class_b", "passenger", "special", "tanker", "high_speed", "fishing", "plane",
           "helicopter", "base_station", "aton", "sart_epirb")
TRANSPONDERS = ("other", "class_a", "class_b", "base_station", "sar_aircraft", "sart_epirb", "aton")
NAV_STATUSES = ("under_way_engine", "at_anchor", "not_under_command", "restricted_manoeuvrability",
                "constrained_by_draught", "moored", "aground", "fishing", "under_way_sailing", "reserved_hsc",
                "reserved_wig", "towing_astern", "pushing_ahead", "reserved", "ais_sart_active")
STATUS_WORDS = ("under way", "anchored", "not commanded", "restricted", "draught", "moored", "aground", "fishing",
                "sailing", "", "", "towing", "pushing", "", "SART active")
AT_ANCHOR, MOORED, AGROUND, SART_ACTIVE = 1, 5, 6, 14
DISTRESS_PREFIXES = ("970", "972", "974")
CLASS_KINDS = {"cargo": "cargo ship", "tanker": "tanker", "passenger": "passenger ship", "high_speed": "high speed craft",
               "special": "special craft", "fishing": "fishing vessel", "class_b": "class B", "plane": "aircraft",
               "helicopter": "helicopter", "base_station": "base station", "aton": "nav aid",
               "sart_epirb": "distress beacon"}
CLASS_CODES = {"cargo": "CGO", "tanker": "TNK", "passenger": "PAX", "high_speed": "HSC", "fishing": "FSH",
               "special": "SPC", "plane": "AIR", "helicopter": "AIR", "base_station": "BAS", "aton": "NAV",
               "sart_epirb": "SOS"}
TYPE_CODES = {30: "FSH", 31: "TOW", 32: "TOW", 33: "DRG", 34: "DIV", 35: "MIL", 36: "SAIL", 37: "PLS", 50: "PIL",
              51: "SAR", 52: "TUG", 53: "TND", 54: "APL", 55: "LAW", 58: "MED"}


def clean(v: Any, n: int) -> str:
    """Text from the air: printable ASCII only, at most ``n`` characters (``@`` is AIS padding)."""
    if not isinstance(v, str):
        return ""
    return " ".join("".join(c for c in v[:4 * n + 40] if " " <= c <= "~" and c != "@").split())[:n].rstrip()


def num(v: Any, lo: float, hi: float) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) and lo <= f <= hi else None


def whole(v: Any, lo: int, hi: int) -> int | None:
    f = num(v, lo, hi)
    return None if f is None or f != int(f) else int(f)


def _sum(a: Any, b: Any) -> int:
    x, y = whole(a, 0, 511), whole(b, 0, 511)
    return 0 if x is None or y is None else x + y


def fmt_eta(v: Any) -> str:
    """``eta`` of the API (month, day, hour, minute as broadcast, UTC, no year) as ``24 Dec 06:00``."""
    if not isinstance(v, Mapping):
        return ""
    month, day = whole(v.get("month"), 1, 12), whole(v.get("day"), 1, 31)
    if month is None or day is None:
        return ""
    out = f"{day:02d} {'JanFebMarAprMayJunJulAugSepOctNovDec'[3 * month - 3:3 * month]}"
    h, m = whole(v.get("hour"), 0, 23), whole(v.get("minute"), 0, 59)
    return out if h is None or m is None else f"{out} {h:02d}:{m:02d}"


def normalise(raw: Any, home: tuple[float, float] | None, now: float) -> dict[str, Any] | None:
    """One vessel of ``/api/v1/vessels`` (full or short row) without any coordinate, or None without a usable MMSI."""
    if not isinstance(raw, Mapping):
        return None
    mmsi = whole(raw.get("mmsi"), 1, 999_999_999)
    if mmsi is None:
        return None
    lat, lon = num(raw.get("lat"), -90, 90), num(raw.get("lon"), -180, 180)
    d, brg = num(raw.get("distance_nm"), 0, 20000), num(raw.get("bearing_deg"), 0, 360)
    pos = None
    if home is not None and lat is not None and lon is not None:
        pos = offset_km(home[0], home[1], lat, lon)  # the observer the user gave wins over the station's own
    elif d is not None and brg is not None:
        pos = polar_km(d * NM_KM, brg)
    cls, tr, status = raw.get("class"), raw.get("transponder_type"), raw.get("nav_status")
    heading = whole(raw.get("heading_deg"), 0, 359)
    length = _sum(raw.get("to_bow_m"), raw.get("to_stern_m")) or whole(raw.get("length_m"), 1, 1022) or 0
    beam = _sum(raw.get("to_port_m"), raw.get("to_starboard_m")) or whole(raw.get("beam_m"), 1, 126) or 0
    country = clean(raw.get("country"), 2).upper()
    return {"mmsi": mmsi, "name": clean(raw.get("name"), 20), "callsign": clean(raw.get("callsign"), 7),
            "imo": whole(raw.get("imo"), 1, 999_999_999), "destination": clean(raw.get("destination"), 20),
            "eta": fmt_eta(raw.get("eta")), "cls": cls if cls in CLASSES else "unknown",
            "tr": tr if tr in TRANSPONDERS else "other", "ship_type": whole(raw.get("ship_type"), 1, 255),
            "status": NAV_STATUSES.index(status) if status in NAV_STATUSES else -1,
            "flag": country if len(country) == 2 and country.isalpha() else "", "pos": pos,
            "speed": num(raw.get("speed_kn"), 0, 102.2), "course": num(raw.get("course_deg"), 0, 360),
            "heading": heading, "length": length, "beam": beam, "draught": num(raw.get("draught_m"), 0.1, 30) or 0,
            "to_bow": whole(raw.get("to_bow_m"), 0, 511) or 0, "to_port": whole(raw.get("to_port_m"), 0, 63) or 0,
            "seen": now - (num(raw.get("age_s"), 0, 1e7) or 0.0)}


def under_way(r: Mapping[str, Any]) -> bool:
    speed, status = r["speed"], r["status"]
    if speed is not None:  # the status is often left wrong; a clear speed wins
        return speed >= (1.5 if status in (AT_ANCHOR, MOORED, AGROUND) else 0.5)
    return status in (0, 2, 3, 4, 7, 8, 11, 12)


def type_code(r: Mapping[str, Any]) -> str:
    t = r["ship_type"]
    if t in TYPE_CODES:
        return TYPE_CODES[t]
    if t is not None:
        band = {4: "HSC", 6: "PAX", 7: "CGO", 8: "TNK", 9: "OTH"}.get(t // 10)
        if band:
            return band
    return CLASS_CODES.get(r["cls"], "-")


def kind_of(r: Mapping[str, Any]) -> str:
    """What a vessel is, in words that name no one."""
    t = r["ship_type"]
    if r["tr"] in ("sart_epirb", "aton", "base_station", "sar_aircraft"):
        return {"sart_epirb": "distress beacon", "aton": "nav aid", "base_station": "base station",
                "sar_aircraft": "aircraft"}[r["tr"]]
    if t == 36 or r["status"] == 8:
        return "sailing vessel"
    if t == 37:
        return "pleasure craft"
    if t == 30:
        return "fishing vessel"
    if r["tr"] == "class_b":
        return "class B"
    return CLASS_KINDS.get(r["cls"], "vessel")


def anonymous(r: Mapping[str, Any], identity: str) -> bool:
    """Whether name, call sign, destination and MMSI are withheld. ``commercial`` shows them only of Class A vessels
    of a known type that is not sailing or pleasure (fishing: from 15 m), of aids, base stations and SAR units; what
    is not known is not shown."""
    if identity == "all":
        return False
    if identity != "commercial":
        return True
    if r["tr"] in ("aton", "base_station", "sar_aircraft", "sart_epirb"):
        return False
    t = r["ship_type"]
    if r["tr"] != "class_a" or r["cls"] == "class_b" or t is None or t in (36, 37) or r["status"] == 8:
        return True
    return (t == 30 or r["cls"] == "fishing") and r["length"] < 15


def is_distress(r: Mapping[str, Any]) -> bool:
    return (f"{r['mmsi']:09d}".startswith(DISTRESS_PREFIXES) or r["status"] == SART_ACTIVE
            or r["cls"] == "sart_epirb" or r["tr"] == "sart_epirb")


def hidden_by(r: Mapping[str, Any], hide: set[str]) -> bool:
    return (("aton" in hide and "aton" in (r["cls"], r["tr"]))
            or ("base_station" in hide and "base_station" in (r["cls"], r["tr"]))
            or ("moored" in hide and r["status"] == MOORED and not under_way(r))
            or ("class_b" in hide and "class_b" in (r["cls"], r["tr"]))
            or ("aircraft" in hide and (r["cls"] in ("plane", "helicopter") or r["tr"] == "sar_aircraft")))


@dataclass(frozen=True)
class Rule:
    field: str  # mmsi | imo | cls | text
    value: str


def watch_rules(entries: Any) -> list[Rule]:
    out = []
    for raw in entries or ():
        e = clean(str(raw), 40).lower()
        head, sep, rest = e.partition(":")
        if sep and head in ("mmsi", "imo", "class"):
            out.append(Rule("cls" if head == "class" else head, rest.strip()))
        elif e.isdigit() and len(e) in (9, 7):
            out.append(Rule("mmsi" if len(e) == 9 else "imo", e))
        elif e:
            out.append(Rule("text", e))
    return out


def watch_hit(rules: list[Rule], r: Mapping[str, Any]) -> str:
    """"" (no match), "vessel" (the entry names this vessel) or "class" (only a ``class:`` entry matches)."""
    by_class = ""
    for rule in rules:
        if rule.field == "mmsi":
            ok = rule.value.isdigit() and int(rule.value) == r["mmsi"]
        elif rule.field == "imo":
            ok = r["imo"] is not None and rule.value == str(r["imo"])
        elif rule.field == "text":
            ok = any(v and fnmatch.fnmatchcase(v.lower(), rule.value) for v in (r["name"], r["callsign"]))
        else:
            if r["cls"] == rule.value:
                by_class = "class"
            continue
        if ok:
            return "vessel"
    return by_class


# ---- arrivals and departures ----------------------------------------------------------------------------------

REST_BEFORE_DEP = 600.0  # at rest this long before moving counts as a departure
CONFIRM = 120.0  # a change of speed must hold this long, from one report to a later one


@dataclass
class Motion:
    moving: bool
    since: float  # when this state began
    status: int
    other_since: float | None = None  # when the speed first said the opposite

    def step(self, r: Mapping[str, Any], at: float) -> str:
        """"DEP", "ARR" or "" for the vessel's last report, heard at ``at`` (not the time of the poll: one odd speed of
        a moored vessel, which reports every 3 minutes, must not count as two minutes of moving)."""
        speed, status = r["speed"], r["status"]
        was, self.status = self.status, status
        resting = status in (AT_ANCHOR, MOORED)
        if self.moving:
            flag = resting and was not in (AT_ANCHOR, MOORED) and (speed is None or speed <= 1.0)
            other = (speed is not None and speed <= 0.5) or (resting and (speed is None or speed <= 1.0))
        else:
            flag = was in (AT_ANCHOR, MOORED) and not resting and status >= 0 and (speed is None or speed > 0.5)
            other = speed is not None and speed > 1.0
        if not other:
            self.other_since = None
        elif self.other_since is None:
            self.other_since = at
        held = self.other_since is not None and at - self.other_since >= CONFIRM
        if not (flag or held):
            return ""
        started = at if self.other_since is None else self.other_since
        rested = started - self.since >= REST_BEFORE_DEP
        out = "ARR" if self.moving else ("DEP" if rested else "")
        self.moving, self.since, self.other_since = not self.moving, started, None
        return out


# ---- widgets --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Vessel:
    east: float
    north: float
    speed: float
    course: float
    heading: float
    length: int
    beam: int
    cls: str
    status: int
    age: float
    flags: int
    label: str
    callsign: str
    type: str
    destination: str
    eta: str
    flag: str
    mmsi: str
    draught: float = 0.0
    to_bow: int = 0
    to_port: int = 0

    @property
    def km(self) -> float | None:
        return None if self.flags & F_NOPOS else math.hypot(self.east, self.north)

    @property
    def bearing(self) -> float:
        return math.degrees(math.atan2(self.east, self.north)) % 360


def vessels_of(facts: Mapping[str, Any]) -> list[Vessel]:
    tracks = facts.get("tracks") or []
    names = str(facts.get("names") or "").split("\n")
    out = []
    for i in range(len(tracks) // STRIDE):
        e, n, spd, cog, hdg, length, beam, cls, status, age, flags, draught, bow, port = tracks[i * STRIDE:(i + 1) * STRIDE]
        parts = (names[i] if i < len(names) else "").split("\t")
        parts += [""] * (7 - len(parts))
        out.append(Vessel(e, n, spd, cog, hdg, int(length), int(beam), CLASSES[int(cls)], int(status), age, int(flags),
                          *parts[:7], draught, int(bow), int(port)))
    return out


def metric(facts: Mapping[str, Any]) -> bool:
    return facts.get("units") == "metric"


def fmt_dist(km: float | None, m: bool) -> str:
    if km is None:
        return "-"
    v = km if m else km / NM_KM
    return f"{v:.1f}" if round(v, 1) < 100 else f"{v:.0f}"


def fmt_speed(kn: float, m: bool) -> str:
    return "-" if kn < 0 else f"{kn * NM_KM:.0f}" if m else f"{kn:.1f}"


def compass(deg: float) -> str:
    return "-" if deg < 0 else ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW",
                                "NW", "NNW")[int((deg + 11.25) // 22.5) % 16]


def vessel_fg(v: Vessel) -> int:
    if v.flags & F_DISTRESS:
        return C_RED
    if v.flags & F_WATCH:
        return C_ACCENT
    return C_DIM if v.flags & F_STALE else C_WHITE


ONLY = ("under_way", "watch", "cargo", "tanker", "passenger", "high_speed", "fishing", "special", "class_b", "other")
SORTS = ("distance", "name", "speed", "age")


class ListWidget:
    """Vessels as a table, nearest first; columns drop when narrow. Options: ``sort``, ``only``, ``max`` (rows),
    ``max_range`` (display units)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "sort": {"enum": list(SORTS), "default": "distance", "title": "Sort by"},
        "only": {"enum": list(ONLY), "title": "Only vessels",
                 "description": "under_way, watch (on the source's watch list) or one class"},
        "max": {"type": "integer", "minimum": 1, "title": "Most rows"},
        "max_range": {"type": "number", "minimum": 0, "title": "Only within (nm or km)"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def _pick(self, view: SourceView) -> list[Vessel]:
        vs = vessels_of(view.facts)
        only, mr = self.o.get("only"), self.o.get("max_range")
        if only == "under_way":
            vs = [v for v in vs if v.flags & F_UNDERWAY]
        elif only == "watch":
            vs = [v for v in vs if v.flags & F_WATCH]
        elif only:
            vs = [v for v in vs if v.cls == only]
        if mr:
            k = float(mr) * (1.0 if metric(view.facts) else NM_KM)
            vs = [v for v in vs if v.km is not None and v.km <= k]
        sort = self.o.get("sort") or "distance"
        if sort == "name":
            vs.sort(key=lambda v: v.label.lower())
        elif sort == "speed":
            vs.sort(key=lambda v: -v.speed)
        elif sort == "age":
            vs.sort(key=lambda v: v.age)
        return vs[: int(self.o["max"])] if self.o.get("max") else vs

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "tracks" not in view.facts:
            notice(canvas, view, "no data")
            return
        vs = self._pick(view)
        if not vs:
            notice(canvas, view, "no vessels")
            return
        m = metric(view.facts)
        cols = [Column("NAME", 12, 12, max_width=20), Column("TYPE", 4, 6), Column("SOG", 4, 8, "r"),
                Column("COG", 3, 4), Column("DIST", 4, 10, "r"), Column("BRG", 3, 5, "r"), Column("STATUS", 9, 3),
                Column("DEST", 10, 3), Column("ETA", 12, 2), Column("LEN", 3, 2, "r"), Column("FLAG", 4, 1),
                Column("AGE", 4, 1, "r"), Column("MMSI", 9, 1)]
        rows = []
        for v in vs:
            status = STATUS_WORDS[v.status] if 0 <= v.status < len(STATUS_WORDS) else ""
            rows.append((Cell(v.label, vessel_fg(v), bool(v.flags & F_DISTRESS)), v.type, fmt_speed(v.speed, m),
                         compass(v.course), fmt_dist(v.km, m), "-" if v.km is None else f"{v.bearing:03.0f}",
                         status or "-", v.destination or "-", v.eta or "-", str(v.length or "-"), v.flag or "-",
                         fmt_age(v.age), v.mmsi or "-"))
        draw_table(canvas, cols, rows)


class StatsWidget:
    """Tiles: vessels, under way, nearest, fastest, farthest now and today, messages per minute, receiver health."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "count" not in f:
            notice(canvas, view, "no data")
            return
        m = metric(f)
        du, su = ("km", "km/h") if m else ("nm", "kn")
        vs = vessels_of(f)
        placed = [v for v in vs if v.km is not None]
        fastest = max((v for v in vs if v.speed >= 0), key=lambda v: v.speed, default=None)
        near = min(placed, key=lambda v: v.km, default=None)  # type: ignore[arg-type, return-value]
        far = max((v.km for v in placed), default=None)  # type: ignore[type-var]
        today = f.get("farthest_today_nm")
        rate = f.get("messages_per_min")
        health = f.get("health")
        tiles = [
            KpiTile("vessels", str(f["count"]), note=f"{f.get('with_position', 0)} with position",
                    series=f.get("count_series") or ()),
            KpiTile("under way", str(f.get("under_way", 0))),
            KpiTile("nearest", f"{fmt_dist(near.km, m)} {du}" if near else "-", note=near.label if near else ""),
            KpiTile("fastest", f"{fmt_speed(fastest.speed, m)} {su}" if fastest else "-",
                    note=fastest.label if fastest else ""),
            KpiTile("farthest", f"{fmt_dist(far, m)} {du}" if far is not None else "-",
                    note=f"today {fmt_dist(today * NM_KM, m)} {du}" if today is not None else ""),
            KpiTile("msg/min", "-" if rate is None else str(rate), series=f.get("rate_series") or ()),
        ]
        if health:
            tiles.append(KpiTile("receiver", str(health), C_WHITE if health == "ok" else C_YELLOW))
        if view.status.state.value != "fresh":
            old = f"data {fmt_age(view.age)} old" if view.age is not None else ""
            tiles[0] = KpiTile("state", "STALE", C_YELLOW, note=old)
        draw_tile_grid(canvas, tiles, min_w=13, max_h=6)


class MovementsWidget:
    """The last arrivals and departures, newest first. Options: ``max`` (rows), ``range`` (also list vessels coming
    into and going out of reception), ``timezone``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows"},
        "range": {"type": "boolean", "default": False, "title": "Also first and last heard",
                  "description": "IN and OUT: a vessel heard for the first time, or no longer"},
        "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "movements" not in view.facts:
            notice(canvas, view, "no data")
            return
        tz = zone(str(self.o.get("timezone") or ""))
        rows = []
        for line in str(view.facts["movements"]).split("\n"):
            parts = line.split("\t")
            if len(parts) != 4 or (parts[1] in ("IN", "OUT") and not self.o.get("range")):
                continue
            t, what, label, place = parts
            fg = {"ARR": C_CYAN, "DEP": C_YELLOW}.get(what, C_DIM)
            rows.append((Cell(datetime.fromtimestamp(float(t), tz).strftime("%H:%M"), C_GREY), Cell(what, fg),
                         Cell(label, C_DIM if what in ("IN", "OUT") else C_WHITE), place or "-"))
        if self.o.get("max"):
            rows = rows[: int(self.o["max"])]
        if not rows:
            notice(canvas, view, "no arrivals or departures yet")
            return
        draw_table(canvas, (Column("TIME", 5, 9), Column("", 3, 8), Column("NAME", 10, 10, max_width=20),
                            Column("FROM/TO", 10, 3)), rows)
