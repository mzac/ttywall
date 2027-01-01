"""The record "The day as a picture" is painted from (#827): for every configured page of that scene, one value per
role and five minutes of the local day, kept in the runtime state.

Only numbers and times are kept: the outside temperature (°C), wind (km/h), cloud (%), rain (mm/h), solar power and
house load (kW), and the slots in which a message was posted (never its text). Problems are not recorded here: they
come from the incident timeline (``core/timeline.py``) when the picture is drawn. A slot holds the mean of what was
seen while its source was fresh; without that it holds nothing (never a guess).

Bounded: at most ``MAX_LOGS`` records of ``MAX_KEEP`` + 1 days; a day is six arrays of 288 int16 and a mask,
compressed, so a record stays far below 64 KiB."""
from __future__ import annotations

import base64
import binascii
import logging
import math
import zlib
from array import array
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.core import daypictureopts as O

log = logging.getLogger(__name__)
SLOTS = 288
MAX_LOGS = 4
MAX_MESSAGES = 48          # message slots a day
MAX_PROBLEMS = 60          # incidents of a day handed to the picture
NONE = -32768
SCALE = {"temperature": 10, "wind": 10, "cloud": 1, "rain": 10, "solar": 100, "load": 100}
_SPEED = {"km/h": 1.0, "kmh": 1.0, "mph": 1.609344, "kn": 1.852, "kt": 1.852, "m/s": 3.6, "ms": 3.6}


@dataclass
class Day:
    values: dict[str, array] = field(default_factory=lambda: {r: array("h", [NONE]) * SLOTS for r in O.ROLES})
    ran: bytearray = field(default_factory=lambda: bytearray(SLOTS))
    messages: set[int] = field(default_factory=set)
    units: tuple[str, str] = ("°C", "km/h")        # how the source showed temperature and wind

    def pack(self) -> dict[str, Any]:
        raw = b"".join(self.values[r].tobytes() for r in O.ROLES) + bytes(self.ran)
        return {"d": base64.b64encode(zlib.compress(raw, 9)).decode("ascii"), "m": sorted(self.messages),
                "u": list(self.units)}

    @classmethod
    def unpack(cls, doc: Any) -> "Day | None":
        size = len(O.ROLES) * SLOTS * 2 + SLOTS
        try:
            z = zlib.decompressobj()
            raw = z.decompress(base64.b64decode(doc["d"], validate=True), size + 1)
            if len(raw) != size:
                return None
            day = cls()
            for i, role in enumerate(O.ROLES):
                day.values[role] = array("h", raw[i * SLOTS * 2:(i + 1) * SLOTS * 2])
            day.ran = bytearray(raw[-SLOTS:])
            day.messages = {int(m) for m in list(doc.get("m") or [])[:MAX_MESSAGES] if 0 <= int(m) < SLOTS}
            u = doc.get("u")
            if isinstance(u, list) and len(u) == 2:
                day.units = (str(u[0])[:4], str(u[1])[:6])
            return day
        except (KeyError, TypeError, ValueError, binascii.Error, zlib.error):
            return None


# ---- what the picture gets (hashable) ----------------------------------------------------------------------------

@dataclass(frozen=True)
class DayData:
    date: str
    upto: int                                      # slots that are over
    values: tuple[tuple["float | None", ...], ...]  # in the order of ``daypictureopts.ROLES``
    ran: tuple[bool, ...]
    messages: tuple[int, ...]
    problems: tuple[tuple[int, int, str, str, int, int], ...]  # (slot, last slot, level, source, from, to epoch)
    units: tuple[str, str]

    def of(self, role: str) -> tuple["float | None", ...]:
        return self.values[O.ROLES.index(role)]


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def slot_of(d: datetime) -> int:
    return (d.hour * 60 + d.minute) // 5


def bounds(day: date, tz: ZoneInfo) -> tuple[float, float]:
    """The epoch of the day's two midnights (23 or 25 hours apart on a clock change day)."""
    a = datetime.combine(day, time(), tz).timestamp()
    return a, datetime.combine(day + timedelta(days=1), time(), tz).timestamp()


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def read_role(role: str, facts: Mapping[str, Any], fact: str) -> float | None:
    """The value of ``role`` in the design unit from a source's facts; ``fact`` "" = the usual names."""
    if not fact:
        if role == "rain":
            fact = "rain_rate" if "rain_rate" in facts else "precipitation"
        else:
            fact = {"temperature": "temperature", "wind": "wind", "cloud": "cloud_cover", "solar": "pv_w",
                    "load": "load_w"}[role]
    v = _num(facts.get(fact))
    if v is None:
        return None
    if role == "temperature" and str(facts.get("temp_unit") or "").endswith("F"):
        v = (v - 32) / 1.8
    elif role == "wind":
        v *= _SPEED.get(str(facts.get("wind_unit") or "km/h").lower(), 1.0)
    elif role == "rain":
        if str(facts.get("rain_unit") or "").startswith("in"):
            v *= 25.4
        if fact == "precipitation":                 # Open-Meteo: the sum of the last 15 minutes
            v *= 4
    elif role in ("solar", "load") and (fact.endswith("_w") or fact.endswith("_watts")):
        v /= 1000.0
    return v


class DayLog:
    def __init__(self) -> None:
        self.logs: dict[str, dict[str, Day]] = {}
        self.rev = 0                                # bumps when a slot is finished
        self._acc: dict[str, tuple[tuple[str, int], dict[str, list[float]]]] = {}
        self._specs: tuple[Any, dict[str, tuple[dict[str, Any], int]]] = (None, {})
        self._cache: dict[str, tuple[Any, tuple[DayData, ...]]] = {}

    def specs(self, pages: Mapping[str, Any], tz: str) -> dict[str, tuple[dict[str, Any], int]]:
        """``{key: (options, days to keep)}`` of the configured pages (cached until the pages change)."""
        if self._specs[0] is not None and self._specs[0][0] is pages and self._specs[0][1] == tz:
            return self._specs[1]
        out: dict[str, tuple[dict[str, Any], int]] = {}
        for page in (pages or {}).values():
            g = page.get("graphics") if isinstance(page, Mapping) else None
            if not isinstance(g, Mapping) or g.get("scene") != "daypicture":
                continue
            try:
                o = O.normalise(g, tz)
            except ValueError:
                continue
            key = O.log_key(o)
            keep = max(o["keep_days"], o["day"], out.get(key, (o, 0))[1])
            if key in out or len(out) < MAX_LOGS:
                out[key] = (o, keep)
        self._specs = ((pages, tz), out)
        return out

    def tick(self, store: Any, now: float) -> bool:
        """Take the values of now into their slot; True when a slot was finished (worth saving)."""
        specs = self.specs(store.pages, store.timezone)
        dirty = False
        posted = [m.created for m in store.messages.active(now)] if specs else []
        known = store.source_ids() if specs else ()
        for key, (o, keep) in specs.items():
            tz = zone(o["tz"] or store.timezone)
            local = datetime.fromtimestamp(now, tz)
            today, slot = local.date().isoformat(), slot_of(local)
            days = self.logs.get(key)
            if days is None:
                days = self.logs[key] = {}
                dirty = True
                while len(self.logs) > MAX_LOGS:
                    self.logs.pop(next(k for k in self.logs if k not in specs), None)
            at, sums = self._acc.get(key, (("", -1), {}))
            if at != (today, slot):
                dirty, sums = True, {}
            self._acc[key] = ((today, slot), sums)
            day = days.setdefault(today, Day())
            day.ran[slot] = 1
            for role, (sid, fact) in O.roles(o).items():
                if sid not in known:
                    continue
                view = store.view(sid)
                if view.status.state.value != "fresh":
                    continue
                v = read_role(role, view.facts, fact)
                if role == "temperature" and v is not None and not fact:
                    day.units = (str(view.facts.get("temp_unit") or "°C")[:4],
                                 str(view.facts.get("wind_unit") or "km/h")[:6])
                if v is None:
                    continue
                s = sums.setdefault(role, [0.0, 0.0])
                s[0] += v
                s[1] += 1
                day.values[role][slot] = max(-32000, min(32000, round(s[0] / s[1] * SCALE[role])))
            for created in posted:
                made = datetime.fromtimestamp(created, tz)
                d = days.get(made.date().isoformat())
                if d is not None and len(d.messages) < MAX_MESSAGES and slot_of(made) not in d.messages:
                    d.messages.add(slot_of(made))
                    dirty = True
            oldest = (local.date() - timedelta(days=keep)).isoformat()
            for gone in [d for d in days if d < oldest or d > today]:
                del days[gone]
                dirty = True
        for key in [k for k in self.logs if k not in specs]:          # no page any more: the days age out
            oldest = (datetime.fromtimestamp(now, zone(store.timezone)).date() - timedelta(days=O.MAX_KEEP)).isoformat()
            for gone in [d for d in self.logs[key] if d < oldest]:
                del self.logs[key][gone]
                dirty = True
            if not self.logs[key]:
                del self.logs[key]
        if dirty:
            self.rev += 1
        return dirty

    # ---- for the picture

    def record(self, key: str, tz_name: str, timeline: Any, now: float) -> tuple[DayData, ...]:
        """Today and the kept days, newest first (today is always there, empty when nothing is recorded yet)."""
        tz = zone(tz_name)
        local = datetime.fromtimestamp(now, tz)
        stamp = (self.rev, int(now // 60), tz_name)
        hit = self._cache.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        days = self.logs.get(key, {})
        today = local.date().isoformat()
        out = []
        for iso in sorted({today, *days}, reverse=True)[:O.MAX_KEEP + 1]:
            if iso > today:
                continue
            d = days.get(iso) or Day()
            when = date.fromisoformat(iso)
            # a clock that went back: the repeated hour is painted again over the first one
            upto = SLOTS if iso < today else slot_of(local)
            values = tuple(tuple(None if v == NONE or i >= upto else v / SCALE[r]
                                 for i, v in enumerate(d.values[r])) for r in O.ROLES)
            out.append(DayData(iso, upto, values, tuple(bool(x) and i < upto for i, x in enumerate(d.ran)),
                               tuple(sorted(m for m in d.messages if m <= upto)),
                               incidents(timeline, when, tz, now), d.units))
        result = tuple(out)
        if len(self._cache) >= 2 * MAX_LOGS:       # previews of unsaved pages ask under keys of their own
            self._cache.clear()
        self._cache[key] = (stamp, result)
        return result

    # ---- rename and persistence

    def rename(self, old: str, new: str) -> None:
        def swap(key: str) -> str:
            parts = key.split("|")
            if parts[0] == old:
                parts[0] = new
            for i in range(2, len(parts)):
                role, _, ref = parts[i].partition("=")
                sid, dot, fact = ref.partition(".")
                if sid == old:
                    parts[i] = f"{role}={new}{dot}{fact}"
            return "|".join(parts)

        self.logs = {swap(k): v for k, v in self.logs.items()}
        self._acc = {swap(k): v for k, v in self._acc.items()}
        self._cache.clear()
        self._specs = (None, {})

    def to_doc(self) -> dict[str, Any]:
        return {key: {iso: d.pack() for iso, d in days.items()} for key, days in self.logs.items()}

    def load(self, doc: Any) -> None:
        """Read the saved records; a bad entry is dropped, never an error."""
        if not isinstance(doc, Mapping):
            return
        for key, days in list(doc.items())[:MAX_LOGS]:
            if not isinstance(days, Mapping):
                continue
            got = {}
            for iso, raw in sorted(days.items(), reverse=True)[:O.MAX_KEEP + 1]:
                try:
                    date.fromisoformat(str(iso))
                except ValueError:
                    continue
                day = Day.unpack(raw)
                if day is not None:
                    got[str(iso)] = day
            if got:
                self.logs[str(key)] = got


def incidents(timeline: Any, day: date, tz: ZoneInfo, now: float) -> tuple[tuple[int, int, str, str, int, int], ...]:
    """The day's incidents of every source from the incident timeline, in time order (blips under a minute left out)."""
    from ttywall.core.timeline import CRIT, STALE, WARN

    level = {WARN: "warn", CRIT: "crit", STALE: "unknown"}
    a, b = bounds(day, tz)
    end = min(b, now // 300 * 300)      # an open incident grows with the strokes, not with every minute
    out = []
    if end > a:
        for sid in timeline.sources():
            for t0, t1, lv in timeline.segments(sid, a, end):
                if t1 - t0 >= 60:
                    out.append((slot_of(datetime.fromtimestamp(t0, tz)),
                                SLOTS - 1 if t1 >= b else slot_of(datetime.fromtimestamp(t1 - 1, tz)),
                                level[lv], str(sid), int(t0), int(t1)))
    rank = {"warn": 0, "unknown": 1, "crit": 2}
    if len(out) > MAX_PROBLEMS:
        out = sorted(out, key=lambda p: (rank[p[2]], p[5] - p[4]), reverse=True)[:MAX_PROBLEMS]
    return tuple(sorted(out, key=lambda p: (p[4], p[3])))


def skipped_slots(day: date, tz: ZoneInfo) -> frozenset[int]:
    """The slots of local times that the day does not have (a clock that goes forward)."""
    out = set()
    for i in range(SLOTS):
        d = datetime.combine(day, time(i // 12, i % 12 * 5), tz)
        if datetime.fromtimestamp(d.timestamp(), tz).replace(tzinfo=None) != d.replace(tzinfo=None):
            out.add(i)
    return frozenset(out)
