"""What the "on this day" page and widgets (#807) show, read from an ``onthisday`` source's facts. Pure Python.

The set belongs to one date. When that date is not today in the source's zone, or the source is not fresh, ``old``
says so and nothing may present the set as today's."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from ttywall.render.cells import sanitize

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
LANGUAGES = {"ar": "Arabic", "bs": "Bosnian", "de": "German", "en": "English", "es": "Spanish", "fr": "French",
             "it": "Italian", "pt": "Portuguese", "ru": "Russian", "sv": "Swedish", "tr": "Turkish",
             "uk": "Ukrainian"}


@dataclass(frozen=True)
class Entry:
    year: int | None            # None: a holiday or observance; negative: BC
    kind: str                   # event | birth | death | holiday
    text: str


@dataclass(frozen=True)
class Model:
    reason: str = ""            # why there is nothing to show
    old: str = ""               # why the set shown is not to be taken as today's
    day: date | None = None     # the date the set is for
    this_year: int = 0          # the year "N years ago" counts from
    main: tuple[Entry, ...] = ()      # what rotates: events, else births and deaths, else holidays
    also: tuple[Entry, ...] = ()      # the rest
    language: str = ""
    filtered: str = ""          # what the source left out, in words
    few: bool = False           # the filter left only a few entries
    fetched: float = 0.0
    rotate: int = 120


def date_text(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]}"


def year_text(year: int | None) -> str:
    if year is None:
        return ""
    return f"{-year} BC" if year < 0 else str(year)


def ago(year: int, this_year: int) -> int:
    return this_year - year - (1 if year < 0 else 0)     # there is no year 0


def ago_text(year: int | None, this_year: int) -> str:
    if year is None:
        return ""
    n = ago(year, this_year)
    return "this year" if n <= 0 else "1 year ago" if n == 1 else f"{n} years ago"


def local_now(tz: str, now: float) -> datetime:
    """``now`` in the zone ``tz``, the server's when empty or unknown."""
    try:
        if tz:
            return datetime.fromtimestamp(now, ZoneInfo(tz))
    except Exception:  # noqa: BLE001
        pass
    return datetime.fromtimestamp(now).astimezone()


def _entries(raw: Any) -> list[Entry]:
    out = []
    for e in raw if isinstance(raw, (list, tuple)) else ():
        try:
            year, kind, text = e["year"], str(e["kind"]), " ".join(sanitize(str(e["text"])[:600]).split())
        except (KeyError, TypeError):
            continue
        if text and (year is None or type(year) is int):
            out.append(Entry(year, kind, text))
    return out


def model(view: Any, now: float) -> Model:
    if view is None:
        return Model(reason="source not found")
    f = view.facts
    state = view.status.state.value
    if "onthisday_date" not in f:
        if state != "fresh":
            return Model(reason="the feed cannot be read")
        return Model(reason="not an on this day source" if view.items or f else "waiting for data")
    try:
        day = date.fromisoformat(str(f["onthisday_date"]))
    except ValueError:
        return Model(reason="waiting for data")
    today = local_now(str(f.get("tz") or ""), now).date()
    old = f"set of {date_text(day)}" if day != today else "feed not read lately" if state != "fresh" else ""
    entries = _entries(f.get("entries"))
    main: list[Entry] = []
    for kinds in (("event",), ("birth", "death"), ("holiday",)):
        main = [e for e in entries if e.kind in kinds]
        if main:
            break
    rotate = f.get("rotate_seconds")
    filtered = str(f.get("filtered") or "")
    empty = "no entries pass the filter" if filtered else "no entries today"
    return Model(reason="" if main else empty, old=old, day=day, this_year=today.year,
                 main=tuple(main), also=tuple(e for e in entries if e not in main),
                 language=str(f.get("language") or ""), filtered=filtered, few=bool(f.get("few")),
                 fetched=float(f.get("fetched") or 0.0),
                 rotate=rotate if type(rotate) is int and rotate >= 10 else 120)


def index(m: Model, now: float) -> int:
    """Which entry of ``main`` is up now: from the clock, so that every display and the text version agree."""
    return int(now // m.rotate) % len(m.main) if m.main else 0
