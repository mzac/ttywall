"""schoolday plugin (#822): which period it is and how long until the bell, from a timetable typed in the source or
pasted on the Boards page (docs/plugins/schoolday.md).

Nothing is fetched unless the optional holiday calendar (a secret address, ``GET`` only) is set. Today's override is a
board (``core/boards.py``): the keyboard, MQTT, the API and the Boards page set it, and it ends at local midnight.
It raises no problems. Labels only, never the names of pupils or teachers."""
from __future__ import annotations

import asyncio
import logging
import time as _time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping

import aiohttp

import ttywall.core.boards as B
import ttywall.core.schoolday as S
from ttywall.plugin_api import AuthError, Canvas, Context, Plugin, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, bar, draw_big, notice, read_capped, zone
from ttywall.plugins._ical import NotCalendar, clean, parse
from ttywall.plugins.calendar_ics import USER_AGENT, feed_url
from ttywall.render import schooldaymodel as M

log = logging.getLogger(__name__)

FEED_EVERY = 6 * 3600.0
FEED_RETRY = 300.0
FEED_BYTES = 4_000_000
BELL_LATE = 30.0                # a bell found later than this is not rung
C_NOW, C_BREAK = 12, 6


def _row_schema(required: list[str], properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": required, "properties": properties}


def _text(title: str, n: int, **more: Any) -> dict[str, Any]:
    return {"type": "string", "maxLength": n, "title": title, **more}


class SchoolDayPlugin(Plugin):
    api = 1
    name = "schoolday"
    title = "School day (period now and the bell)"
    category = "time"
    summary = "Which period it is and how long until the bell, from your own timetable."
    keywords = ("school", "timetable", "bell", "period", "lesson", "break", "lunch", "youth club", "class")
    page_scenes = ("schoolday",)
    default_interval = 30.0
    secrets = {"holidays_url": "Calendar feed address (ICS URL or webcal://) of the holidays: every all-day event is a "
                               "day without school (optional); keep it secret"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "periods": {"type": "array", "maxItems": S.MAX_ROWS, "title": "Periods",
                        "description": "The rows of the day plans. They can also be pasted as CSV on the Boards page; "
                                       "a plan with pasted rows uses those",
                        "items": _row_schema(["start", "end", "label"], {
                            "plan": _text("Plan", S.MAX_LABEL, description="Id of the plan (empty: the first one)"),
                            "start": _text("Start", 5, description="Such as 08:40"),
                            "end": _text("End", 5),
                            "label": _text("Label", S.MAX_LABEL, description="Period 1, Break, Lunch"),
                            "kind": {"enum": list(S.KINDS), "title": "Kind", "default": "lesson"}}),
                        "x-ttywall": {"order": 1}},
            "plans": {"type": "array", "maxItems": S.MAX_PLANS, "title": "Day plans",
                      "description": "Names of the plans: a normal day, a short day, an exam day. Any of them can be "
                                     "chosen for today",
                      "items": _row_schema(["id"], {
                          "id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,30}$", "title": "Id"},
                          "label": _text("Label", S.MAX_LABEL, description="Such as normal day")}),
                      "x-ttywall": {"order": 2}},
            "weekdays": {"type": "array", "maxItems": 40, "title": "Which plan on which day",
                         "description": "Empty: Monday to Friday use the first plan. A day no row names has no school",
                         "items": _row_schema(["days"], {
                             "days": _text("Days", 40, description="Such as mon-fri, or mon,wed"),
                             "plan": _text("Plan", S.MAX_LABEL, description="Id of the plan (empty: the first one)"),
                             "week": _text("Week", 10, description="A or B; empty: every week")}),
                         "x-ttywall": {"order": 3}},
            "week_start": {"type": "string", "maxLength": 10, "title": "A date in a first week",
                           "description": "Such as 2027-01-11, for A and B weeks: weeks are counted from the week of "
                                          "this date (empty: no A and B weeks)", "x-ttywall": {"order": 4}},
            "week_names": {"type": "string", "maxLength": 40, "default": "A, B", "title": "Names of the weeks",
                           "x-ttywall": {"order": 5, "advanced": True}},
            "holidays": {"type": "array", "maxItems": S.MAX_HOLIDAYS, "title": "Holidays",
                         "items": _row_schema(["from"], {
                             "from": _text("First day", 10, description="Such as 2027-03-15"),
                             "to": _text("Last day", 10, description="Empty: one day"),
                             "name": _text("Name", 40, description="Such as Half term")}),
                         "x-ttywall": {"order": 6}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "description": "Where the school is", "x-ttywall": {"order": 7}},
            "bell": {"type": "boolean", "default": False, "title": "Bell",
                     "description": "Ring the display bell when a period starts or ends",
                     "x-ttywall": {"order": 8}},
            "time_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Time format",
                            "description": "inherit: 24 h in the text boxes; the page follows the server setting",
                            "x-ttywall": {"order": 9, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = _time.time) -> None:
        self._now = now

    @staticmethod
    def check_config(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        return S.check_options(options)

    async def _feed(self, ctx: Context, url: str, today: date, tz: Any) -> list[tuple[date, date, str]]:
        """The all-day events of the holiday calendar, from a month ago to ``S.SEARCH_DAYS`` ahead."""
        what = "the holiday calendar"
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
        start = datetime.combine(today - timedelta(days=31), datetime.min.time(), tzinfo=tz)
        end = start + timedelta(days=31 + S.SEARCH_DAYS)
        try:
            events, _skipped, _cut = await asyncio.get_running_loop().run_in_executor(None, parse, data, start, end, tz)
        except NotCalendar as e:
            raise ValueError(f"{what}: {e}") from None
        out = []
        for e in events:
            if not e.allday:
                continue
            first = datetime.fromtimestamp(e.start, tz).date()
            last = datetime.fromtimestamp(e.end - 1, tz).date()
            out.append((first, max(first, last), clean(e.title, 40) or "Holiday"))
        return sorted(out)

    def _define(self, ctx: Context, eng: B.BoardEngine, holidays: list) -> tuple[S.Timetable, B.BoardDef]:
        """The timetable with the pasted rows, and the board of today's override (defined again only when the plans
        that can be chosen have changed)."""
        tz = zone(str(ctx.config.get("timezone") or "UTC")).key
        have = next((d for d in eng.defs(ctx.id)), None)
        if have is None:
            have = S.board_def(ctx.id, S.build(ctx.config), tz)
            eng.configure(ctx.id, [have])
        pasted = eng.value(have, have.field_def("timetable"))
        tt = S.build(ctx.config, pasted, holidays)
        want = S.board_def(ctx.id, tt, tz)
        if want != have:
            eng.configure(ctx.id, [want])
        return tt, want

    def snapshot(self, eng: B.BoardEngine, d: B.BoardDef, tt: S.Timetable, now: float,
                 time_format: str = "inherit", holidays_failed: bool = False) -> Snapshot:
        tz = zone(d.tz)
        today = datetime.fromtimestamp(now, tz).date()
        values = eng.values(d)
        day = S.day(tt, today, tz, str(values.get("plan") or ""))
        facts: dict[str, Any] = {
            "tz": d.tz, "today": day, "next": S.next_day(tt, today, tz), "empty": not any(tt.plans.values()),
            "notice": values["notice"], "notice_period": values["notice_period"],
            "notice_detail": values["notice_detail"]}
        if time_format in ("24h", "12h"):
            facts["time_format"] = time_format
        if holidays_failed:
            facts["holidays_failed"] = True
        return Snapshot(items=(), facts=facts)

    async def run(self, ctx: Context) -> None:
        eng = B.engine()
        wake = asyncio.Event()
        holidays: list[tuple[date, date, str]] = []
        feed_due, feed_failed = 0.0, False
        checked = self._now()
        # its own definition only: whoever else configures the engine does not concern this loop
        eng.add_waker(wake.set)
        try:
            while True:
                now = self._now()
                tz = zone(str(ctx.config.get("timezone") or "UTC"))
                url = ctx.secret("holidays_url")
                if url and now >= feed_due:
                    try:
                        holidays = await self._feed(ctx, url, datetime.fromtimestamp(now, tz).date(), tz)
                        feed_due, feed_failed = now + FEED_EVERY, False
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001 the timetable goes on with the holidays it has
                        log.warning("%s: %s", ctx.id, e)
                        feed_due, feed_failed = now + FEED_RETRY, True
                    now = self._now()
                tt, d = self._define(ctx, eng, holidays)
                wake.clear()
                snap = self.snapshot(eng, d, tt, now, str(ctx.config.get("time_format") or "inherit"), feed_failed)
                bells = sorted({t for p in snap.facts["today"]["periods"] for t in p[:2]})
                if ctx.config.get("bell") and any(checked < t <= now and now - t <= BELL_LATE for t in bells):
                    eng.bell(d.key)
                checked = now
                ctx.publish(snap)
                midnight = datetime.combine(datetime.fromtimestamp(now, tz).date() + timedelta(days=1),
                                            datetime.min.time(), tzinfo=tz).timestamp()
                ahead = min([t for t in bells if t > now] + [midnight]) - now
                try:
                    await asyncio.wait_for(wake.wait(), max(0.05, min(ctx.interval, ahead + 0.01)))
                except asyncio.TimeoutError:
                    pass
        finally:
            eng.remove_waker(wake.set)
            eng.forget_source(ctx.id)

    async def test(self, ctx: Context) -> str:
        tt = S.build(ctx.config)
        tz = zone(str(ctx.config.get("timezone") or "UTC"))
        said = [f"{len(tt.names)} plan(s), {sum(map(len, tt.plans.values()))} periods in the source"]
        bare = [tt.names[p] for p in dict.fromkeys(r.plan for r in tt.rules) if not tt.plans.get(p)]
        if bare:
            said.append("no periods in the source for " + ", ".join(bare))
        url = ctx.secret("holidays_url")
        if url:
            found = await self._feed(ctx, url, datetime.fromtimestamp(self._now(), tz).date(), tz)
            said.append(f"{len(found)} holiday(s) in the calendar")
        return "; ".join(said)


# ---- widgets -------------------------------------------------------------------------------------------------------

class _Widget:
    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        day = M.day_of(view)
        if day is None:
            notice(canvas, view, M.problem(view) or "waiting for data")
            return
        self.draw(day, canvas, str(view.facts.get("time_format") or "24h"))

    def draw(self, day: M.Day, canvas: Canvas, hf: str) -> None:
        raise NotImplementedError


def _old(day: M.Day, canvas: Canvas) -> None:
    if day.state and canvas.h > 2:
        canvas.text_ellipsis(0, canvas.h - 1, f"~ {day.state}: old data", canvas.w, C_GREY)


class NowWidget(_Widget):
    """The period, the time left as a bar that empties towards the bell, and what comes next."""

    size_hints = SizeHints((40, 8), (80, 16), None, "both")

    def draw(self, day: M.Day, canvas: Canvas, hf: str) -> None:
        z, w = M.zone(day.tz), canvas.w
        if day.state and canvas.h > 2:      # the last line says that this is old
            canvas.text_ellipsis(0, canvas.h - 1, f"~ {day.state}: old data", w, C_GREY)
            canvas = canvas.sub(0, 0, w, canvas.h - 1)
        cur = day.row.now
        span = f"{M.clock(cur.start, z, hf)} – {M.clock(cur.end, z, hf)}" if cur else ""
        head = M.headline(day)
        week = f"{span}  Week {day.week}".strip() if day.week else span
        if len(head) + 1 + len(week) <= w:      # the period's name comes before the week
            span = week
        canvas.text_ellipsis(0, 0, head, max(0, w - len(span) - 1), C_WHITE, bold=True)
        canvas.text_ellipsis(max(0, w - len(span)), 0, span, len(span), C_GREY)
        y = 1
        number, unit = day.count_text
        if number:
            what = f"{unit} until the bell" if day.phase != M.BEFORE else f"{unit} until the first bell"
            big = draw_big(canvas, 0, 2, number, C_WHITE, w, min(8, canvas.h - 6)) if canvas.h >= 10 else None
            if big:
                bw, bh = big
                if w - bw - 2 >= len(what):
                    canvas.text(bw + 2, 2 + bh // 2, what, C_GREY)
                    y = 3 + bh
                else:
                    canvas.text_ellipsis(0, 2 + bh, what, w, C_GREY)
                    y = 4 + bh
            else:
                canvas.text_ellipsis(0, y, f"{number} {what}", w, C_NOW, bold=True)
                y += 1
        elif day.phase == M.CLOSED and day.holiday:
            canvas.text_ellipsis(0, y, M.holiday_line(day), w, C_GREY)
            y += 1
        if day.count_to is not None and y < canvas.h:
            start = cur.start if cur else None
            if start is None:
                start = max((s.end for s in day.slots if s.end <= day.now), default=day.count_to - M.BEFORE_COUNT_S)
            left = (day.count_to - day.now) / max(1.0, day.count_to - start)
            # the part left stands at the right end, which is the bell
            fill = max(1, round(w * min(1.0, left)))
            bar(canvas, 0, y, w - fill, 0.0, C_NOW)
            bar(canvas, w - fill, y, fill, 1.0, C_NOW)
            y += 1
        line = M.then_line(day, hf)
        if line and y < canvas.h:
            canvas.text_ellipsis(0, y, line, w, C_WHITE)
            y += 1
        if day.notice and y < canvas.h:
            note = "  ·  ".join(t for t in (day.notice, day.notice_period, day.notice_detail) if t)
            canvas.text_ellipsis(0, y, note, w, C_BREAK)
            y += 1


class DayWidget(_Widget):
    """Today's plan with the current row marked; outside school days the next day's plan."""

    size_hints = SizeHints((40, 8), (48, 14), None, "both")

    def draw(self, day: M.Day, canvas: Canvas, hf: str) -> None:
        z, w = M.zone(day.tz), canvas.w
        slots, live, head = day.slots, True, day.plan or "Today"
        if day.phase in (M.CLOSED, M.AFTER) and day.next_day:
            slots, live = day.next_day.slots, False
            head = f"{M.closed_word(day) if day.phase == M.CLOSED else 'Done for today'} · "\
                   f"{M.when(day.next_day.date, day.date)}:"
        elif day.week:
            head = f"Week {day.week} · {head}"
        canvas.text_ellipsis(0, 0, head, w, C_GREY, bold=True)
        if not slots:
            canvas.text_ellipsis(0, 1, M.headline(day), w, C_WHITE)
            _old(day, canvas)
            return
        room = canvas.h - 1 - (1 if day.state else 0)
        first = 0
        if len(slots) > room:       # keep what is on, with one row before it
            current = next((i for i, s in enumerate(slots) if s.end > day.now), len(slots) - 1) if live else 0
            first = max(0, min(current - 1, len(slots) - room))
        width = 8 if hf == "12h" else 5
        for y, s in enumerate(slots[first:first + room], 1):
            on = live and s == day.row.now
            done = live and s.end <= day.now
            colour = C_DIM if done else C_BREAK if s.detail == "break" else C_WHITE
            mark = ""
            if on:
                mark = day.count_short
            elif live and M.marked(day, s):
                mark = M.tag(day)
            canvas.text(0, y, ">" if on else " ", C_NOW, bold=True)
            canvas.text(2, y, M.clock(s.start, z, hf).rjust(width), C_NOW if on else colour, bold=on)
            room_mark = min(len(mark), max(0, w - width - 12))
            canvas.text_ellipsis(width + 4, y, s.title, w - width - 4 - (room_mark + 1 if room_mark else 0), colour,
                                 bold=on)
            if room_mark:
                canvas.text_ellipsis(w - room_mark, y, mark, room_mark, C_NOW if on else C_BREAK, bold=on)
        _old(day, canvas)


SchoolDayPlugin.widgets = {"now": NowWidget, "day": DayWidget}
