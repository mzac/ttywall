"""calendar plugin: events of an ICS calendar feed (docs/plugins/calendar.md).

Read-only: one ``GET`` of the feed URL, which is a credential (Google's "secret address", an Outlook or Nextcloud
share link) and therefore a secret; it is never logged, put in a message, an item or a fact. Event times are kept as
epoch seconds in the item labels, and the widgets count from ``view.now``, so a countdown stays right between polls.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, fmt_age, read_capped, zone
from ttywall.plugins._ical import Event, NotCalendar, clean, parse

MAX_BYTES = 8_000_000
MAX_FEEDS = 5  # extra calendars besides the first
COLOURS = {"blue": 9, "green": 2, "cyan": 6, "red": 1, "yellow": 3, "magenta": 5, "grey": 7, "white": 15}
BUSY = "Busy"
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"


def feed_url(text: str) -> str:
    """The URL to fetch: ``webcal://`` is ``https://``; anything but http(s) is refused (never quoting the text)."""
    t = text.strip()
    if t.lower().startswith("webcal://"):
        t = "https://" + t[9:]
    if not re.match(r"^https?://[^/\s]+", t, re.I):
        raise ValueError("the calendar address must be an http(s):// or webcal:// URL")
    return t


def _uid_hash(uid: str) -> str:
    return hashlib.sha256(uid.encode("utf-8", "replace")).hexdigest()[:12]


class CalendarPlugin(Plugin):
    api = 1
    name = "calendar"
    title = "Calendar (ICS feed)"
    category = "generic"
    summary = "Upcoming events of an ICS calendar feed (Google, Outlook, Nextcloud...): agenda, next, today."
    keywords = ("ics", "ical", "agenda", "events", "schedule", "google calendar", "outlook")
    default_interval = 600.0
    secrets = {"url": "Calendar feed address (ICS URL, or webcal://); it grants read access, keep it secret",
               **{f"url{n}": f"Address of the extra calendar {n - 1} (the {n - 1}. entry of `calendars`); keep it secret"
                  for n in range(2, MAX_FEEDS + 2)}}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "maxLength": 40, "title": "Calendar name",
                     "description": "Shown under the next event in the `next` widget (optional)", "x-ttywall": {"order": 1}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "description": "Where the wall is: events are shown in it, and events without a time zone "
                                        "and all-day events are read in it",
                         "x-ttywall": {"order": 2}},
            "days": {"type": "integer", "minimum": 1, "maximum": 60, "default": 7, "title": "Days ahead",
                     "x-ttywall": {"order": 3, "unit": "days"}},
            "color": {"enum": list(COLOURS), "default": "cyan", "title": "Colour",
                      "description": "Colour of this calendar's events (16-colour console)",
                      "x-ttywall": {"order": 4}},
            "busy_only": {"type": "boolean", "default": False, "title": "Show \"Busy\" only",
                          "description": "Replace every event title with 'Busy': the wall is visible to anyone in the room",
                          "x-ttywall": {"order": 5}},
            "keywords": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 20,
                         "title": "Highlight keywords",
                         "description": "Events whose title contains one of these (maintenance, deadline) become "
                                        "info; nothing is a problem by default",
                         "x-ttywall": {"order": 7, "advanced": True}},
            "calendars": {"type": "array", "maxItems": MAX_FEEDS, "title": "More calendars",
                          "description": "Further feeds merged into the same agenda. The 1st entry reads the secret "
                                         "`url2`, the 2nd `url3`, and so on; each has its own name, colour and "
                                         "\"Busy only\"",
                          "items": {"type": "object", "additionalProperties": False, "properties": {
                              "name": {"type": "string", "maxLength": 40, "title": "Name"},
                              "color": {"enum": list(COLOURS), "default": "cyan", "title": "Colour"},
                              "busy_only": {"type": "boolean", "default": False, "title": "Show \"Busy\" only"}}},
                          "x-ttywall": {"order": 6}},
            "stale_after": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3, "title": "Stale after",
                            "description": "A feed that cannot be read keeps showing its last good events; after this "
                                           "many failed polls in a row they are marked stale (dim, `~`)",
                            "x-ttywall": {"order": 8, "advanced": True, "unit": "polls"}},
            "max_events": {"type": "integer", "minimum": 1, "maximum": 200, "default": 40, "title": "Most events kept",
                           "x-ttywall": {"order": 9, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        # (source, feed) -> (hash of the feed's address, last good items, failed polls in a row); memory only
        self._last: dict[tuple[str, int], tuple[str, list[Item] | None, int]] = {}

    @staticmethod
    def check_config(options: Mapping[str, Any], *, interval: float | None = None) -> None:
        if interval is not None and interval < 60:
            raise ValueError("a calendar feed is polled at most once a minute: use 1m or more")

    async def _fetch(self, ctx: Context, url: str) -> bytes:
        try:
            async with ctx.http().get(url, headers={"Accept": "text/calendar, */*;q=0.5",
                                                    "User-Agent": USER_AGENT}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"the calendar server refused the address (HTTP {r.status})")
                if r.status != 200:
                    raise ConnectionError(f"the calendar server answered HTTP {r.status}")
                return await read_capped(r, MAX_BYTES, "the calendar feed")
        except (AuthError, ConnectionError, asyncio.CancelledError):
            raise
        except asyncio.TimeoutError:
            raise TimeoutError("the calendar server did not answer in time") from None
        except (aiohttp.ClientError, OSError) as e:  # their text can carry the URL, which is a secret
            raise ConnectionError(f"the calendar server could not be reached ({type(e).__name__})") from None

    @staticmethod
    def _feeds(config: Mapping[str, Any]) -> list[tuple[str, str, int, bool]]:
        """(secret name, calendar name, colour, busy_only) of every feed: the source's own, then ``calendars``."""
        out = [("url", clean(config.get("name") or "", 40), COLOURS.get(str(config.get("color") or "cyan"), 6),
                bool(config.get("busy_only")))]
        for n, c in enumerate((config.get("calendars") or [])[:MAX_FEEDS], start=2):
            c = c if isinstance(c, Mapping) else {}
            out.append((f"url{n}", clean(c.get("name") or "", 40), COLOURS.get(str(c.get("color") or "cyan"), 6),
                        bool(c.get("busy_only"))))
        return out

    async def _feed(self, ctx: Context, idx: int, spec: tuple[str, str, int, bool], now: float, tz: Any,
                    tzname: str, today0: datetime, horizon: datetime, words: list[str]) -> tuple[list[Item], int, bool]:
        secret, cal, colour, busy_only = spec
        url = feed_url(ctx.secret(secret, required=True))
        data = await self._fetch(ctx, url)
        try:  # a big feed costs CPU: parsed off the event loop (pure function, no shared state)
            events, skipped, cut = await asyncio.get_running_loop().run_in_executor(
                None, parse, data, today0, horizon, tz)
        except NotCalendar as e:
            raise ValueError(str(e)) from None
        items: list[Item] = []
        seen: dict[str, int] = {}
        pre = f"f{idx}/" if idx else ""  # the first feed keeps the keys of a single-feed source
        for ev in events:
            if ev.end <= now:  # all-day events end at midnight after their last day
                continue
            hit = any(w in ev.title.lower() for w in words)  # matched on the real title, shown or not
            title = BUSY if busy_only else (ev.title or "(no title)")
            base = f"event/{pre}{_uid_hash(ev.uid or str(len(items)))}/{int(ev.start)}"  # a UID can spell the title
            seen[base] = n = seen.get(base, 0) + 1
            items.append(Item(key=base + (f"/{n}" if n > 1 else ""), title=title,
                              severity=Severity.INFO if hit else Severity.OK, detail=_when(ev, tz),
                              labels={"kind": "event", "start": str(int(ev.start)), "end": str(int(ev.end)),
                                      "allday": "1" if ev.allday else "", "tz": tzname, "color": str(colour),
                                      "calendar": cal}))
        return items, skipped, cut

    async def poll(self, ctx: Context) -> Snapshot:
        return await self._poll(ctx, strict=False)

    async def _poll(self, ctx: Context, *, strict: bool) -> Snapshot:
        """``strict`` (Test): any feed that cannot be read fails, naming its position; no memory is used or kept."""
        tzname = str(ctx.config.get("timezone") or "UTC")
        tz = zone(tzname)
        now = self._now()
        today0 = datetime.fromtimestamp(now, tz).replace(hour=0, minute=0, second=0, microsecond=0)
        horizon = today0 + timedelta(days=int(ctx.config.get("days") or 7))
        words = [str(k).lower() for k in ctx.config.get("keywords") or [] if str(k).strip()]
        stale_after = int(ctx.config.get("stale_after") or 3)
        feeds = self._feeds(ctx.config)
        for n in range(len(feeds), MAX_FEEDS + 1):  # a feed removed from the options drops its memory
            self._last.pop((ctx.id, n), None)
        # a missing address is a configuration error, not a poll failure; the hash ties the kept events to the address
        # they came from, so a changed or reordered address never shows another calendar's events
        marks = [hashlib.sha256(str(ctx.secret(spec[0], required=True)).encode()).hexdigest() for spec in feeds]
        results = await asyncio.gather(
            *(self._feed(ctx, n, spec, now, tz, tzname, today0, horizon, words) for n, spec in enumerate(feeds)),
            return_exceptions=True)
        items: list[Item] = []
        skipped = cut = failing = stale = 0
        errors: list[Exception] = []
        kept = 0  # failing feeds whose last good events are still shown
        have = False  # some feed has events to show, fresh or kept
        for n, res in enumerate(results):
            key = (ctx.id, n)
            if isinstance(res, BaseException) and not isinstance(res, Exception):
                raise res  # cancellation
            if strict and isinstance(res, Exception):
                if n == 0:
                    raise res
                raise type(res)(f"calendar {n + 1}: {res}") if isinstance(res, (AuthError, ConnectionError, TimeoutError,
                                                                                 ValueError)) else res
            mark, last, fails = self._last.get(key, ("", None, 0))
            if mark != marks[n]:
                last, fails = None, 0
            if isinstance(res, Exception):
                failing += 1
                fails += 1
                self._last[key] = (marks[n], last, fails)
                if last is None:
                    errors.append(res)  # never read: nothing to keep
                    continue
                kept += 1
                if fails >= stale_after:
                    stale += 1
                    errors.append(res)
                    last = [replace(i, labels={**i.labels, "stale": "1"}) for i in last]
            else:
                last, sk, c = res
                if not strict:
                    self._last[key] = (marks[n], last, 0)
                skipped += sk
                cut += 1 if c else 0
            have = True
            items += [i for i in last if float(i.labels["end"]) > now]
        if failing == len(feeds) and (not have or stale == kept):
            # every feed is down and nothing fresh is left: the source fails, as a single feed always did
            raise next((e for e in errors if isinstance(e, AuthError)), errors[0])
        items.sort(key=lambda i: (int(i.labels["start"]), i.title))
        items = items[: int(ctx.config.get("max_events") or 40)]
        facts: dict[str, Any] = {"events": len(items), "skipped": skipped, "feeds": len(feeds),
                                 "feeds_failing": failing, "feeds_stale": stale, "truncated": cut}
        nxt = next_event(items, now)
        if nxt:
            facts.update(next_title=nxt.title, next_start=int(nxt.labels["start"]))
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        snap = await self._poll(ctx, strict=True)
        return f"connected; {snap.facts['feeds']} calendar(s), {snap.facts['events']} events in the next {int(ctx.config.get('days') or 7)} days"


# ---- helpers shared by the widgets -------------------------------------------------------------------------------

def _hm(epoch: float, tz: Any) -> str:
    return datetime.fromtimestamp(epoch, tz).strftime("%H:%M")


def _when(ev: Event, tz: Any) -> str:
    s = datetime.fromtimestamp(ev.start, tz)
    if ev.allday:
        return s.strftime("%a %d %b") + ", all day"
    return f"{s:%a %d %b} {_hm(ev.start, tz)}-{_hm(ev.end, tz)}"


class Ev:
    """An event item read back for drawing."""

    __slots__ = ("title", "start", "end", "allday", "colour", "key", "info", "tz", "cal", "stale")

    def __init__(self, it: Item) -> None:
        lab = it.labels
        self.title = it.title
        self.start, self.end = float(lab["start"]), float(lab["end"])
        self.allday = bool(lab.get("allday"))
        self.colour = int(lab.get("color") or 6)
        self.info = it.severity is Severity.INFO
        self.tz = zone(lab.get("tz", "UTC"))
        self.key = it.key
        self.cal = lab.get("calendar", "")
        self.stale = bool(lab.get("stale"))  # the feed has failed for a while: these are its last good events


def events_of(view: SourceView) -> list[Ev]:
    out = []
    for it in view.items:
        try:
            if it.labels.get("kind") == "event":
                out.append(Ev(it))
        except (KeyError, ValueError):
            continue
    out.sort(key=lambda e: (e.start, e.title))
    return out


def upcoming(evs: list[Ev], now: float) -> list[Ev]:
    """Events not over yet (timed ones end at their end, all-day ones at the end of their last day)."""
    return [e for e in evs if e.end > now]


def next_event(items: Any, now: float) -> Item | None:
    evs = [(Ev(i), i) for i in items]
    timed = [p for p in evs if not p[0].allday and p[0].end > now]
    pool = timed or [p for p in evs if p[0].end > now]
    return min(pool, key=lambda p: (p[0].start, p[0].title))[1] if pool else None


def countdown(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return "now"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        h, m = divmod(s // 60, 60)
        return f"{h}h {m:02d}m" if m else f"{h}h"
    d, h = divmod(s // 3600, 24)
    return f"{d}d {h}h" if h else f"{d}d"


def _span(e: Ev) -> str:
    if e.allday:
        return "all day"
    return f"{_hm(e.start, e.tz)}-{_hm(e.end, e.tz)}"


def _day_label(day: Any, today: Any) -> str:
    d = (day - today).days
    base = day.strftime("%a %d %b")
    return f"Today  {base}" if d == 0 else f"Tomorrow  {base}" if d == 1 else base


def _empty(canvas: Canvas, view: SourceView, text: str) -> None:
    line = text if view.age is None or view.status.state.value == "fresh" else f"{text} (data {fmt_age(view.age)} old)"
    canvas.text_ellipsis(0, 0, line, canvas.w, C_GREY)


# ---- widgets -------------------------------------------------------------------------------------------------------

class AgendaWidget:
    """Days with their events: a day heading, then time and title per event. Options: ``max`` (events)."""

    size_hints = SizeHints((34, 7), (52, 16))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.max = int((options or {}).get("max") or 0) or None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        evs = upcoming(events_of(view), view.now)[: self.max]
        if not evs:
            _empty(canvas, view, "no upcoming events")
            return
        tz = evs[0].tz
        today = datetime.fromtimestamp(view.now, tz).date()
        rows: list[tuple[str, Any]] = []
        last = None
        for e in evs:
            day = max(datetime.fromtimestamp(e.start, tz).date(), today)  # a running multi-day event counts today
            if day != last:
                rows.append(("day", _day_label(day, today)))
                last = day
            rows.append(("ev", e))
        y = 0
        for n, (kind, v) in enumerate(rows):
            if y >= canvas.h:
                break
            left = sum(1 for k, _ in rows[n:] if k == "ev")
            if kind == "day":
                if y == canvas.h - 1:  # a heading as the last line would show nothing under it
                    canvas.text_ellipsis(0, y, f"+{left} more", canvas.w, C_DIM)
                    break
                canvas.text_ellipsis(0, y, v, canvas.w, C_DIM, bold=True)
            else:
                if y == canvas.h - 1 and left > 1:
                    canvas.text_ellipsis(0, y, f"+{left} more", canvas.w, C_DIM)
                    break
                running = v.start <= view.now and not v.allday
                canvas.text(0, y, _span(v).ljust(11)[: canvas.w], C_WHITE if running else C_GREY, bold=running)
                canvas.text_ellipsis(12, y, ("~ " if v.stale else "") + ("! " if v.info else "") + v.title, canvas.w - 12,
                                     C_GREY if v.stale else v.colour, bold=(running or v.info) and not v.stale)
            y += 1


class TodayWidget:
    """Today's events, compact: ``HH:MM title`` per line (finished ones are left out)."""

    size_hints = SizeHints((24, 3), (40, 8))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.max = int((options or {}).get("max") or 0) or None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        evs = events_of(view)
        if not evs:
            _empty(canvas, view, "nothing today")
            return
        tz = evs[0].tz
        now = view.now
        day0 = datetime.fromtimestamp(now, tz).replace(hour=0, minute=0, second=0, microsecond=0)
        day1 = (day0 + timedelta(days=1)).timestamp()
        mine = [e for e in upcoming(evs, now) if e.start < day1][: self.max]
        if not mine:
            _empty(canvas, view, "nothing more today")
            return
        for y, e in enumerate(mine):
            if y >= canvas.h:
                break
            if y == canvas.h - 1 and len(mine) > canvas.h:
                canvas.text_ellipsis(0, y, f"+{len(mine) - y} more", canvas.w, C_DIM)
                break
            running = e.start <= now and not e.allday
            when = "all day" if e.allday else "now" if running else _hm(e.start, tz)
            canvas.text(0, y, when.ljust(8)[: canvas.w], C_WHITE if running else C_GREY, bold=running)
            canvas.text_ellipsis(8, y, ("~ " if e.stale else "") + e.title, canvas.w - 8, C_GREY if e.stale else e.colour,
                                 bold=(running or e.info) and not e.stale)


class NextWidget:
    """The next event with a countdown (or the running one with the time left)."""

    size_hints = SizeHints((24, 3), (36, 4))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        item = next_event(view.items, view.now) if view.items else None
        if item is None:
            _empty(canvas, view, "no upcoming events")
            return
        e = Ev(item)
        now = view.now
        if e.start <= now and not e.allday:
            head, tail = "Now", f"ends in {countdown(e.end - now)}"
        elif e.allday and e.start <= now:
            head, tail = "Today", "all day"
        else:
            head, tail = "Next", f"in {countdown(e.start - now)}"
        canvas.text(0, 0, head, C_DIM, bold=True)
        canvas.text_ellipsis(len(head) + 1, 0, tail, max(0, canvas.w - len(head) - 1), C_WHITE, bold=True)
        canvas.text_ellipsis(0, 1, ("~ " if e.stale else "") + e.title, canvas.w, C_GREY if e.stale else e.colour,
                             bold=not e.stale)
        if canvas.h > 2:
            s = datetime.fromtimestamp(e.start, e.tz)
            line = s.strftime("%a %d %b") + (", all day" if e.allday else f" {_span(e)}")
            canvas.text_ellipsis(0, 2, line + (f"  {e.cal}" if e.cal else ""), canvas.w, C_GREY)


CalendarPlugin.widgets = {"agenda": AgendaWidget, "today": TodayWidget, "next": NextWidget}
