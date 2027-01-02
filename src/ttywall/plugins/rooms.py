"""rooms plugin (#811): now and next by room, from one ICS feed per room and/or a frab schedule
(docs/plugins/rooms.md).

With ``kind: instruments`` (#994) the rows are shared instruments: titles are hidden unless asked for, an "out of order"
keyword in the calendar counts, and the source has a board (``core/boards.py``) that marks one out of order by hand.

Read-only: ``GET`` of each room's feed address (a secret, never logged or put into a message, item or fact) and of the
public ``schedule.json``. Titles of a ``busy_only`` room never leave the plugin."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, AsyncIterator, Callable, Mapping

import aiohttp

import ttywall.core.boards as B
from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, C_YELLOW, fmt_age, read_capped, zone
from ttywall.plugins._frab import NotSchedule, Schedule
from ttywall.plugins._frab import parse as parse_schedule
from ttywall.plugins._ical import NotCalendar, clean, parse
from ttywall.plugins._rooms_box import RoomsPicture
from ttywall.plugins.calendar_ics import USER_AGENT, feed_url
from ttywall.render import resourcemodel as R
from ttywall.render import roomsmodel as M

MAX_ROOMS = 24
MAX_BYTES = 8_000_000
MAX_PER_ROOM = 40       # events kept per room (today and tomorrow)
BUSY = "In use"
BUSY_INSTRUMENT = "Busy"
OUT_KEYWORD = "out of order"    # the calendar keyword of instruments when none is given
OUT_BOARD, OUT_FIELD, OUT_KIND = "out", "out", "outoforder"
WINDOW_DAYS = 2
SOON_TICK = 30.0
AT_ONCE = 4             # requests in flight (the connection limit of a source): a request waits for its turn before
                        # its timeout starts, so 24 slow feeds do not time each other out

Event = tuple[str, str, float, float, bool, str]        # uid, title, start, end, allday, speakers


def _keywords(cfg: Mapping[str, Any]) -> list[str]:
    own = [k for k in (clean(x, 40).casefold() for x in cfg.get("out_keywords") or []) if k]
    return own or ([OUT_KEYWORD] if cfg.get("kind") == "instruments" else [])


def board_def(source: str, options: Mapping[str, Any]) -> B.BoardDef:
    """The "out of order" board of a source of instruments: a list of name and note."""
    names = tuple(clean(r.get("name") or "", 40) or f"Room {n}"
                  for n, r in enumerate(options.get("rooms") or [], start=1) if isinstance(r, Mapping))[:MAX_ROOMS]
    field = B.FieldDef(OUT_FIELD, "Out of order", "list", columns=("Name", "Note"), outages=True, resources=names,
                       verbatim=True)       # a name is compared with the source's own, in any script
    return B.BoardDef(source, OUT_BOARD, "Out of order", OUT_KIND, (field,))


class RoomsPlugin(Plugin):
    api = 1
    name = "rooms"
    title = "Rooms (now and next)"
    category = "time"
    summary = "Now and next by room or shared instrument, from calendar feeds or a conference schedule."
    keywords = ("instrument", "equipment", "lab", "machine", "out of order", "room", "booking", "ics", "pretalx",
                "frab", "conference", "schedule", "community", "library", "school", "coworking", "foyer")
    page_scenes = ("rooms",)
    default_interval = 300.0
    secrets = {f"url{n}": f"Calendar feed address (ICS URL or webcal://) of room {n} (the {n}. entry of `rooms`); "
                          "it grants read access, keep it secret" for n in range(1, MAX_ROOMS + 1)}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "kind": {"enum": ["rooms", "instruments"], "default": "rooms", "title": "What the rows are",
                     "description": "instruments (shared instruments and rooms): no titles unless asked for (\"Busy\"), "
                                    "\"out of order\" in an event title counts, and a board marks one out of order",
                     "x-ttywall": {"order": 0}},
            "rooms": {"type": "array", "maxItems": MAX_ROOMS, "title": "Rooms",
                      "description": "One row each, in this order. A room with a calendar address reads that feed (the "
                                     "1st row is the secret `url1`, the 2nd `url2`, and so on); a room without one "
                                     "takes its sessions from the schedule, by its name there. Empty with a schedule: "
                                     "all its rooms",
                      "items": {"type": "object", "additionalProperties": False, "required": ["name"], "properties": {
                          "name": {"type": "string", "minLength": 1, "maxLength": 40, "title": "Room name"},
                          "busy_only": {"type": "boolean", "default": False, "title": "Show \"In use\" only"}}},
                      "x-ttywall": {"order": 1, "row_secret": {"prefix": "url", "first": 1}}},
            "schedule_url": {"type": "string", "format": "uri", "maxLength": 512, "title": "Schedule address",
                             "description": "A public frab schedule.json, as pretalx publishes it: "
                                            "https://<server>/<event>/schedule/export/schedule.json (optional)",
                             "x-ttywall": {"order": 2}},
            "tracks": {"type": "array", "items": {"type": "string", "maxLength": 60}, "maxItems": 20,
                       "title": "Only these tracks", "description": "Schedule: names of the tracks to show (all when "
                                                                    "empty)",
                       "x-ttywall": {"order": 3, "advanced": True}},
            "show_speakers": {"type": "boolean", "default": False, "title": "Show speakers",
                              "description": "Schedule: speaker names under a session. No pictures or biographies, ever",
                              "x-ttywall": {"order": 4, "advanced": True}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "description": "Where the rooms are: times are shown in it, and feed events without a zone "
                                        "are read in it", "x-ttywall": {"order": 5}},
            "busy_only": {"type": "boolean", "default": False, "title": "Show \"In use\" for every room",
                          "description": "No event title is shown: the wall is visible to anyone who passes",
                          "x-ttywall": {"order": 6}},
            "allday": {"enum": ["notice", "booking"], "default": "notice", "title": "All-day entries",
                       "description": "notice: listed as a note (closed today, room moved) and the room's state comes "
                                      "from the timed events; booking: the room is in use all day",
                       "x-ttywall": {"order": 9}},
            "show_titles": {"type": "boolean", "default": False, "title": "Show event titles of instruments",
                            "description": "Instruments only. Titles often name people; off: \"Busy\"",
                            "x-ttywall": {"order": 7}},
            "out_keywords": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 10,
                             "title": "Out of order keywords",
                             "description": "An event whose title contains one of these marks the row out of order "
                                            "while it lasts. Empty: \"out of order\" for instruments, none for rooms",
                             "x-ttywall": {"order": 8, "advanced": True}},
            "free_text": {"type": "string", "maxLength": 20, "default": "Free", "title": "Word for a free room",
                          "x-ttywall": {"order": 10}},
            "soon_minutes": {"type": "integer", "minimum": 0, "maximum": 120, "default": 0, "title": "Mark \"soon\"",
                             "description": "A session starting within this many minutes becomes info, so that a "
                                            "rotation can hold the page (0: nothing is marked)",
                             "x-ttywall": {"order": 11, "unit": "min"}},
            "hide_empty_rooms": {"type": "boolean", "default": False, "title": "Hide rooms with nothing today",
                                 "x-ttywall": {"order": 12}},
            "time_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Time format",
                            "description": "inherit: 24 h in the text boxes; the page follows the server setting",
                            "x-ttywall": {"order": 13, "advanced": True}},
            "stale_after": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3, "title": "Stale after",
                            "description": "A feed that cannot be read keeps its last good events; after this many "
                                           "failed polls in a row the room is marked with their age",
                            "x-ttywall": {"order": 14, "advanced": True, "unit": "polls"}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        # (source, room key) -> (hash of the address, last good events, failed polls in a row, when read); memory only
        self._last: dict[tuple[str, str], tuple[str, list[Event] | None, int, float]] = {}

    @staticmethod
    def check_config(options: Mapping[str, Any], *, interval: float | None = None) -> None:
        if interval is not None and interval < 60:
            raise ValueError("calendar feeds are polled at most once a minute: use 1m or more")
        names = [str(r.get("name") or "").strip().casefold() for r in options.get("rooms") or []
                 if isinstance(r, Mapping)]
        if len(set(names)) != len(names):
            raise ValueError("rooms: every room needs its own name")

    async def _get(self, ctx: Context, url: str, what: str, accept: str) -> bytes:
        try:
            async with ctx.http().get(url, headers={"Accept": accept, "User-Agent": USER_AGENT}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"the server of {what} refused the address (HTTP {r.status})")
                if r.status != 200:
                    raise ConnectionError(f"the server of {what} answered HTTP {r.status}")
                return await read_capped(r, MAX_BYTES, what)
        except (AuthError, ConnectionError, asyncio.CancelledError):
            raise
        except asyncio.TimeoutError:
            raise TimeoutError(f"the server of {what} did not answer in time") from None
        except (aiohttp.ClientError, OSError) as e:  # their text can carry the URL, which is a secret
            raise ConnectionError(f"the server of {what} could not be reached ({type(e).__name__})") from None

    async def _feed(self, ctx: Context, url: str, what: str, start: datetime, end: datetime, tz: Any) -> list[Event]:
        data = await self._get(ctx, url, what, "text/calendar, */*;q=0.5")
        try:
            events, _skipped, _cut = await asyncio.get_running_loop().run_in_executor(None, parse, data, start, end, tz)
        except NotCalendar as e:
            raise ValueError(f"{what}: {e}") from None
        return [(e.uid, e.title, e.start, e.end, e.allday, "") for e in events]

    async def _schedule(self, ctx: Context, url: str) -> Schedule:
        data = await self._get(ctx, url, "the schedule", "application/json")
        tracks = [str(t) for t in ctx.config.get("tracks") or []]
        speakers = bool(ctx.config.get("show_speakers"))

        def read() -> Schedule:
            try:
                doc = json.loads(data)
            except (ValueError, RecursionError):
                raise NotSchedule("the schedule is not JSON") from None
            return parse_schedule(doc, tracks=tracks, speakers=speakers)

        return await asyncio.get_running_loop().run_in_executor(None, read)

    def _remember(self, key: tuple[str, str], mark: str, result: Any, now: float, strict: bool,
                  stale_after: int) -> tuple[list[Event] | None, bool, float]:
        """(events or None when never read, stale, when they were read), after this poll's ``result``."""
        kept_mark, last, fails, at = self._last.get(key, ("", None, 0, 0.0))
        if kept_mark != mark:           # another address: never show the old one's events
            last, fails, at = None, 0, 0.0
        if isinstance(result, Exception):
            fails += 1
        else:
            last, fails, at = result, 0, now
        if not strict:
            self._last[key] = (mark, last, fails, at)
        return last, last is not None and fails >= stale_after, at

    async def poll(self, ctx: Context) -> Snapshot:
        return await self._poll(ctx, strict=False)

    async def _poll(self, ctx: Context, *, strict: bool) -> Snapshot:
        cfg = ctx.config
        tzname = str(cfg.get("timezone") or "UTC")
        tz = zone(tzname)
        now = self._now()
        today = datetime.fromtimestamp(now, tz).replace(hour=0, minute=0, second=0, microsecond=0)
        horizon = today + timedelta(days=WINDOW_DAYS)
        schedule_url = str(cfg.get("schedule_url") or "").strip()
        if schedule_url:
            schedule_url = feed_url(schedule_url)
        stale_after = int(cfg.get("stale_after") or 3)
        rooms = [r for r in cfg.get("rooms") or [] if isinstance(r, Mapping)][:MAX_ROOMS]
        instruments = cfg.get("kind") == "instruments"
        hide = bool(cfg.get("busy_only") or (instruments and not cfg.get("show_titles")))
        busy_word = BUSY_INSTRUMENT if instruments else BUSY
        keywords = _keywords(cfg)
        specs: list[tuple[str, bool, str]] = []       # (name, busy_only, feed address or "")
        for n, r in enumerate(rooms, start=1):
            name = clean(r.get("name") or "", 40) or f"Room {n}"
            url = ctx.secret(f"url{n}")
            if not url and not schedule_url:
                raise ValueError(f"room {n}: no calendar address (and no schedule_url)")
            specs.append((name, bool(r.get("busy_only") or hide), feed_url(url) if url else ""))
        if not specs and not schedule_url:
            raise ValueError("add a room with a calendar address, or a schedule_url")

        jobs = [self._feed(ctx, url, f"the calendar of room {n}", today, horizon, tz)
                for n, (_, _, url) in enumerate(specs, start=1) if url]
        wants_schedule = bool(schedule_url) and (not specs or any(not url for _, _, url in specs))
        if wants_schedule:
            jobs.append(self._schedule(ctx, schedule_url))
        slots = asyncio.Semaphore(AT_ONCE)

        async def turn(job: Any) -> Any:
            async with slots:
                return await job

        # a failing or hanging feed costs one slot; the others go on
        results = list(await asyncio.gather(*(turn(j) for j in jobs), return_exceptions=True))
        for res in results:
            if isinstance(res, BaseException) and not isinstance(res, Exception):
                raise res
            if strict and isinstance(res, Exception):
                raise res
        errors = [r for r in results if isinstance(r, Exception)]
        mark_s = hashlib.sha256(f"{schedule_url}|{cfg.get('tracks')}|{cfg.get('show_speakers')}".encode()).hexdigest()
        schedule: Schedule | None = None
        schedule_stale, schedule_at = False, 0.0
        if wants_schedule:
            res = results.pop()
            kept, schedule_stale, schedule_at = self._remember((ctx.id, ""), mark_s, res, now, strict, stale_after)
            schedule = kept  # type: ignore[assignment]
        if not specs:
            if schedule is None:
                raise errors[0]
            specs = [(name, hide, "") for name in schedule.rooms[:MAX_ROOMS]]

        known = {r.casefold() for r in schedule.rooms} if schedule else set()
        if strict and schedule:
            for n, (name, _, url) in enumerate(specs, start=1):
                if not url and name.casefold() not in known:
                    raise ValueError(f"room {n}: the schedule has no room of this name")
        by_name: dict[str, list[Event]] = {}
        for t in schedule.talks if schedule else ():
            by_name.setdefault(t.room.casefold(), []).append((t.uid, t.title, t.start, t.end, False, t.speakers))
        lo, hi = today.timestamp(), horizon.timestamp()
        feeds = iter(results)
        items: list[Item] = []
        facts_rooms: list[dict[str, Any]] = []
        failing = 0
        fetched: list[float] = []
        live = 0                                        # rooms with something to show
        for i, (name, busy_only, url) in enumerate(specs):
            if url:
                mark = hashlib.sha256(url.encode()).hexdigest()
                res = next(feeds)
                events, stale, at = self._remember((ctx.id, f"feed:{name}"), mark, res, now, strict, stale_after)
                failing += 1 if isinstance(res, Exception) else 0
            else:
                stale, at = schedule_stale, schedule_at
                # a room the schedule does not name (a typing error, a renamed room) is unknown, never "free"
                events = None if name.casefold() not in known else [e for e in by_name.get(name.casefold(), [])
                                                                    if e[3] > lo and e[2] < hi]
            read = events is not None
            live += 1 if read and not stale else 0
            if read:
                fetched.append(at)
            facts_rooms.append({"id": str(i), "name": name, "read": read, "stale": stale, "since": int(at)})
            events = sorted(events or [], key=lambda e: (e[2], e[1]))
            broken = {n for n, e in enumerate(events) if any(k in (e[1] or "").casefold() for k in keywords)}
            events = [(*e, n in broken) for n, e in enumerate(events)]
            if busy_only and cfg.get("allday") != "booking":
                events = [e for e in events if not e[4] or e[6]]  # a note without its words would only say "In use"
            if len(events) > MAX_PER_ROOM:              # keep what is on and what comes
                events = [e for e in events if e[3] > now][:MAX_PER_ROOM]
            for uid, title, start, end, allday, speakers, out in events:
                if busy_only:
                    title = M.OUT_TITLE if out else busy_word
                else:
                    title = title or "(no title)"
                digest = hashlib.sha256(f"{uid}|{len(items)}".encode("utf-8", "replace")).hexdigest()[:12]
                labels = {"kind": "event", "room": str(i), "start": str(int(start)), "end": str(int(end)),
                          "allday": "1" if allday else "", "tz": tzname}
                if out:
                    labels["out"] = "1"
                if speakers and not busy_only:
                    labels["speakers"] = speakers
                when = "all day" if allday else f"{M.clock(start, tz)}-{M.clock(end, tz)}"
                items.append(Item(key=f"room/{i}/{digest}/{int(start)}", title=title,
                                  detail=f"{name}, {datetime.fromtimestamp(start, tz):%a %d %b} {when}", labels=labels))
        if errors and not live:      # nothing current at all: the source fails, its last picture is marked stale
            raise next((e for e in errors if isinstance(e, AuthError)), errors[0])
        for key in [k for k in self._last if k[0] == ctx.id and k[1].startswith("feed:")]:
            if key[1][5:] not in {name for name, _, url in specs if url}:
                del self._last[key]                     # a room that was removed drops its memory
        soon = int(cfg.get("soon_minutes") or 0)
        facts: dict[str, Any] = {
            "rooms": facts_rooms, "rooms_total": len(specs), "events": len(items), "feeds_failing": failing,
            "tz": tzname, "free_text": clean(cfg.get("free_text") or "Free", 20), "soon_minutes": soon,
            "hide_empty": bool(cfg.get("hide_empty_rooms")), "allday": str(cfg.get("allday") or "notice"),
            "busy_only": all(b for _, b, _ in specs), "fetched": int(min(fetched, default=now))}
        if instruments:
            facts["kind"] = "instruments"
        if cfg.get("time_format") in ("24h", "12h"):
            facts["time_format"] = cfg["time_format"]
        if schedule:
            facts["schedule"] = schedule.title
            credit = "  ".join(x for x in (schedule.title, schedule.url) if x)
            if credit:
                facts.update(credit=credit, credit_required=False)
        return Snapshot(items=_marked(tuple(items), soon, now), facts=facts)

    async def collect(self, ctx: Context) -> AsyncIterator[Snapshot]:
        """The poll loop. With ``soon_minutes`` the marks move between polls, and with instruments the board can change:
        both are published at once, without reading the feeds again."""
        eng, wake = None, None
        if ctx.config.get("kind") == "instruments":
            eng, wake = B.engine(), asyncio.Event()
            eng.configure(ctx.id, [board_def(ctx.id, ctx.config)])
            eng.add_waker(wake.set)
        else:
            B.engine().forget_source(ctx.id)    # the kind was changed while the source was failing
        failed = False
        try:
            while True:
                snap = await self.poll(ctx)
                if wake:
                    wake.clear()            # what changed during the poll is read now
                shown = _with_out(snap, eng, ctx.id)
                yield shown
                soon = int(ctx.config.get("soon_minutes") or 0)
                left = ctx.interval
                while left > 0:
                    step = min(SOON_TICK, left) if soon else left
                    left -= await _pause(wake, step)
                    if soon:
                        snap = replace(snap, items=_marked(snap.items, soon, self._now()))
                    new = _with_out(snap, eng, ctx.id)
                    if left > 0 and new != shown:
                        shown = new
                        yield shown
        except Exception:
            failed = True
            raise
        finally:
            if eng is not None:
                eng.remove_waker(wake.set)
                if not failed:      # feeds that cannot be read leave the board: a mark can still be set
                    eng.forget_source(ctx.id)

    async def test(self, ctx: Context) -> str:
        snap = await self._poll(ctx, strict=True)
        return f"connected; {snap.facts['rooms_total']} room(s), {snap.facts['events']} events today and tomorrow"


def _marked(items: tuple[Item, ...], soon: int, now: float) -> tuple[Item, ...]:
    """``info`` on the sessions that start within ``soon`` minutes, ``ok`` on the others."""
    if not soon:
        return items
    out = []
    for it in items:
        early = not it.labels["allday"] and not it.labels.get("out") and 0 < float(it.labels["start"]) - now <= soon * 60
        severity = Severity.INFO if early else Severity.OK
        out.append(it if it.severity is severity else replace(it, severity=severity))
    return tuple(out)


async def _pause(wake: asyncio.Event | None, seconds: float) -> float:
    """Sleep for ``seconds``, or until the board changes; returns the time that passed."""
    if wake is None:
        await asyncio.sleep(seconds)
        return seconds
    loop = asyncio.get_running_loop()
    began = loop.time()
    try:
        await asyncio.wait_for(wake.wait(), seconds)
    except asyncio.TimeoutError:
        return seconds
    wake.clear()
    return min(seconds, loop.time() - began)


def _with_out(snap: Snapshot, eng: "B.BoardEngine | None", source: str) -> Snapshot:
    """``out`` (the note) on the rows of the facts that are marked out of order on the board."""
    d = next((d for d in eng.defs(source) if d.kind == OUT_KIND), None) if eng else None
    if d is None:
        return snap
    marks = {name.casefold(): note for name, note in eng.value(d, d.fields[0])}
    rooms = [{**r, "out": marks[r["name"].casefold()]} if r["name"].casefold() in marks else r
             for r in snap.facts["rooms"]]
    return replace(snap, facts={**snap.facts, "rooms": rooms})


# ---- widgets -------------------------------------------------------------------------------------------------------

C_FREE, C_SOON = 6, 12


class _RoomsWidget:
    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        board = M.board(view)
        if board is None or not board.rows:
            text = "waiting for data" if board is None else f"no {board.noun}s with events today"
            if view.age is not None and view.status.state.value != "fresh":
                text += f" (data {fmt_age(view.age)} old)"
            canvas.text_ellipsis(0, 0, text, canvas.w, C_GREY)
            return
        self.draw(board, canvas, str(view.facts.get("time_format") or "24h"))

    def draw(self, board: M.Board, canvas: Canvas, hf: str) -> None:
        raise NotImplementedError


def _state(board: M.Board, row: R.Row) -> tuple[str, int]:
    if row.state == R.UNKNOWN:
        return "not read", C_DIM
    old = bool(board.state or row.stale_since)
    if row.state == R.OUT:
        word, colour = "out of order", C_YELLOW
    elif row.state == R.BUSY:
        word, colour = "in use", C_WHITE
    elif row.state == R.SOON and row.next:
        word, colour = f"in {max(1, int((row.next.start - board.now + 59) // 60))} min", C_SOON
    else:
        word, colour = board.free_text, C_FREE
    return ("~ " + word, C_GREY) if old else (word, colour)


def _until(board: M.Board, row: R.Row, hf: str) -> str:
    return "" if row.until is None else f"until {M.until(row.until, board, hf)}"


def _next(board: M.Board, row: R.Row, hf: str) -> str:
    return "" if row.next is None else f"{M.when(row.next.start, board, hf)} {row.next.title}"


def _on(row: R.Row) -> str:
    """The words of the "now" column."""
    return row.note if row.state == R.OUT else row.now.title if row.now else ""


def _footer(board: M.Board, canvas: Canvas, shown: int, y: int) -> None:
    """The last line: how many rooms did not fit, else why the data is old, else today's notices."""
    if y >= canvas.h:
        return
    if shown < len(board.rows):
        text, colour = f"+{len(board.rows) - shown} more {board.noun}s", C_DIM
    elif board.state:
        age = f", read {fmt_age(board.age)} ago" if board.age is not None else ""
        text, colour = f"~ {board.state}{age}", C_GREY
    elif board.notices:
        text, colour = "All day: " + " · ".join(f"{t} ({r})" for r, t in board.notices), C_SOON
    elif board.failing:
        text, colour = f"~ {board.failing} {board.noun}(s) with old or missing data", C_GREY
    else:
        return
    canvas.text_ellipsis(0, y, text, canvas.w, colour)


def _room_lines(board: M.Board, canvas: Canvas, per: int) -> int:
    """How many rooms fit, keeping a line for the footer when something has to be said there."""
    h = canvas.h
    if len(board.rows) * per <= h:
        return len(board.rows)
    return max(1, (h - 1) // per)


class RoomsWidget(RoomsPicture, _RoomsWidget):
    """One row per room: name, state, what is on and until when, what comes next."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Picture on graphics displays"}}}
    size_hints = SizeHints((40, 8), (100, 14))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.init_pixels(options or {})

    def draw(self, board: M.Board, canvas: Canvas, hf: str) -> None:
        w = canvas.w
        name_w = min(max(len(r.name) for r in board.rows), 16 if w >= 70 else 12)
        widest = 14 if any(r.state == R.OUT for r in board.rows) else 12      # "~ out of order"
        state_w = min(widest, max(len(_state(board, r)[0]) for r in board.rows))
        head = 1 if w >= 90 and canvas.h >= len(board.rows) + 2 else 0
        x = name_w + 1 + state_w + 1
        until_w = max([15 if hf == "12h" else 12] + [len(_until(board, r, hf)) + 1 for r in board.rows])
        wide = w >= 90
        longest = max([len(_on(r)) for r in board.rows] + [12])
        now_w = max(0, min((w - x - until_w) * 9 // 20, longest + 2)) if wide else 0
        if head:
            for cx, text in ((0, board.noun.upper()), (x, "NOW"), (x + now_w + 1 + until_w, "NEXT")):
                canvas.text_ellipsis(cx, 0, text, w - cx, C_DIM, bold=True)
        shown = _room_lines(board, canvas.sub(0, head, w, canvas.h - head), 1)
        for n, row in enumerate(board.rows[:shown]):
            y = head + n
            word, colour = _state(board, row)
            old = bool(board.state or row.stale_since)
            canvas.text_ellipsis(0, y, row.name, name_w, C_GREY if old else C_WHITE, bold=True)
            canvas.text_ellipsis(name_w + 1, y, word, state_w, colour, bold=row.state == R.FREE and not old)
            title = _on(row)
            taken = bool(row.now) or (row.state == R.OUT and row.until is not None)
            if wide:
                canvas.text_ellipsis(x, y, title, now_w, C_GREY if old else C_WHITE)
                canvas.text_ellipsis(x + now_w + 1, y, _until(board, row, hf), until_w - 1, C_GREY)
                canvas.text_ellipsis(x + now_w + 1 + until_w, y, _next(board, row, hf),
                                     w - (x + now_w + 1 + until_w), C_GREY)
            else:
                until = _until(board, row, hf)[6:]
                tail = title or _next(board, row, hf)
                room = w - x - (len(until) + 1 if taken and w - x > 18 else 0)
                canvas.text_ellipsis(x, y, tail, room, C_GREY if old or not title else C_WHITE)
                if taken and w - x > 18:
                    canvas.text(w - len(until), y, until, C_GREY)
        _footer(board, canvas, shown, canvas.h - 1 if shown < len(board.rows) else head + shown)


class NowNextWidget(_RoomsWidget):
    """Two columns, now and next: for narrow boxes. Two lines per room."""

    size_hints = SizeHints((40, 8), (60, 16))

    def draw(self, board: M.Board, canvas: Canvas, hf: str) -> None:
        w = min(canvas.w, 90)           # a narrow-box widget: in a wide one the columns stay together
        canvas = canvas.sub(0, 0, w, canvas.h)
        half = (w - 1) // 2
        canvas.text(0, 0, "NOW"[:w], C_DIM, bold=True)
        canvas.text(half + 1, 0, "NEXT"[: max(0, w - half - 1)], C_DIM, bold=True)
        body = canvas.sub(0, 1, w, canvas.h - 1)
        shown = _room_lines(board, body, 2)
        for n, row in enumerate(board.rows[:shown]):
            y = n * 2
            word, colour = _state(board, row)
            old = bool(board.state or row.stale_since)
            tail = _until(board, row, hf)
            label = f"{word} {tail}".strip() if w >= 50 else word
            name_w = max(0, w - len(label) - 1)
            body.text_ellipsis(0, y, row.name, name_w, C_GREY if old else C_WHITE, bold=True)
            body.text_ellipsis(max(0, w - len(label)), y, label, len(label), colour)
            body.text_ellipsis(0, y + 1, _on(row) or "-", half, C_GREY if old else C_WHITE)
            body.text_ellipsis(half + 1, y + 1, _next(board, row, hf) or "-", w - half - 1, C_GREY)
        _footer(board, body, shown, body.h - 1 if shown < len(board.rows) else shown * 2)


RoomsPlugin.widgets = {"rooms": RoomsWidget, "now_next": NowNextWidget}
