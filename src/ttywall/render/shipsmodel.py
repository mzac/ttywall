"""The values of the ships page and of the ``ais.chart`` box (#789), from the facts and items of an ``ais`` source,
as one hashable model. Pure Python.

Vessels are already reduced per the source's ``identity``: a label, no call sign, destination or MMSI of a withheld
vessel. Positions are kilometres east and north of the observer; the model holds no latitude or longitude."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.core.credit import credit_of
from ttywall.plugins import _ais as A
from ttywall.plugins._adsb import NM_KM, polar_km
from ttywall.render.gfx.pagekit import clock_label

#: class group (the colour) -> legend word
GROUPS = (("cargo", "Cargo"), ("tanker", "Tanker"), ("passenger", "Passenger"), ("hsc", "High-speed"),
          ("fishing", "Fishing"), ("special", "Tug · pilot · special"), ("leisure", "Sailing · pleasure"),
          ("other", "Other"))
_SPECIAL = {"TUG", "PIL", "SAR", "DRG", "DIV", "MIL", "TOW", "TND", "LAW", "MED", "APL", "SPC"}
KIND_WORDS = {"CGO": "Cargo ship", "TNK": "Tanker", "PAX": "Passenger ship", "HSC": "High-speed craft",
              "FSH": "Fishing vessel", "TUG": "Tug", "PIL": "Pilot vessel", "SAR": "Search and rescue", "DRG": "Dredger",
              "DIV": "Diving vessel", "MIL": "Military vessel", "TOW": "Towing vessel", "TND": "Port tender",
              "APL": "Anti-pollution vessel", "LAW": "Law enforcement", "MED": "Medical transport",
              "SAIL": "Sailing vessel", "PLS": "Pleasure craft", "SPC": "Special craft", "NAV": "Navigation aid",
              "SOS": "Distress beacon", "AIR": "Aircraft"}
DEVICES = {"970": "AIS-SART", "972": "Man overboard", "974": "EPIRB"}


@dataclass(frozen=True)
class Vessel:
    label: str
    code: str
    group: str
    x: float                 # km east of the observer
    y: float                 # km north of the observer
    placed: bool
    speed: float             # kn, -1 unknown
    course: float            # degrees, -1 unknown
    heading: float           # degrees, -1 unknown
    length: int
    beam: int
    to_bow: int
    to_port: int
    draught: float
    status: int
    old_min: int             # minutes since the position, 0 unless older than 3 minutes
    under_way: bool
    watch: bool
    distress: str            # "" or the level of its item
    aton: bool
    base: bool
    hidden: bool
    mmsi: str
    callsign: str
    destination: str
    eta: str
    trail: tuple[tuple[float, float], ...] = ()     # km, oldest first

    @property
    def km(self) -> float:
        return math.hypot(self.x, self.y) if self.placed else math.inf

    @property
    def bearing(self) -> float:
        return math.degrees(math.atan2(self.x, self.y)) % 360


@dataclass(frozen=True)
class Focus:
    index: int
    word: str                # card label
    watched: bool
    age_s: int               # at the time the source published


@dataclass(frozen=True)
class Distress:
    index: int
    level: str
    device: str
    mmsi: str
    heard: str               # "14:02" or ""
    text: str


@dataclass(frozen=True)
class Model:
    live: bool
    reason: str = ""         # why there are no vessels
    detail: str = ""         # the second line of the panel
    unit: str = "nm"
    unit_km: float = NM_KM
    range: float = 1.0       # half the chart's short side, in units
    vector_min: float = 1.0
    trail_min: int = 5
    offset: tuple[float, float] = (0.0, 0.0)      # km: the chart centre from the observer
    hour_format: str = "24h"
    clock: str = ""
    weekday: str = ""
    date: str = ""
    info: str = ""
    strip: str = ""
    pills: tuple[tuple[str, str], ...] = ()
    vessels: tuple[Vessel, ...] = ()
    focus: Focus | None = None
    distress: tuple[Distress, ...] = ()
    under: tuple[int, ...] = ()      # indices, nearest first
    rest: tuple[int, ...] = ()
    movements: tuple[tuple[str, str, str, str], ...] = ()
    phase: int = 0                   # the 1 Hz pulse of a distress mark
    feed: str = ""                   # the online service the vessels come from; "" = your own receiver
    credit: str = ""                 # its credit line, for the footer


def group_of(cls: str, code: str) -> str:
    if code in ("SAIL", "PLS"):
        return "leisure"
    if cls == "fishing" or code == "FSH":
        return "fishing"
    if cls in ("cargo", "tanker", "passenger"):
        return cls
    if cls == "high_speed" or code == "HSC":
        return "hsc"
    if code in _SPECIAL or cls == "special":
        return "special"
    return {"CGO": "cargo", "TNK": "tanker", "PAX": "passenger"}.get(code, "other")


def compass(deg: float) -> str:
    return A.compass(deg)


def eta_text(text: str, now: float, tz: ZoneInfo, hour_format: str) -> str:
    """The broadcast ETA (``24 Dec 06:00``, UTC, no year) in the page's zone and clock; the time alone when today."""
    parts = text.split()
    if len(parts) < 2:
        return ""
    try:
        day, month = int(parts[0]), "JanFebMarAprMayJunJulAugSepOctNovDec".index(parts[1]) // 3 + 1
        if len(parts) < 3:
            return f"{day} {parts[1]}"
        h, m = (int(v) for v in parts[2].split(":"))
        year = datetime.fromtimestamp(now, timezone.utc).year
        at = min((datetime(y, month, day, h, m, tzinfo=timezone.utc) for y in (year - 1, year, year + 1)
                  if not (month == 2 and day == 29) or y % 4 == 0), key=lambda d: abs(d.timestamp() - now))
    except (ValueError, IndexError):
        return ""
    local = at.astimezone(tz)
    when = clock_label(local, hour_format)
    return when if local.date() == datetime.fromtimestamp(now, tz).date() else f"{local.day} {local:%b} {when}"


def failure(view: Any) -> str:
    """Why the source cannot be read, in words of our own (an error text may hold an address)."""
    state = view.status.state.value
    if state == "auth_failed":
        return "the key is not accepted"
    err = (view.status.last_error or "").lower()
    for needle, words in (("refused", "connection refused"), ("timeout", "no answer in time"),
                          ("timed out", "no answer in time"), ("429", "too many requests"),
                          ("name or service", "the host name is not known"), ("certificate", "certificate not trusted")):
        if needle in err:
            return words
    return ""


def auto_range(vessels: tuple[Vessel, ...], unit_km: float, offset: tuple[float, float]) -> float:
    """The smallest range whose circle holds 90 % of the vessels with a position."""
    d = sorted(math.hypot(v.x - offset[0], v.y - offset[1]) / unit_km for v in vessels if v.placed and not v.base)
    if not d:
        return 1.0
    far = d[max(0, math.ceil(len(d) * 0.9) - 1)]
    return next((r for r in (0.5, 1.0, 2.0, 5.0, 10.0, 20.0) if far <= r), 40.0)


def wanted_range(view: Any, o: Mapping[str, Any]) -> float:
    """The range an ``auto`` chart with the options ``o`` wants now, round its centre."""
    unit_km = 1.0 if view.facts.get("units") == "metric" else NM_KM
    brg, dist = o.get("offset") or (0.0, 0.0)
    return auto_range(vessels_of(view), unit_km, polar_km(dist * unit_km, brg) if dist else (0.0, 0.0))


def vessels_of(view: Any) -> tuple[Vessel, ...]:
    facts = view.facts
    raw = A.vessels_of(facts)
    trails: dict[int, list[tuple[float, float]]] = {}
    flat = facts.get("trails") or ()
    for k in range(len(flat) // 3):
        i, e, n = flat[3 * k:3 * k + 3]
        trails.setdefault(int(i), []).append((e, n))
    levels: dict[int, str] = {}
    for it in view.items:
        if it.key.startswith("distress/"):
            try:
                levels[int(it.labels.get("row", ""))] = it.severity.label
            except ValueError:
                pass
    out = []
    for i, v in enumerate(raw):
        flags = v.flags
        stale = bool(flags & A.F_STALE)
        out.append(Vessel(
            label=v.label, code=v.type, group=group_of(v.cls, v.type), x=v.east, y=v.north,
            placed=not flags & A.F_NOPOS, speed=v.speed, course=v.course, heading=v.heading, length=v.length,
            beam=v.beam, to_bow=v.to_bow, to_port=v.to_port, draught=v.draught, status=v.status,
            old_min=max(3, int(v.age // 60)) if stale else 0, under_way=bool(flags & A.F_UNDERWAY),
            watch=bool(flags & A.F_WATCH), distress=levels.get(i, "warn") if flags & A.F_DISTRESS else "",
            aton=v.cls == "aton", base=v.cls == "base_station", hidden=bool(flags & A.F_HIDDEN), mmsi=v.mmsi,
            callsign=v.callsign, destination=v.destination, eta=v.eta, trail=tuple(trails.get(i, ()))))
    return tuple(out)


def _heading_home(v: Vessel) -> bool:
    if not v.under_way or v.course < 0 or not v.placed:
        return False
    return abs((v.course - (v.bearing + 180) + 180) % 360 - 180) <= 60


def build(view: Any, t: float, o: Mapping[str, Any], range_now: float | None = None) -> Model:
    """``o``: the page's options (``core/shipsopts.normalise``, or a box's). ``range_now``: the range an ``auto``
    page has settled on."""
    tz = ZoneInfo(o.get("tz") or (view.tz if view is not None else "UTC"))
    hf = "12h" if o.get("hour_format") == "12h" else "24h"
    now = datetime.fromtimestamp(t, tz)
    units = "metric" if view is not None and view.facts.get("units") == "metric" else "nautical"
    unit, unit_km = ("km", 1.0) if units == "metric" else ("nm", NM_KM)
    brg, dist = o.get("offset") or (0.0, 0.0)
    offset = polar_km(dist * unit_km, brg) if dist else (0.0, 0.0)
    rng = o.get("range", 1.0)
    if rng == "auto":
        rng = range_now or 1.0
    vmin = o.get("vector_minutes", "auto")
    if vmin == "auto":
        vmin = 1.0 if rng <= 1 else 3.0 if rng <= 5 else 6.0
    trail_min = 0 if not o.get("trails", True) else 5 if rng <= 1 else 15 if rng <= 5 else 20
    kept, step = (view.facts.get(k) if view is not None else None for k in ("trail_points", "trail_step"))
    if isinstance(kept, (int, float)) and isinstance(step, (int, float)) and step > 0:
        trail_min = min(trail_min, math.ceil(kept * step / 60))      # the legend promises no more than the source keeps
    base = dict(unit=unit, unit_km=unit_km, range=float(rng), vector_min=float(vmin), trail_min=trail_min,
                offset=offset, hour_format=hf, clock=clock_label(now, hf), weekday=f"{now:%A}",
                date=f"{now.day} {now:%B %Y}")

    if view is None:
        return Model(False, "source not found", "Check the page's source.", info="source not found",
                     pills=(("unknown", "alarms unknown"),), **base)
    state = view.status.state.value
    feed = str(view.facts.get("feed") or "")
    credit = credit_of(view.facts) if feed else None
    base.update(feed=feed, credit=credit.line if credit else "")
    source, who = feed or "own receiver", feed or "The receiver"
    unreachable = "feed not reachable" if feed else "receiver not reachable"
    if "tracks" not in view.facts or "names" not in view.facts:
        if state == "fresh" and view.status.last_ok is not None:
            return Model(False, "not an ais source", "Check the page's source.", info="not an ais source",
                         pills=(("unknown", "alarms unknown"),), **base)
        if state == "fresh" or (view.status.last_error is None and view.status.last_ok is None):
            return Model(False, "waiting for data", "", info=f"{source}  ·  waiting for data",
                         pills=(("unknown", "alarms unknown"),), **base)
    if state != "fresh" or view.status.last_ok is None:
        why = failure(view)
        since = view.status.last_ok
        if since is None:
            said = f"{who} has not answered yet"
            info = source
        else:
            at = datetime.fromtimestamp(since, tz)
            said = f"{who} has not answered since {clock_label(at, hf)}"
            age = max(0, int(t - since))
            info = f"{source}  ·  last message " + (
                f"{age} s ago" if age < 60 else f"{age // 60} min ago" if age < 3600 else f"{age // 3600} h ago")
        return Model(False, said + (f" ({why})." if why else "."), "The chart comes back by itself when it does.",
                     info=info, pills=(("unknown", unreachable),), **base)

    vs = vessels_of(view)
    trail_n = 0
    if trail_min:
        trail_n = max(2, round(trail_min * 60 / step)) if isinstance(step, (int, float)) and step > 0 else 10
    vs = tuple(v if not v.trail else _cut(v, trail_n) for v in vs)
    shown = [i for i, v in enumerate(vs) if not v.base and not v.aton and not v.distress]
    under = tuple(sorted((i for i in shown if vs[i].under_way), key=lambda i: (not vs[i].watch, vs[i].km, i)))
    rest = tuple(sorted((i for i in shown if not vs[i].under_way), key=lambda i: (vs[i].km, i)))

    ages = [v.age for v in A.vessels_of(view.facts)]
    focus = None
    watched = [i for i in under + rest if vs[i].watch]
    if watched:
        i = watched[0]
        way = "arriving" if _heading_home(vs[i]) else "in range"
        focus = Focus(i, f"watched vessel {way}", True, int(ages[i]))
    elif under or rest:
        i = (under or rest)[0]                     # nearest under way: no watched vessel here
        focus = Focus(i, "closest under way" if under else "closest at rest", False, int(ages[i]))

    distress = []
    for i, v in enumerate(vs):
        if not v.distress:
            continue
        item = next((it for it in view.items if it.key.startswith("distress/") and it.labels.get("row") == str(i)), None)
        tail = item.key.split("/", 1)[1] if item is not None else ""
        mmsi = v.mmsi or (tail if tail.isdigit() else "")
        heard = ""
        if item is not None and item.labels.get("heard", "").isdigit():
            heard = clock_label(datetime.fromtimestamp(int(item.labels["heard"]), tz), hf)
        said = ""
        if not v.hidden:
            prefix = f"{v.label}: "
            said = next((it.detail[len(prefix):] for it in view.items
                         if it.key.startswith("safety/") and it.detail.startswith(prefix)), "")
        distress.append(Distress(i, v.distress, DEVICES.get(mmsi[:3], "Distress"), mmsi, heard, said[:40]))

    pills: list[tuple[str, str]] = []
    item = next((it for it in view.items if it.key == "receiver/feed"), None)
    if item is not None and item.severity.label in ("warn", "crit", "unknown"):
        pills.append((item.severity.label, ("feed: " if feed else "receiver: ") + item.detail[:50]))
    for d in distress[:2]:
        if d.level != "ok":
            v = vs[d.index]
            where = f" {A.fmt_dist(v.km, unit == 'km')} {unit}" if v.placed else ""
            pills.append((d.level, f"{d.device} active{where}"))
    for i in watched[:2]:
        item = next((it for it in view.items if it.key.startswith("watch/") and it.title == f"watch {vs[i].label}"),
                    None)
        level = item.severity.label if item is not None else "info"
        if level != "ok":
            pills.append((level, f"{vs[i].label} {'arriving' if _heading_home(vs[i]) else 'in range'}"))
    order = {"crit": 0, "unknown": 1, "warn": 2, "info": 3}
    pills.sort(key=lambda p: order[p[0]])

    count = view.facts.get("count", len(vs))
    moored = sum(1 for i in rest if vs[i].status == A.MOORED)
    anchored = sum(1 for i in rest if vs[i].status == A.AT_ANCHOR)
    strip = [f"VESSELS {count}", f"UNDER WAY {len(under)}", f"MOORED {moored}", f"AT ANCHOR {anchored}"]
    near = min((vs[i] for i in under if vs[i].placed), key=lambda v: v.km, default=None)
    if near is not None:
        strip.append(f"NEAREST {near.label} {A.fmt_dist(near.km, unit == 'km')} {unit} {compass(near.bearing)}")
    fastest = max((vs[i].speed for i in under), default=-1)
    if fastest >= 0:
        strip.append(f"FASTEST {A.fmt_speed(fastest, unit == 'km')} {'km/h' if unit == 'km' else 'kn'}")

    info = [source]
    every = view.facts.get("interval")
    if isinstance(every, (int, float)) and every > 0:
        info.append(f"every {every:g} s")
    rate = view.facts.get("messages_per_min")
    if rate is not None:
        info.append(f"{rate} messages/min")
    info.append(f"range {float(rng):g} {unit}")

    moves = []
    for line in str(view.facts.get("movements") or "").split("\n"):
        parts = line.split("\t")
        if len(parts) != 4 or parts[1] not in ("ARR", "DEP"):
            continue
        try:
            at = datetime.fromtimestamp(float(parts[0]), tz)
        except (ValueError, OverflowError, OSError):
            continue
        place = parts[3].split(" ", 1)[1] if parts[3].startswith(("to ", "from ")) else parts[3]
        moves.append((clock_label(at, hf), parts[1], parts[2], place))
        if len(moves) == 8:
            break

    return Model(True, info="  ·  ".join(info), strip="   ".join(strip), pills=tuple(pills), vessels=vs, focus=focus,
                 distress=tuple(distress), under=under, rest=rest, movements=tuple(moves),
                 phase=int(t) % 2 if distress else 0, **base)


def _cut(v: Vessel, n: int) -> Vessel:
    from dataclasses import replace

    return replace(v, trail=v.trail[-n:] if n else ())
