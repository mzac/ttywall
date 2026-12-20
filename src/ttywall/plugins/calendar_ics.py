"""calendar plugin: events of an ICS calendar feed, a CalDAV calendar or Home Assistant calendar entities
(docs/plugins/calendar.md).

Read-only: one ``GET`` of the feed URL (CalDAV: one ``REPORT`` calendar-query; Home Assistant: one ``GET`` per entity), which is a credential (Google's "secret address", an Outlook or Nextcloud
share link) and therefore a secret; it is never logged, put in a message, an item or a fact. Event times are kept as
epoch seconds in the item labels, and the widgets count from ``view.now``, so a countdown stays right between polls.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, fmt_age, read_capped, zone
from ttywall.plugins._caldav import ALLOWED_METHODS, HA_ENTITY, caldav_objects, ha_events, report_body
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
    title = "Calendar (ICS, CalDAV, Home Assistant)"
    category = "generic"
    summary = "Upcoming events of an ICS feed, a CalDAV calendar or Home Assistant calendars: agenda, next, today."
    keywords = ("ics", "ical", "caldav", "nextcloud", "radicale", "home assistant", "agenda", "events", "schedule", "google calendar", "outlook")
    default_interval = 600.0
    secrets = {"url": "Calendar feed address (ICS URL, or webcal://) or, for CalDAV, the calendar's address; it "
                      "grants read access, keep it secret",
               **{f"url{n}": f"Address of the extra calendar {n - 1} (the {n - 1}. entry of `calendars`); keep it secret"
                  for n in range(2, MAX_FEEDS + 2)},
               "username": "CalDAV user name",
               "password": "CalDAV password or app password (use an app password, never the main one)",
               "token": "Home Assistant long-lived access token (kind `homeassistant`)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "kind": {"enum": ["ics", "caldav", "homeassistant"], "default": "ics", "title": "Kind",
                     "description": "ics: a feed address; caldav: a CalDAV calendar (user name and password); "
                                    "homeassistant: calendar.* entities read through Home Assistant's API",
                     "x-ttywall": {"order": 0}},
            "ha_url": {"type": "string", "format": "uri", "title": "Home Assistant URL",
                       "description": "kind homeassistant: http(s)://host:8123", "x-ttywall": {"order": 10}},
            "supervisor": {"type": "boolean", "default": False, "title": "Use the Supervisor's proxy",
                           "description": "kind homeassistant, Home Assistant app only, and only when the app option "
                                          "'homeassistant_via_supervisor' is on: read through the Supervisor with "
                                          "no token of your own. ha_url is then ignored",
                           "x-ttywall": {"order": 10.5, "advanced": True}},
            "entity": {"type": "string", "maxLength": 90, "title": "Calendar entity",
                       "description": "kind homeassistant: the entity id, e.g. calendar.family",
                       "x-ttywall": {"order": 11}},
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
                          "description": "Further calendars merged into the same agenda (of the same kind). The 1st "
                                         "entry reads the secret `url2`, the 2nd `url3`, and so on (kind "
                                         "homeassistant: each has an `entity` instead); each has its own name, "
                                         "colour and \"Busy only\". In the web form each row holds its own "
                                         "write-only address, and moving or removing a row takes it along",
                          "items": {"type": "object", "additionalProperties": False, "properties": {
                              "name": {"type": "string", "maxLength": 40, "title": "Name"},
                              "entity": {"type": "string", "maxLength": 90, "title": "Calendar entity",
                                         "description": "calendar.name (kind homeassistant only)"},
                              "color": {"enum": list(COLOURS), "default": "cyan", "title": "Colour"},
                              "busy_only": {"type": "boolean", "default": False, "title": "Show \"Busy\" only"}}},
                          "x-ttywall": {"order": 6, "row_secret": {"prefix": "url", "first": 2}}},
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
        if str(options.get("kind") or "ics") == "homeassistant":
            if not options.get("ha_url") and options.get("supervisor") is not True:
                raise ValueError("kind homeassistant needs ha_url (http(s)://host:8123)")
            ents = [options.get("entity")] + [c.get("entity") for c in options.get("calendars") or []
                                              if isinstance(c, Mapping)]
            for e in ents:
                if not isinstance(e, str) or not HA_ENTITY.fullmatch(e):
                    raise ValueError("kind homeassistant needs a calendar entity id (calendar.name) for every calendar")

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

    async def _caldav(self, ctx: Context, url: str, start: datetime, end: datetime) -> bytes:
        """One ``REPORT`` calendar-query (a read) with HTTP basic auth; the multistatus answer is returned."""
        method = "REPORT"
        assert method in ALLOWED_METHODS
        user, pw = ctx.secret("username", required=True), ctx.secret("password", required=True)
        try:
            async with ctx.http().request(
                    method, url, data=report_body(start, end), allow_redirects=False,
                    headers={"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode(),
                             "Depth": "1", "Content-Type": "application/xml; charset=utf-8",
                             "Accept": "application/xml, text/xml", "User-Agent": USER_AGENT}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"the CalDAV server refused the user name or password (HTTP {r.status})")
                if r.status in (301, 302, 303, 307, 308):
                    raise ConnectionError("the CalDAV address redirects: use the calendar's final address")
                if r.status not in (200, 207):
                    raise ConnectionError(f"the CalDAV server answered HTTP {r.status}")
                return await read_capped(r, MAX_BYTES, "the CalDAV answer")
        except (AuthError, ConnectionError, asyncio.CancelledError):
            raise
        except asyncio.TimeoutError:
            raise TimeoutError("the CalDAV server did not answer in time") from None
        except (aiohttp.ClientError, OSError) as e:
            raise ConnectionError(f"the CalDAV server could not be reached ({type(e).__name__})") from None

    async def _ha(self, ctx: Context, entity: str, start: datetime, end: datetime) -> Any:
        """``GET /api/calendars/<entity>?start&end`` (a read) with the long-lived token."""
        if not HA_ENTITY.fullmatch(entity):
            raise ValueError("not a calendar entity id (calendar.name)")
        if ctx.config.get("supervisor") is True:
            # the server sets TTYWALL_HA_SUPERVISOR_PROXY=1 only in Home Assistant app mode with the app option on
            token = os.environ.get("SUPERVISOR_TOKEN") if os.environ.get("TTYWALL_HA_SUPERVISOR_PROXY") == "1" else None
            if not token:
                raise AuthError("the Supervisor proxy is not enabled: turn on the app option "
                                "'homeassistant_via_supervisor' (Home Assistant app only)")
            base = (os.environ.get("TTYWALL_HA_SUPERVISOR_URL") or "http://supervisor").rstrip("/") + "/core"
        else:
            base = str(ctx.config.get("ha_url") or "").strip().rstrip("/")
            if not re.match(r"^https?://[^/\s]+$", base, re.I):
                raise ValueError("ha_url must be http(s)://host[:port]")
            token = ctx.secret("token", required=True)
        try:
            async with ctx.http().get(f"{base}/api/calendars/{entity}", allow_redirects=False,
                                      params={"start": start.isoformat(), "end": end.isoformat()},
                                      headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}) as r:
                if r.status in (401, 403):
                    raise AuthError("Home Assistant rejected the access token")
                if r.status == 404:
                    raise ConnectionError("Home Assistant has no such calendar entity")
                if r.status != 200:
                    raise ConnectionError(f"Home Assistant answered HTTP {r.status}")
                return json.loads(await read_capped(r, MAX_BYTES, "the Home Assistant answer"))
        except (AuthError, ConnectionError, asyncio.CancelledError):
            raise
        except asyncio.TimeoutError:
            raise TimeoutError("Home Assistant did not answer in time") from None
        except (aiohttp.ClientError, OSError) as e:
            raise ConnectionError(f"Home Assistant could not be reached ({type(e).__name__})") from None
        except ValueError:
            raise ValueError("Home Assistant did not answer with JSON") from None

    @staticmethod
    def _feeds(config: Mapping[str, Any]) -> list[tuple[str, str, int, bool, str]]:
        """(secret name, calendar name, colour, busy_only, entity) of every feed: the source's own, then ``calendars``."""
        out = [("url", clean(config.get("name") or "", 40), COLOURS.get(str(config.get("color") or "cyan"), 6),
                bool(config.get("busy_only")), str(config.get("entity") or ""))]
        for n, c in enumerate((config.get("calendars") or [])[:MAX_FEEDS], start=2):
            c = c if isinstance(c, Mapping) else {}
            out.append((f"url{n}", clean(c.get("name") or "", 40), COLOURS.get(str(c.get("color") or "cyan"), 6),
                        bool(c.get("busy_only")), str(c.get("entity") or "")))
        return out

    async def _events(self, ctx: Context, kind: str, spec: tuple[str, str, int, bool, str], tz: Any,
                      today0: datetime, horizon: datetime) -> tuple[list[Event], int, bool]:
        loop = asyncio.get_running_loop()
        if kind == "homeassistant":
            data = await self._ha(ctx, spec[4], today0, horizon)
            return (*ha_events(data, today0, horizon, tz), False)
        url = feed_url(ctx.secret(spec[0], required=True))
        try:  # a big feed costs CPU: parsed off the event loop (pure function, no shared state)
            if kind == "caldav":
                answer = await self._caldav(ctx, url, today0, horizon)

                def many() -> tuple[list[Event], int, bool]:
                    objects, cut = caldav_objects(answer)
                    evs: list[Event] = []
                    sk = 0
                    for obj in objects:
                        try:
                            e, s, c = parse(obj, today0, horizon, tz)
                        except NotCalendar:
                            sk += 1
                            continue
                        evs += e
                        sk += s
                        cut = cut or c
                    evs.sort(key=lambda x: (x.start, x.title))
                    return evs, sk, cut
                return await loop.run_in_executor(None, many)
            return await loop.run_in_executor(None, parse, await self._fetch(ctx, url), today0, horizon, tz)
        except NotCalendar as e:
            raise ValueError(str(e)) from None

    @staticmethod
    def _mark(ctx: Context, kind: str, spec: tuple[str, str, int, bool, str]) -> str:
        """What the kept events are tied to: the secret address, or the Home Assistant address and entity."""
        if kind == "homeassistant":
            where = "supervisor" if ctx.config.get("supervisor") is True else ctx.config.get("ha_url")
            return hashlib.sha256(f"{where}|{spec[4]}".encode()).hexdigest()
        extra = f"|{ctx.secret('username')}" if kind == "caldav" else ""
        return hashlib.sha256((str(ctx.secret(spec[0], required=True)) + extra).encode()).hexdigest()

    async def _feed(self, ctx: Context, idx: int, spec: tuple[str, str, int, bool, str], now: float, tz: Any,
                    tzname: str, today0: datetime, horizon: datetime, words: list[str]) -> tuple[list[Item], int, bool]:
        _secret, cal, colour, busy_only, _entity = spec
        events, skipped, cut = await self._events(ctx, str(ctx.config.get("kind") or "ics"), spec, tz, today0, horizon)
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
        kind = str(ctx.config.get("kind") or "ics")
        marks = [self._mark(ctx, kind, spec) for spec in feeds]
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
