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


def parse(data: bytes, start: datetime, end: datetime, tz: tzinfo) -> tuple[list[Event], int]:
    """The events overlapping [start, end) sorted by start, and how many could not be read."""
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
        found = recurring_ical_events.of(cal).between(start, end)
    except Exception as e:  # noqa: BLE001  (a library error never carries the feed's text into the message)
        raise NotCalendar(f"the iCalendar feed could not be read ({type(e).__name__})") from None
    out: list[Event] = []
    skipped = 0
    lo, hi = start.timestamp(), end.timestamp()
    for ev in found:
        try:
            if str(ev.get("STATUS", "")).upper() == "CANCELLED":
                continue
            s, allday = _instant(ev.start, tz)
            e, _ = _instant(ev.end, tz)
            if e <= s:
                e = s + (86400.0 if allday else 0.0)
            if e <= lo or s >= hi:
                continue
            out.append(Event(clean(ev.get("UID", ""), 120), clean(ev.get("SUMMARY", "")), s, e, allday))
        except Exception:  # noqa: BLE001  (one odd event does not cost the others)
            skipped += 1
    out.sort(key=lambda x: (x.start, x.title))
    return out, skipped
