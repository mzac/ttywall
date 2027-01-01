"""What the Prayer times page and widgets (#814) show, read from a ``prayer`` source's facts. Pure Python.

The source gives yesterday (its Isha can be after midnight), today and tomorrow. Which prayer is next, which are over and the countdown are worked out here from
the clock, so that every display agrees. When none of the days given is today, the times are old and none is
shown."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.render.cells import sanitize

NAMES = {"fajr": "Fajr", "sunrise": "Sunrise", "dhuhr": "Dhuhr", "asr": "Asr", "maghrib": "Maghrib", "isha": "Isha"}
KEYS = tuple(NAMES)
JUMUAH = "Jumu'ah"
HIJRI_MONTHS = ("Muharram", "Safar", "Rabi' al-awwal", "Rabi' al-thani", "Jumada al-awwal", "Jumada al-thani", "Rajab",
                "Sha'ban", "Ramadan", "Shawwal", "Dhu al-Qi'dah", "Dhu al-Hijjah")


@dataclass(frozen=True)
class Row:
    key: str
    name: str
    at: int | None              # epoch seconds
    meet: int | None = None     # the congregation
    past: bool = False
    next: bool = False
    tomorrow: bool = False      # the row of the next prayer, which is tomorrow's
    calculated: bool = False    # calculated although a timetable is in use
    today: int | None = None     # today's time (``at`` can be tomorrow's, or last night's Isha)


@dataclass(frozen=True)
class Model:
    reason: str = ""                    # why there is nothing to show
    old: str = ""                       # why the times are not to be taken as current
    day: date | None = None
    tz: str = "UTC"
    hour_format: str = "24h"
    place: str = ""
    method: str = ""                    # the method's name
    angles: str = ""                    # "Fajr 18°, Isha 17°"
    asr: str = "standard"
    high_latitude: str = ""
    moved: bool = False                 # the high-latitude rule set a time today
    source: str = "calculated"          # calculated | timetable | mixed
    table_missing: bool = False         # there is a timetable, today is not in it
    rows: tuple[Row, ...] = ()
    next: Row | None = None
    hijri: str = ""

    def time(self, key: str) -> int | None:
        return next((r.today for r in self.rows if r.key == key), None)


def clock(t: int | None, tz: ZoneInfo, hour_format: str) -> str:
    if t is None:
        return "–"
    d = datetime.fromtimestamp(t, tz)
    if hour_format != "12h":
        return f"{d:%H:%M}"
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def countdown(at: int, now: float) -> tuple[int, int]:
    """``(hours, minutes)`` left, the minute that has begun counting as a whole one."""
    return divmod(max(0, math.ceil((at - now) / 60.0)), 60)


def countdown_text(at: int, now: float) -> str:
    h, m = countdown(at, now)
    return f"{h} h {m:02d}" if h else f"{m} min"


def _str(value: Any, limit: int = 60) -> str:
    return " ".join(sanitize(str(value or "")[:200]).split())[:limit]


def _epoch(value: Any) -> int | None:
    return value if type(value) is int and 0 < value < 2 ** 36 else None


def _day(raw: Any) -> Mapping[str, Any] | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("times"), Mapping):
        return None
    return raw


def model(view: Any, now: float) -> Model:
    if view is None:
        return Model(reason="source not found")
    f = view.facts
    state = view.status.state.value
    days = f.get("prayer_days")
    if not isinstance(days, (list, tuple)):
        if state != "fresh":
            return Model(reason="the times cannot be calculated")
        return Model(reason="not a prayer source" if view.items or f else "waiting for data")
    tz = zone(str(f.get("tz") or "UTC"))
    today = datetime.fromtimestamp(now, tz).date()
    by_date = {str(d.get("date")): d for d in map(_day, days) if d is not None}
    d = by_date.get(today.isoformat())
    base = dict(day=today, tz=tz.key, hour_format="12h" if f.get("time_format") == "12h" else "24h",
                place=_str(f.get("place"), 40), method=_str(f.get("method_title")), angles=_str(f.get("angles")),
                asr="hanafi" if f.get("asr") == "hanafi" else "standard", high_latitude=_str(f.get("high_latitude"), 30))
    if d is None:
        return Model(reason="the times are of another day", **base)
    times = d["times"]
    after = by_date.get(date.fromordinal(today.toordinal() + 1).isoformat())
    before = by_date.get(date.fromordinal(today.toordinal() - 1).isoformat())
    meet = d.get("congregation") if isinstance(d.get("congregation"), Mapping) else {}
    table = set(d.get("from_table") or ())
    if all(_epoch(times.get(k)) is None for k in KEYS):
        missing = bool(f.get("has_timetable")) and not f.get("calculated")
        return Model(reason="today is not in the timetable" if missing else "no times today: use a timetable", **base)

    coming: tuple[str, int, Mapping[str, Any]] | None = None          # key, time, the day it belongs to
    for source in (before, d, after):
        if source is None or coming:
            continue
        for k in KEYS:
            at = _epoch(source["times"].get(k))
            if k != "sunrise" and at is not None and at > now:
                coming = (k, at, source)
                break
    rows = []
    nxt = None
    for k in KEYS:
        at, m, tomorrow, jumuah = _epoch(times.get(k)), _epoch(meet.get(k)), False, bool(d.get("jumuah"))
        is_next = bool(coming) and coming[0] == k
        other = is_next and coming[2] is not d
        if other:                                        # this row now shows tomorrow's, or last night's Isha
            src = coming[2]
            om = src.get("congregation") if isinstance(src.get("congregation"), Mapping) else {}
            at, m, tomorrow, jumuah = coming[1], _epoch(om.get(k)), src is after, bool(src.get("jumuah"))
        own = _epoch(times.get(k))
        name = JUMUAH if jumuah and k == "dhuhr" else NAMES[k]
        row = Row(k, name, at, m, past=at is not None and at <= now and not is_next, next=is_next, tomorrow=tomorrow,
                  calculated=bool(table) and k not in table and at is not None and not other, today=own)
        rows.append(row)
        if is_next:
            nxt = row
    source = "calculated" if not table else "timetable" if table >= set(KEYS) else "mixed"
    h = d.get("hijri")
    hijri = ""
    if isinstance(h, (list, tuple)) and len(h) == 3 and all(type(v) is int for v in h) and 1 <= h[1] <= 12:
        hijri = f"{h[0]} {HIJRI_MONTHS[h[1] - 1]} {h[2]}"
    return Model(old="" if state == "fresh" else "not updated lately", source=source,
                 table_missing=bool(f.get("has_timetable")) and not table, moved=bool(d.get("moved")),
                 rows=tuple(rows), next=nxt, hijri=hijri, **base)


def method_text(m: Model) -> str:
    """How the times of today were made, in one line: for footers."""
    if m.source == "timetable":
        return "Times from the community's timetable"
    calc = f"{m.method} method ({m.angles})  ·  Asr: {'Hanafi' if m.asr == 'hanafi' else 'standard'}"
    if m.high_latitude:
        calc += f"  ·  high latitude: {m.high_latitude}" + (", used today" if m.moved else "")
    if m.source == "mixed":
        return f"Timetable, missing times calculated: {calc}"
    return ("Today is not in the timetable. " if m.table_missing else "") + f"Calculated: {calc}"
