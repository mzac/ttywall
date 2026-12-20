"""iCalendar parsing for the ``calendar`` source: an ICS feed -> the events inside a time window.

The only module that imports ``icalendar`` and ``recurring-ical-events`` (RRULE, RDATE, EXDATE, RECURRENCE-ID,
VTIMEZONE, all-day events); a plugin never touches them directly. They are imported on the first parse, so the plugin
catalogue still loads where they are missing. Pure: bytes in, plain records out, no I/O (``parse`` may run in a
worker thread).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone, tzinfo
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
MAX_HISTORY = 500_000  # occurrences a rule may have between its DTSTART and the window's end (about a second of CPU)
_PERIOD = {"SECONDLY": 1, "MINUTELY": 60, "HOURLY": 3600, "DAILY": 86400, "WEEKLY": 7 * 86400,
           "MONTHLY": 28 * 86400, "YEARLY": 365 * 86400}


def _runaway(comp: Any, end: float) -> bool:
    """Whether a recurring component would make the expansion walk more than ``MAX_HISTORY`` occurrences before it
    even reaches the window: the expansion starts at DTSTART, so a ``FREQ=SECONDLY`` rule that began years ago costs
    work for every second since then, however small the window. An estimate (period, INTERVAL, the BYHOUR/BYMINUTE/
    BYSECOND multipliers, COUNT, UNTIL); an odd value counts as harmless and is left to the expansion."""
    rules = comp.get("RRULE")
    if rules is None:
        return False
    try:
        first, _ = _instant(comp.get("DTSTART").dt, timezone.utc)
        for rule in rules if isinstance(rules, list) else [rules]:
            period = _PERIOD.get(str((rule.get("FREQ") or [""])[0]).upper())
            if period is None:
                continue
            step = period * max(1, int((rule.get("INTERVAL") or [1])[0]))
            mult = 1
            for part in ("BYHOUR", "BYMINUTE", "BYSECOND"):
                mult *= max(1, len(rule.get(part) or []))
            last = end
            if rule.get("UNTIL"):
                last = min(last, _instant(rule["UNTIL"][0], timezone.utc)[0])
            n = (last - first) / step * mult
            if rule.get("COUNT"):
                n = min(n, int(rule["COUNT"][0]))
            if n > MAX_HISTORY:
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def parse(data: bytes, start: datetime, end: datetime, tz: tzinfo,
          limit: int = MAX_OCCURRENCES) -> tuple[list[Event], int, bool]:
    """The events overlapping [start, end) sorted by start, how many could not be read, and whether the expansion was
    cut at ``limit`` occurrences. Recurrences are expanded lazily, in start order, and the expansion stops at
    ``end`` or at ``limit``: the cap acts while expanding, not on the finished list. A rule whose history before the
    window alone is too long to walk (``_runaway``) is dropped before expanding and counted in both."""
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
        runaway = [c for c in cal.subcomponents if c.name == "VEVENT" and _runaway(c, end.timestamp())]
        if runaway:  # dropped before expanding: counted as skipped, and the feed as cut
            cal.subcomponents = [c for c in cal.subcomponents if not any(c is r for r in runaway)]
        found = recurring_ical_events.of(cal).after(start)
    except Exception as e:  # noqa: BLE001  (a library error never carries the feed's text into the message)
        raise NotCalendar(f"the iCalendar feed could not be read ({type(e).__name__})") from None
    out: list[Event] = []
    skipped = len(runaway)
    truncated = bool(runaway)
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
