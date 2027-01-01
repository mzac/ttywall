"""Prayer times of one day for the ``prayer`` source (#814), calculated from the sun (``core.astro``) or read from a
timetable the community entered. Standard library only, no I/O. Callers must not publish a position.

The sun depression angles of the presets are conventions published by others, see docs/plugins/prayer.md; the
high-latitude rules and the Asr shadow rule are those of https://praytimes.org/docs/calculation. Times that begin a
prayer are rounded up to the minute and sunrise, which ends Fajr, down.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from ttywall.core import astro

PRAYERS = ("fajr", "dhuhr", "asr", "maghrib", "isha")
KEYS = ("fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha")      # the order of a day; sunrise is not a prayer


@dataclass(frozen=True)
class Method:
    title: str
    fajr: float                     # degrees the sun is below the horizon
    isha: float = 0.0               # the same; 0: ``isha_minutes`` after Maghrib
    isha_minutes: int = 0
    ramadan_minutes: int = 0        # Isha after Maghrib in Ramadan (0: ``isha_minutes``)


METHODS: dict[str, Method] = {
    "mwl": Method("Muslim World League", 18.0, 17.0),
    "isna": Method("ISNA", 15.0, 15.0),
    "egypt": Method("Egyptian General Authority of Survey", 19.5, 17.5),
    "umm_al_qura": Method("Umm al-Qura", 18.5, 0.0, 90, 120),
    "karachi": Method("University of Islamic Sciences, Karachi", 18.0, 18.0),
    "singapore": Method("MUIS Singapore", 20.0, 18.0),
}
ASR = {"standard": 1, "hanafi": 2}
HIGH_LATITUDE = {"angle": "angle based", "middle_of_night": "middle of the night", "one_seventh": "one seventh of the night",
                 "none": "none"}
HIJRI_MONTHS = ("Muharram", "Safar", "Rabi' al-awwal", "Rabi' al-thani", "Jumada al-awwal", "Jumada al-thani", "Rajab",
                "Sha'ban", "Ramadan", "Shawwal", "Dhu al-Qi'dah", "Dhu al-Hijjah")


def hijri(d: date) -> tuple[int, int, int]:
    """``(day, month, year)`` of the tabular (civil) Islamic calendar. A local sighting can differ by a day."""
    jdn = d.toordinal() + 1721425
    el = jdn - 1948440 + 10632
    n = (el - 1) // 10631
    el = el - 10631 * n + 354
    j = ((10985 - el) // 5316) * ((50 * el) // 17719) + (el // 5670) * ((43 * el) // 15238)
    el = el - ((30 - j) // 15) * ((17719 * j) // 50) - (j // 16) * ((15238 * j) // 43) + 29
    month = (24 * el) // 709
    return el - (709 * month) // 24, month, 30 * n + j - 30


def _up(t: float) -> int:
    return int(math.ceil(t / 60.0 - 1e-6)) * 60


def _down(t: float) -> int:
    return int(math.floor(t / 60.0 + 1e-6)) * 60


@dataclass(frozen=True)
class Rules:
    method: Method
    asr: int = 1
    high_latitude: str = "angle"
    adjust: Mapping[str, int] | None = None     # minutes per prayer, on calculated times only
    hijri_offset: int = 0


def _portion(rule: str, angle: float) -> float:
    return {"angle": angle / 60.0, "middle_of_night": 0.5, "one_seventh": 1.0 / 7.0}[rule]


def calculate(rules: Rules, lat: float, lon: float, day: date, tz: str) -> tuple[dict[str, int | None], tuple[str, ...]]:
    """``({key: epoch or None}, the keys the high-latitude rule moved)``. A time is None when the sun does not reach
    its angle that day (near the poles) and no rule can help: without a sunrise and a sunset there is no night to
    divide."""
    m = rules.method
    noon = astro.sun_times(lat, lon, day, tz).noon
    rise, sset = astro.sun_crossings(lat, lon, day, tz)
    declination = astro.sun_point(noon)[0]
    asr_alt = math.degrees(math.atan(1.0 / (rules.asr + math.tan(math.radians(abs(lat - declination))))))
    asr = astro.sun_crossings(lat, lon, day, tz, asr_alt)[1]
    # the declination moves a little between noon and the afternoon
    if asr is not None:
        declination = astro.sun_point(asr)[0]
        asr_alt = math.degrees(math.atan(1.0 / (rules.asr + math.tan(math.radians(abs(lat - declination))))))
        asr = astro.sun_crossings(lat, lon, day, tz, asr_alt)[1]
    fajr = astro.sun_crossings(lat, lon, day, tz, -m.fajr)[0]
    isha = astro.sun_crossings(lat, lon, day, tz, -m.isha)[1] if m.isha else None

    moved: list[str] = []
    if rules.high_latitude != "none" and rise is not None and sset is not None:
        night = 86400.0 - (sset - rise)
        span = night * _portion(rules.high_latitude, m.fajr)
        if fajr is None or rise - fajr > span:
            fajr = rise - span
            moved.append("fajr")
        if m.isha:
            span = night * _portion(rules.high_latitude, m.isha)
            if isha is None or isha - sset > span:
                isha = sset + span
                moved.append("isha")
    if not m.isha and sset is not None:
        minutes = m.isha_minutes
        if m.ramadan_minutes and hijri(day + timedelta(days=rules.hijri_offset))[1] == 9:
            minutes = m.ramadan_minutes
        isha = _up(sset) + minutes * 60

    raw = {"fajr": fajr, "sunrise": rise, "dhuhr": noon, "asr": asr, "maghrib": sset, "isha": isha}
    out: dict[str, int | None] = {}
    for key, t in raw.items():
        if t is None:
            out[key] = None
            continue
        out[key] = (_down if key == "sunrise" else _up)(t) + 60 * int((rules.adjust or {}).get(key, 0))
    return out, tuple(moved)


# ---------------------------------------------------------------- the community's timetable
MAX_ROWS = 800
_HM = re.compile(r"^([01]?\d|2[0-3])[:.h]([0-5]\d)$")
_NAMES = {"date": "date", "fajr": "fajr", "subh": "fajr", "subuh": "fajr", "sunrise": "sunrise", "shuruq": "sunrise",
          "dhuhr": "dhuhr", "zuhr": "dhuhr", "asr": "asr", "maghrib": "maghrib", "isha": "isha"}


class TimetableError(ValueError):
    """``row`` is the 0-based line of the option; the message never quotes it."""

    def __init__(self, row: int, message: str) -> None:
        super().__init__(f"timetable line {row + 1}: {message}")
        self.row, self.rule = row, message


def clock_minutes(text: str) -> int | None:
    m = _HM.match(text.strip())
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def parse_timetable(lines: Sequence[str]) -> dict[date, dict[str, int]]:
    """``{date: {key: minutes after local midnight}}`` from CSV lines (comma, semicolon or tab). The first line may
    name the columns; without it they are date, fajr, sunrise, dhuhr, asr, maghrib, isha. An empty cell is not in the
    table: that time is calculated."""
    columns: list[str] = ["date", *KEYS]
    out: dict[date, dict[str, int]] = {}
    for i, line in enumerate(lines):
        if i > MAX_ROWS:
            raise TimetableError(i, "too many lines")
        text = str(line).strip().lstrip("\ufeff")
        if not text or text.startswith("#"):
            continue
        sep = "\t" if "\t" in text else ";" if ";" in text else ","
        cells = [c.strip().strip('"').strip() for c in text.split(sep)]
        if cells[0].lower() == "date":
            columns = [_NAMES.get(c.lower(), "") for c in cells]
            continue
        row: dict[str, int] = {}
        day: date | None = None
        if len(cells) > len(columns) and any(cells[len(columns):]):
            raise TimetableError(i, "more cells than columns")
        for name, cell in zip(columns, cells):
            if name == "date":
                try:
                    day = date.fromisoformat(cell)
                except ValueError:
                    raise TimetableError(i, "the date is not YYYY-MM-DD") from None
            elif name and cell:
                minutes = clock_minutes(cell)
                if minutes is None:
                    raise TimetableError(i, "a time is not HH:MM (24 hours)")
                row[name] = minutes
        if day is None:
            raise TimetableError(i, "there is no date column")
        if day in out:
            raise TimetableError(i, "a date that an earlier line has")
        values = [row[k] for k in KEYS if k in row and not (k == "isha" and row[k] < 240)]   # Isha may be after midnight
        if values != sorted(values):
            raise TimetableError(i, "the times are not in the order of the day")
        out[day] = row
    return out


def _night(key: str, minutes: int, day: date) -> date:
    """The civil day of a clock time of ``day``: an Isha before 04:00 is in the night that follows."""
    return day + timedelta(days=1) if key == "isha" and minutes < 240 else day


def local_epoch(day: date, minutes: int, tz: ZoneInfo) -> int:
    return int(datetime(day.year, day.month, day.day, minutes // 60, minutes % 60, tzinfo=tz).timestamp())


# ---------------------------------------------------------------- congregation times
def congregation(entry: str, start: int | None, day: date, tz: ZoneInfo, key: str = "") -> int | None:
    """``"13:00"`` (a fixed local time) or ``"+10"`` (minutes after the start); None when it cannot be told."""
    text = str(entry).strip()
    if text.startswith("+"):
        return None if start is None or not text[1:].isdigit() else start + 60 * int(text[1:])
    minutes = clock_minutes(text)
    return None if minutes is None else local_epoch(_night(key, minutes, day), minutes, tz)


def day_of(rules: Rules, position: tuple[float, float] | None, table: Mapping[date, Mapping[str, int]], day: date,
           tz: ZoneInfo, joins: Mapping[str, str]) -> dict[str, Any]:
    """One day as plain JSON data: ``times`` (epoch or None), ``from_table`` (the keys the timetable gave),
    ``moved`` (high-latitude rule), ``congregation``, ``hijri``, ``friday``."""
    times: dict[str, int | None] = {k: None for k in KEYS}
    moved: tuple[str, ...] = ()
    if position is not None:
        times, moved = calculate(rules, position[0], position[1], day, tz.key)
    row = table.get(day) or {}
    for key, minutes in row.items():
        times[key] = local_epoch(_night(key, minutes, day), minutes, tz)
    friday = day.weekday() == 4
    meet: dict[str, int] = {}
    for key in PRAYERS:
        entry = (joins.get("jumuah") if friday and key == "dhuhr" else None) or joins.get(key)
        t = congregation(entry, times[key], day, tz, key) if entry else None
        if t is not None:
            meet[key] = t
    return {"date": day.isoformat(), "times": times, "from_table": [k for k in KEYS if k in row],
            "moved": [k for k in moved if k not in row], "congregation": meet,
            "hijri": list(hijri(day + timedelta(days=rules.hijri_offset))), "friday": friday,
            "jumuah": friday and bool(joins.get("jumuah"))}
