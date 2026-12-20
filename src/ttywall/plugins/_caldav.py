"""CalDAV and Home Assistant calendar readers for the ``calendar`` source.

Both are read-only: CalDAV sends only ``REPORT`` (a ``calendar-query`` with a time range, which is a read), Home
Assistant only ``GET /api/calendars/<entity>``. Events come back as the same ``Event`` records as an ICS feed, so the
widgets do not care where they came from. Pure parsing here (``caldav_objects``, ``ha_events``); the plugin does
the I/O. The methods a CalDAV request may use are a closed list (``ALLOWED_METHODS``): never PUT, DELETE, MKCALENDAR,
PROPPATCH, MOVE or COPY.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any

from ttywall.plugins._ical import Event, NotCalendar, clean

ALLOWED_METHODS = frozenset({"PROPFIND", "REPORT", "GET"})
MAX_OBJECTS = 400  # calendar objects read per poll and calendar
HA_ENTITY = re.compile(r"calendar\.[a-z0-9_]{1,80}")


def report_body(start: datetime, end: datetime) -> bytes:
    """The ``calendar-query`` for VEVENTs overlapping [start, end): a read, the server filters by time."""
    f = "%Y%m%dT%H%M%SZ"
    s, e = start.astimezone(timezone.utc).strftime(f), end.astimezone(timezone.utc).strftime(f)
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:prop><c:calendar-data/></d:prop>'
            '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
            f'<c:time-range start="{s}" end="{e}"/>'
            '</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>').encode()


def caldav_objects(xml: bytes) -> tuple[list[bytes], bool]:
    """The iCalendar texts inside a ``multistatus`` answer (at most ``MAX_OBJECTS``) and whether some were cut off.
    A document type declaration (entity tricks) is refused."""
    if b"<!DOCTYPE" in xml[:4096].upper() or b"<!ENTITY" in xml.upper():
        raise NotCalendar("the CalDAV answer is not plain XML")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise NotCalendar("the answer is not a CalDAV multistatus") from None
    if not root.tag.endswith("}multistatus"):
        raise NotCalendar("the answer is not a CalDAV multistatus")
    out = []
    for el in root.iter():
        if el.tag.endswith("}calendar-data") and el.text and el.text.strip():
            out.append(el.text.encode("utf-8", "replace"))
    return out[:MAX_OBJECTS], len(out) > MAX_OBJECTS


def _when(v: Any, tz: tzinfo) -> tuple[float, bool]:
    """A Home Assistant start/end: ``{"dateTime": ...}`` / ``{"date": ...}`` or the bare string."""
    if isinstance(v, dict):
        v = v.get("dateTime") or v.get("date")
    s = str(v or "")
    if len(s) == 10:
        d = date.fromisoformat(s)
        return datetime.combine(d, time(0), tzinfo=tz).timestamp(), True
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.timestamp(), False


def ha_events(data: Any, start: datetime, end: datetime, tz: tzinfo) -> tuple[list[Event], int]:
    """Events of ``GET /api/calendars/<entity>`` overlapping [start, end), and how many could not be read."""
    if not isinstance(data, list):
        raise ValueError("Home Assistant did not answer with a list of events")
    lo, hi = start.timestamp(), end.timestamp()
    out: list[Event] = []
    skipped = 0
    for n, ev in enumerate(data):
        try:
            s, allday = _when(ev["start"], tz)
            e, _ = _when(ev["end"], tz)
            if e <= s:
                e = s + (86400.0 if allday else 0.0)
            if e <= lo or s >= hi:
                continue
            out.append(Event(clean(ev.get("uid") or f"ha{n}", 120), clean(ev.get("summary") or ""), s, e, allday))
        except Exception:  # noqa: BLE001  (one odd event does not cost the others)
            skipped += 1
    out.sort(key=lambda x: (x.start, x.title))
    return out, skipped
