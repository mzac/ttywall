"""household plugin (#825): which bin goes out, whose turn it is, what is for dinner and what is coming up
(docs/plugins/household.md).

Bin days, events and dinners come from ICS feeds (secret addresses, ``GET`` only); the rota is typed in the source and
"done", "swap", the week's dinners and the privacy level are a board (``core/boards.py``). Nothing is written back
anywhere. Names are personal data: everything published goes through ``core.household.redact`` first, so a hidden name
is in no item and no fact."""
from __future__ import annotations

import asyncio
import logging
import time as _time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping

import aiohttp

import ttywall.core.boards as B
import ttywall.core.household as H
from ttywall.plugin_api import (AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView,
                                TermProfile)
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREY, C_WHITE, notice, read_capped, zone
from ttywall.plugins._ical import Event, NotCalendar, clean, parse
from ttywall.plugins.calendar_ics import USER_AGENT, feed_url
from ttywall.render import householdmodel as M

log = logging.getLogger(__name__)

FEEDS = ("bins", "events", "dinner")
FEED_EVERY = 1800.0
FEED_RETRY = 300.0
FEED_BYTES = 4_000_000
AHEAD_DAYS = {"bins": 60, "events": 14, "dinner": 8}
MOST_EVENTS = 8
FEED_WORD = {"bins": "the bin calendar", "events": "the family calendar", "dinner": "the dinner calendar"}


def _row(required: list[str], properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": required, "properties": properties}


def _text(title: str, n: int, **more: Any) -> dict[str, Any]:
    return {"type": "string", "maxLength": n, "title": title, **more}


def board_def(source: str, options: Mapping[str, Any]) -> B.BoardDef:
    """The board of a ``household`` source: who may be named and this week's dinners."""
    fields = (
        B.FieldDef("privacy", "Names shown as", "choice", choices=H.LEVELS),
        B.FieldDef("dinner", "Dinners", "list", columns=H.COLUMNS, dinner=True),
    )
    try:
        tz = zone(str(options.get("timezone") or "UTC")).key
    except Exception:  # noqa: BLE001  options of a bootstrap file: the source then says so
        tz = "UTC"
    title = clean(str(options.get("title") or ""), 60) or "Household"
    return B.BoardDef(source, H.BOARD_ID, title, H.KIND, fields, tz=tz, home=H.home(options))


class HouseholdPlugin(Plugin):
    api = 1
    name = "household"
    title = "Household (bins, turns and dinner)"
    category = "time"
    summary = "Which bin goes out tonight, whose turn it is, what is for dinner and what is coming up."
    keywords = ("bins", "bin day", "garbage", "recycling", "chores", "rota", "dinner", "meals", "family", "home")
    page_scenes = ("household",)
    default_interval = 60.0
    secrets = {"bins_url": "Calendar feed (ICS URL or webcal://) with the collection days, such as a council's "
                           "(optional); keep it secret",
               "events_url": "Calendar feed of the family's events, shown as coming up (optional); keep it secret",
               "dinner_url": "Calendar feed of dinners, one event a day (optional; the typed list wins); keep it secret"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {**_text("Name of the board", 60, description="Such as Our week"), "x-ttywall": {"order": 0}},
            "bins": {"type": "array", "maxItems": H.MAX_BINS, "title": "Bins",
                     "description": "An event of the bin calendar whose title holds the keyword is a collection of "
                                    "that bin",
                     "items": _row(["keyword", "name"], {
                         "keyword": _text("Keyword", 40, description="Such as recycling"),
                         "name": _text("Bin", 30, description="Such as Blue bin"),
                         "colour": {"enum": list(H.COLOURS), "title": "Colour", "default": "grey"},
                         "icon": {"enum": list(H.ICONS), "title": "Icon", "default": "general"},
                         "contents": _text("What goes in", 40, description="Such as Paper and card")}),
                     "x-ttywall": {"order": 1}},
            "turns": {"type": "array", "maxItems": H.MAX_TURNS, "title": "Turns",
                      "description": "Who does what; the turn moves on to the next person by itself",
                      "items": _row(["task", "people"], {
                          "task": _text("Task", 40, description="Such as Dishwasher"),
                          "people": _text("Who, in order", 200, description="First names or initials, separated by commas"),
                          "every": {"enum": list(H.EVERY), "title": "Changes every", "default": "day"},
                          "start": _text("First turn on", 10, description="Such as 2027-01-04")}),
                      "x-ttywall": {"order": 2}},
            "people": {"type": "array", "maxItems": 30, "items": {"type": "string", "maxLength": 30},
                       "title": "Other names",
                       "description": "Names that are in no turn but may stand in an event, a dish or a date (Grandma): "
                                      "they are reduced to initials or hidden too",
                       "x-ttywall": {"order": 3}},
            "privacy": {"enum": list(H.LEVELS), "default": H.DEFAULT_LEVEL, "title": "Names shown as",
                        "description": "initials (default), names, or hidden (no name at all, events read Busy). The "
                                       "board, a key and MQTT change it for the moment",
                        "x-ttywall": {"order": 4}},
            "dates": {"type": "array", "maxItems": H.MAX_DATES, "title": "Marked dates",
                      "description": "Days to count down to: a holiday, a trip",
                      "items": _row(["date"], {"date": _text("Date", 10, description="Such as 2027-03-15"),
                                               "name": _text("Name", 40, description="Such as Seaside")}),
                      "x-ttywall": {"order": 5}},
            "evening": {"type": "string", "maxLength": 5, "default": "17:00", "title": "Evening from",
                        "description": "From this time on the day before, the reminder is on",
                        "x-ttywall": {"order": 6}},
            "collected_by": {"type": "string", "maxLength": 5, "default": "09:00", "title": "Collected by",
                             "description": "On the collection day the bin is shown until this time",
                             "x-ttywall": {"order": 7}},
            "remind": {"type": "boolean", "default": False, "title": "Remind the evening before",
                       "description": "An info entry from the evening before a collection",
                       "x-ttywall": {"order": 8}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "x-ttywall": {"order": 9}},
            "time_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Time format",
                            "description": "inherit: 24 h in the text boxes; the page follows the server setting",
                            "x-ttywall": {"order": 10, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = _time.time) -> None:
        self._now = now

    @staticmethod
    def check_config(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        return H.check_options(options)

    async def _feed(self, ctx: Context, kind: str, url: str, now: float, tz: Any) -> list[Event]:
        """The events of one feed, from today on."""
        what = FEED_WORD[kind]
        try:
            async with ctx.http().get(feed_url(url), headers={"Accept": "text/calendar, */*;q=0.5",
                                                              "User-Agent": USER_AGENT}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"the server of {what} refused the address (HTTP {r.status})")
                if r.status != 200:
                    raise ConnectionError(f"the server of {what} answered HTTP {r.status}")
                data = await read_capped(r, FEED_BYTES, what)
        except (AuthError, ConnectionError, asyncio.CancelledError):
            raise
        except asyncio.TimeoutError:
            raise TimeoutError(f"the server of {what} did not answer in time") from None
        except (aiohttp.ClientError, OSError) as e:  # their text can carry the URL, which is a secret
            raise ConnectionError(f"the server of {what} could not be reached ({type(e).__name__})") from None
        start = datetime.fromtimestamp(now, tz).replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=AHEAD_DAYS[kind])
        try:
            events, _skipped, _cut = await asyncio.get_running_loop().run_in_executor(None, parse, data, start, end, tz)
        except NotCalendar as e:
            raise ValueError(f"{what}: {e}") from None
        return events

    def snapshot(self, eng: B.BoardEngine, d: B.BoardDef, options: Mapping[str, Any],
                 feeds: Mapping[str, list[Event] | None], failed: Mapping[str, str], now: float) -> Snapshot:
        """``feeds``: the events last read of every feed that has an address (None: never read)."""
        assert d.home is not None
        tz = zone(d.tz)
        when = datetime.fromtimestamp(now, tz)
        today = when.date()
        level = eng.privacy(d)
        rows = eng.value(d, d.field_def("dinner"))
        people = eng.people(d)

        def day_of(t: float) -> date:
            return datetime.fromtimestamp(t, tz).date()

        bins = [{"name": H.text(b.get("name"), 30), "colour": b.get("colour") if b.get("colour") in H.COLOURS else "grey",
                 "icon": b.get("icon") if b.get("icon") in H.ICONS else "general",
                 "contents": H.text(b.get("contents"), 40)} for b in (options.get("bins") or [])[:H.MAX_BINS]]
        collections = H.collections_of(options.get("bins") or [], ((day_of(e.start), e.title)
                                                                   for e in feeds.get("bins") or ()), today)
        turns = [{"task": t.task, **H.person(who, people, "names"), "done": done, "swapped": swapped, "every": t.every}
                 for t, who, done, swapped in H.turns_on(d.home.turns, today, eng.clock_state(d))]
        from_feed = {}
        for e in feeds.get("dinner") or ():
            from_feed.setdefault(day_of(e.start), clean(e.title, 60))
        dinner = []
        for day in (today, today + timedelta(days=1)):
            dish, cook, at = H.dinner_on(rows, day)
            dinner.append({"date": day.isoformat(), "dish": dish or from_feed.get(day, ""),
                           "cooks": [H.person(n, people, "names") for n in H.names_in(cook)], "time": at})
        events = []
        for e in feeds.get("events") or ():
            if e.end <= now or len(events) >= MOST_EVENTS:
                continue
            title, found = H.tagged(clean(e.title, 80) or "(no title)", people)
            events.append({"start": int(e.start), "end": int(e.end), "allday": e.allday, "title": title,
                           "people": [H.person(p, people, "names") for p in found[:3]]})
        mark = H.next_mark(options, today)
        facts: dict[str, Any] = {
            "privacy": "names", "people": list(people), "tz": d.tz, "title": d.label, "bins": bins,
            "collections": [[c.isoformat(), list(i)] for c, i in collections[:6]],
            "evening": H.minutes(options.get("evening"), 17 * 60),
            "collected_by": H.minutes(options.get("collected_by"), 9 * 60),
            "turns": turns, "dinner": dinner, "events": events,
            "mark": {"date": mark[0].isoformat(), "name": mark[1]} if mark else None,
            "feeds": sorted(feeds), "failed": dict(failed), "unread": sorted(k for k, v in feeds.items() if v is None)}
        if str(options.get("time_format") or "inherit") in ("24h", "12h"):
            facts["time_format"] = options["time_format"]
        facts = H.redact(facts, level)  # nothing that is published carries more than the level allows
        items = []
        nxt = M.next_collection(facts, now)
        if options.get("remind") and nxt and nxt.days == 1 and when.hour * 60 + when.minute >= facts["evening"]:
            names = " and ".join(b["name"] for b in nxt.bins)
            items.append(Item(f"bins/{nxt.date.isoformat()}", f"{names} out tonight", Severity.INFO,
                              "collected tomorrow", labels={"kind": "bins"}))
        return Snapshot(items=tuple(items), facts=facts)

    async def run(self, ctx: Context) -> None:
        eng = B.engine()
        wake = asyncio.Event()
        d = board_def(ctx.id, ctx.config)
        eng.configure(ctx.id, [d])
        feeds: dict[str, list[Event] | None] = {}
        due: dict[str, float] = {}
        failed: dict[str, str] = {}
        eng.add_waker(wake.set)
        try:
            while True:
                now = self._now()
                tz = zone(d.tz)
                for kind in FEEDS:
                    url = ctx.secret(f"{kind}_url")
                    if not url:
                        feeds.pop(kind, None)
                        failed.pop(kind, None)
                        continue
                    feeds.setdefault(kind, None)
                    if now < due.get(kind, 0.0):
                        continue
                    try:
                        feeds[kind] = await self._feed(ctx, kind, url, now, tz)
                        due[kind] = now + FEED_EVERY
                        failed.pop(kind, None)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001 the rest of the board goes on with what it has
                        log.warning("%s: %s", ctx.id, e)
                        due[kind] = now + FEED_RETRY
                        failed[kind] = f"{FEED_WORD[kind]} cannot be read"
                now = self._now()
                wake.clear()
                ctx.publish(self.snapshot(eng, d, ctx.config, feeds, failed, now))
                local = datetime.fromtimestamp(now, tz)
                midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=tz).timestamp()
                marks = [local.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0).timestamp()
                         for m in (H.minutes(ctx.config.get("evening"), 17 * 60),
                                   H.minutes(ctx.config.get("collected_by"), 9 * 60))]
                ahead = min([t for t in marks if t > now] + [midnight]) - now
                try:
                    await asyncio.wait_for(wake.wait(), max(0.05, min(ctx.interval, ahead + 0.01)))
                except asyncio.TimeoutError:
                    pass
        finally:
            eng.remove_waker(wake.set)
            eng.forget_source(ctx.id)

    async def test(self, ctx: Context) -> str:
        home = H.home(ctx.config)
        said = [f"{len(ctx.config.get('bins') or [])} bin(s), {len(home.turns)} turn(s)"]
        tz = zone(str(ctx.config.get("timezone") or "UTC"))
        for kind in FEEDS:
            url = ctx.secret(f"{kind}_url")
            if not url:
                continue
            events = await self._feed(ctx, kind, url, self._now(), tz)
            if kind == "bins":
                found = H.collections_of(ctx.config.get("bins") or [],
                                         ((datetime.fromtimestamp(e.start, tz).date(), e.title) for e in events),
                                         datetime.fromtimestamp(self._now(), tz).date())
                said.append(f"{len(found)} collection day(s) in the next {AHEAD_DAYS[kind]} days")
            else:
                said.append(f"{len(events)} event(s) in {FEED_WORD[kind]}")
        return "; ".join(said)


# ---- widgets ------------------------------------------------------------------------------------------------------

_PRIVACY = {"type": "object", "additionalProperties": False,
            "properties": {"privacy": {"enum": list(H.LEVELS), "title": "Names in this box",
                                       "description": "Shows less than the source's level, never more"}}}


class _Widget:
    options_schema = _PRIVACY

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.privacy = str((options or {}).get("privacy") or "names")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        home = M.home_of(view, view.now, self.privacy)
        if home is None:
            notice(canvas, view, M.problem(view) or "waiting for data")
            return
        if home.state and canvas.h > 2:  # the last line says that this is old
            canvas.text_ellipsis(0, canvas.h - 1, f"~ {home.state}: old data", canvas.w, C_GREY)
            canvas = canvas.sub(0, 0, canvas.w, canvas.h - 1)
        self.draw(home, canvas, str(view.facts.get("time_format") or "24h"))

    def draw(self, home: M.Home, canvas: Canvas, hf: str) -> None:
        raise NotImplementedError


def _lines(canvas: Canvas, lines: list[tuple[str, int, bool]]) -> None:
    for y, (line, colour, bold) in enumerate(lines[:canvas.h]):
        canvas.text_ellipsis(0, y, line, canvas.w, colour, bold=bold)


class BinsWidget(_Widget):
    """Tonight's and the next collections."""

    size_hints = SizeHints((40, 8), (48, 10), None, "both")

    def draw(self, home: M.Home, canvas: Canvas, hf: str) -> None:
        lines: list[tuple[str, int, bool]] = []
        if home.bins_error:
            lines.append((home.bins_error, C_GREY, False))
        nxt = home.collection
        if nxt is None:
            lines.append((home.bins_none, C_GREY, False))
        else:
            lines.append((M.bins_headline(nxt), C_WHITE, True))
            for b in nxt.bins:
                lines.append((f"  {b['name']}" + (f": {b['contents']}" if b["contents"] else ""), C_CYAN, False))
            lines.append((f"  collected {M.when(nxt.date, home.date, long=True)}", C_GREY, False))
            if home.later:
                lines.append(("Then", C_GREY, True))
                for c in home.later:
                    names = ", ".join(b["name"] for b in c.bins)
                    lines.append((f"  {M.when(c.date, home.date):<12} {names}", C_GREY, False))
        _lines(canvas, lines)


class TurnsWidget(_Widget):
    """Who does what today."""

    size_hints = SizeHints((40, 8), (48, 10), None, "both")

    def draw(self, home: M.Home, canvas: Canvas, hf: str) -> None:
        canvas.text_ellipsis(0, 0, "Whose turn today", canvas.w, C_GREY, bold=True)
        if not home.turns:
            canvas.text_ellipsis(0, 1, "no turns in the source", canvas.w, C_GREY)
        room = max(0, canvas.h - 1)
        shown = home.turns if len(home.turns) <= room else home.turns[:max(0, room - 1)]
        for y, t in enumerate(shown, 1):
            right = t.who + ("  done" if t.done else "")
            canvas.text_ellipsis(0, y, f"{y} {t.task}", max(0, canvas.w - len(right) - 1), C_DIM if t.done else C_WHITE)
            canvas.text_ellipsis(max(0, canvas.w - len(right)), y, right, len(right), C_DIM if t.done else C_CYAN,
                                 bold=not t.done)
        if len(shown) < len(home.turns):
            canvas.text_ellipsis(0, len(shown) + 1, f"+{len(home.turns) - len(shown)} more", canvas.w, C_GREY)


class DinnerWidget(_Widget):
    """Dinner today and tomorrow."""

    size_hints = SizeHints((40, 8), (48, 8), None, "both")

    def draw(self, home: M.Home, canvas: Canvas, hf: str) -> None:
        lines: list[tuple[str, int, bool]] = [("Dinner today", C_GREY, True)]
        if home.dinner_error:
            lines.append((home.dinner_error, C_GREY, False))
        today, tomorrow = home.dinner
        lines.append((today.dish or "nothing planned", C_WHITE if today.dish else C_GREY, bool(today.dish)))
        cooks = M.cooks_line(today, hf)
        if cooks:
            lines.append((cooks, C_CYAN, False))
        lines += [("", C_GREY, False), ("Tomorrow", C_GREY, True),
                  (tomorrow.dish or "nothing planned", C_GREY, False)]
        _lines(canvas, lines)


class EventsWidget(_Widget):
    """What is coming up, and the days to the next marked date."""

    size_hints = SizeHints((40, 8), (60, 10), None, "both")

    def draw(self, home: M.Home, canvas: Canvas, hf: str) -> None:
        lines: list[tuple[str, int, bool]] = []
        if home.mark:
            lines.append((f"{M.days_text(home.mark.days)}  {home.mark.name}", C_CYAN, True))
        lines.append(("Coming up", C_GREY, True))
        if home.events_error:
            lines.append((home.events_error, C_GREY, False))
        if not home.events:
            lines.append(("nothing in the next two weeks" if home.has_events else "no family calendar", C_GREY, False))
        dw = max((len(e.day) for e in home.events), default=0)
        for e in home.events:
            who = ", ".join(p[0] for p in e.people)
            lines.append((f"{e.day:<{max(5, dw)}} {M.clock_of(e, home.tz, hf):<8} {e.title}" + (f"  ({who})" if who else ""),
                          C_WHITE, False))
        _lines(canvas, lines)


HouseholdPlugin.widgets = {"bins": BinsWidget, "turns": TurnsWidget, "dinner": DinnerWidget, "events": EventsWidget}
