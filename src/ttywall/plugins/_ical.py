"""iCalendar parsing for the ``calendar`` source: an ICS feed -> the events inside a time window.

The only module that imports ``icalendar`` and ``recurring-ical-events`` (RRULE, RDATE, EXDATE, RECURRENCE-ID,
VTIMEZONE, all-day events); a plugin never touches them directly. They are imported on the first parse, so the plugin
catalogue still loads where they are missing. Pure: bytes in, plain records out, no I/O (``parse`` may run in a
worker thread).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo
from typing import Any


class NotCalendar(ValueError):
    """The answer is not an iCalendar feed (a login page, an error page)."""


@dataclass(frozen=True)
class Event:
    uid: str
    title: str
    start: float  # epoch seconds (all-day events: local midnight of the first day)
    end: float  # epoch seconds, exclusive (all-day: local midnight after the last day)
    allday: bool


def clean(text: Any, limit: int = 80) -> str:
    """Printable characters only, whitespace collapsed, cut to ``limit``: event text is untrusted."""
    s = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return s[:limit]


def _instant(v: Any, tz: tzinfo) -> tuple[float, bool]:
    """A DTSTART/DTEND value as (epoch seconds, all-day). Floating times and dates are read in ``tz``."""
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=tz)
        return v.timestamp(), False
    if isinstance(v, date):
        return datetime.combine(v, time(0), tzinfo=tz).timestamp(), True
    raise ValueError("not a date")


MAX_OCCURRENCES = 3000  # occurrences looked at per feed and poll: bounds the work of a runaway RRULE (FREQ=SECONDLY)


def parse(data: bytes, start: datetime, end: datetime, tz: tzinfo,
          limit: int = MAX_OCCURRENCES) -> tuple[list[Event], int, bool]:
    """The events overlapping [start, end) sorted by start, how many could not be read, and whether the expansion was
    cut at ``limit`` occurrences. Recurrences are expanded lazily, in start order, and the expansion stops at
    ``end`` or at ``limit``: the cap acts while expanding, not on the finished list."""
    head = data[:2000].lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head[:15].upper().startswith(b"BEGIN:VCALENDAR"):
        raise NotCalendar("the answer is not an iCalendar feed")
    try:
        import icalendar
        import recurring_ical_events
    except ImportError:
        raise NotCalendar("the iCalendar libraries are not installed (icalendar, recurring-ical-events)") from None
    try:
        cal = icalendar.Calendar.from_ical(data)
        found = recurring_ical_events.of(cal).after(start)
    except Exception as e:  # noqa: BLE001  (a library error never carries the feed's text into the message)
        raise NotCalendar(f"the iCalendar feed could not be read ({type(e).__name__})") from None
    out: list[Event] = []
    skipped = 0
    truncated = False
    lo, hi = start.timestamp(), end.timestamp()
    seen = 0
    try:
        for ev in found:
            seen += 1
            if seen > limit:
                truncated = True
                break
            try:
                if str(ev.get("STATUS", "")).upper() == "CANCELLED":
                    continue
                s, allday = _instant(ev.start, tz)
                if s >= hi:
                    break  # in start order: nothing later can overlap the window
                e, _ = _instant(ev.end, tz)
                if e <= s:
                    e = s + (86400.0 if allday else 0.0)
                if e <= lo or s >= hi:
                    continue
                out.append(Event(clean(ev.get("UID", ""), 120), clean(ev.get("SUMMARY", "")), s, e, allday))
            except Exception:  # noqa: BLE001  (one odd event does not cost the others)
                skipped += 1
    except Exception as e:  # noqa: BLE001
        raise NotCalendar(f"the iCalendar feed could not be read ({type(e).__name__})") from None
    out.sort(key=lambda x: (x.start, x.title))
    return out, skipped, truncated
