"""due_dates plugin (#993): a list of dates that turns amber and red as they come near (docs/plugins/due_dates.md).

Nothing is fetched: the rows are the ``items`` option and a list on the Boards page (pasted CSV), and "done" is a mark in
the board's runtime state (``core/boards.py``, ``core/duedates.py``). Nothing is written anywhere else. A lost mark
shows the row on its original date again. It is a reminder, not a record."""
from __future__ import annotations

import asyncio
import time as _time
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping

import ttywall.core.boards as B
import ttywall.core.duedates as D
from ttywall.plugin_api import (Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView,
                                TermProfile)
from ttywall.plugins._common import C_DIM, C_GREY, C_RED, C_WHITE, C_YELLOW, draw_big, notice, zone
from ttywall.plugins._due_box import DuePicture
from ttywall.render import duemodel as M
from ttywall.render.widgets import Cell, table

_COLOUR = {"crit": C_RED, "warn": C_YELLOW, "ok": C_WHITE}
_LEVEL_TEXT = {"type": "string", "maxLength": 4, "pattern": "^(|off|[0-9]{1,4})$"}


def board_def(source: str, options: Mapping[str, Any]) -> B.BoardDef:
    """The board of a ``due_dates`` source: its "done" marks and the list that is pasted as CSV."""
    items = B.FieldDef("items", "Dates", "list", columns=D.COLUMNS, due=True)
    try:
        tz = zone(str(options.get("timezone") or "UTC")).key
    except Exception:  # noqa: BLE001  options of a bootstrap file: the source then says so
        tz = "UTC"
    title = D.text(options.get("title")) or "Due dates"
    return B.BoardDef(source, D.BOARD_ID, title, D.KIND, (items,), tz=tz, due=D.Due(dict(options)))


def build_snapshot(eng: B.BoardEngine, d: B.BoardDef) -> Snapshot:
    rows = eng.due_rows(d)
    items = []
    for r in rows:
        if r["done"]:
            continue
        # the date is part of the key: the next date of a repeating row is a new problem, its ack is not carried over
        items.append(Item(f"due/{r['id']}@{r['due']}", r["name"], Severity.parse(r["level"]),
                          f"{M.days_text(r['days'])} ({r['due']})", labels={"kind": "due"}))
    open_ = [r for r in rows if not r["done"]]
    nxt = open_[0] if open_ else None
    facts = {"title": d.label, "tz": d.tz, "rows": rows, "total": len(open_),
             "overdue": sum(1 for r in open_ if r["days"] < 0),
             "critical": sum(1 for r in open_ if r["level"] == "crit"),
             "warning": sum(1 for r in open_ if r["level"] == "warn"),
             "next_name": nxt["name"] if nxt else "", "next_date": nxt["due"] if nxt else "",
             "next_days": nxt["days"] if nxt else None}
    return Snapshot(items=tuple(items), facts=facts)


def _row_schema() -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["name", "date"], "properties": {
        "name": {"type": "string", "maxLength": D.MAX_NAME, "title": "Name", "description": "Such as Balance 3 calibration"},
        "date": {"type": "string", "maxLength": 10, "title": "Date", "description": "Such as 2027-03-15"},
        "repeat": {"type": "string", "maxLength": 10, "title": "Repeat",
                   "description": "Empty (once), weekly, monthly, quarterly, yearly, or 6m, 2w, 90d, 2y"},
        "warn": {**_LEVEL_TEXT, "title": "Amber (days before)", "description": "Empty: the source's; off"},
        "crit": {**_LEVEL_TEXT, "title": "Red (days before)", "description": "Empty: the source's; off"}}}


class DueDatesPlugin(Plugin):
    api = 1
    name = "due_dates"
    title = "Due dates (calibration, service, documents)"
    category = "time"
    summary = "A list of dates that turns amber and red as they come near, with \"done\" for the ones that repeat."
    keywords = ("due", "reminder", "calibration", "service", "maintenance", "expiry", "renewal", "inspection", "filter",
                "laboratory", "deadline")
    default_interval = 60.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string", "maxLength": D.MAX_NAME, "title": "Name of the list",
                      "description": "Such as Lab checks", "x-ttywall": {"order": 0}},
            "items": {"type": "array", "maxItems": D.MAX_TYPED, "title": "Dates", "items": _row_schema(),
                      "description": "More can be pasted as CSV on the Boards page", "x-ttywall": {"order": 1}},
            "warn_days": {"type": "integer", "minimum": 0, "maximum": D.MAX_DAYS, "default": D.WARN_DAYS,
                          "title": "Amber within (days)", "x-ttywall": {"order": 2}},
            "crit_days": {"type": "integer", "minimum": 0, "maximum": D.MAX_DAYS, "default": D.CRIT_DAYS,
                          "title": "Red within (days)", "description": "An overdue row is always red",
                          "x-ttywall": {"order": 3}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "description": "Whose midnight starts a new day", "x-ttywall": {"order": 4}},
        },
    }

    def __init__(self, now: Callable[[], float] = _time.time) -> None:
        self._now = now

    @staticmethod
    def check_config(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        return D.check_options(options)

    async def run(self, ctx: Context) -> None:
        eng = B.engine()
        wake = asyncio.Event()
        d = board_def(ctx.id, ctx.config)
        eng.configure(ctx.id, [d])
        eng.add_waker(wake.set)
        try:
            while True:
                wake.clear()
                ctx.publish(build_snapshot(eng, d))
                now = self._now()
                tz = zone(d.tz)
                local = datetime.fromtimestamp(now, tz)
                midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=tz).timestamp()
                try:
                    await asyncio.wait_for(wake.wait(), max(0.05, min(ctx.interval, midnight - now + 0.01)))
                except asyncio.TimeoutError:
                    pass
        finally:
            eng.remove_waker(wake.set)
            eng.forget_source(ctx.id)

    async def test(self, ctx: Context) -> str:
        n = len(D.rows_of(ctx.config))
        return f"{n} date{'s' if n != 1 else ''} in the source (more can be pasted on the Boards page)"


# ---- widgets ------------------------------------------------------------------------------------------------------


def _old(canvas: Canvas, state: str) -> Canvas:
    """The last line says that this is old; what is left for the widget."""
    if not state or canvas.h <= 2:
        return canvas
    canvas.text_ellipsis(0, canvas.h - 1, f"~ {state}: old data", canvas.w, C_GREY)
    return canvas.sub(0, 0, canvas.w, canvas.h - 1)


def _left(days: int, narrow: bool) -> str:
    if narrow and (days > 1 or days < 0):
        return f"in {days}d" if days > 0 else f"{-days}d late"
    return M.days_text(days)


class ListWidget(DuePicture):
    """Every date, the nearest first. Keyboard: open the box, Up/Down pick a row, d = done."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Picture on graphics displays"}}}
    size_hints = SizeHints((40, 8), (60, 14), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.init_pixels(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view, view.now)
        if m.reason:
            notice(canvas, view, m.reason)
            return
        canvas = _old(canvas, m.state)
        narrow = canvas.w < 56
        rows = []
        for r in m.rows:
            colour = C_DIM if r.done else _COLOUR[r.level]
            word = "done" if r.done else M.WORD.get(r.level, "")
            rows.append([Cell(word, colour, True), Cell(r.name, colour), Cell(M.date_text(r.due, m.today), C_GREY),
                         Cell("" if r.done else _left(r.days, narrow), colour, r.level != "ok")])
        table(canvas, [Column("", 4, 8), Column("name", 10, 10), Column("date", 6, 5, "r"), Column("left", 7, 9, "r")],
              rows, header=False, keys=[r.id for r in m.rows])


class NextWidget:
    """The date that is due first, large."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (48, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view, view.now)
        if m.reason:
            notice(canvas, view, m.reason)
            return
        canvas = _old(canvas, m.state)
        if not m.open:
            canvas.text_ellipsis(0, 0, "Nothing is due: every date is done", canvas.w, C_GREY)
            return
        r = m.open[0]
        colour = _COLOUR[r.level]
        word = M.WORD.get(r.level, "")
        canvas.text_ellipsis(0, 0, f"{word}  {r.name}" if word else r.name, canvas.w, colour, bold=True)
        number = str(abs(r.days))
        unit = "days overdue" if r.days < 0 else "days left"
        if abs(r.days) == 1:
            unit = unit.replace("days", "day")
        big = None
        if r.days and canvas.h >= 7:    # "today" is a word, not a number
            big = draw_big(canvas, 0, 2, number, colour, canvas.w, min(10, canvas.h - 4))
        y = 2 + big[1] if big else 1
        words = "due today" if r.days == 0 else unit if big else M.days_text(r.days)
        canvas.text_ellipsis(0, y, words, canvas.w, colour, bold=not big)
        canvas.text_ellipsis(0, y + 1, M.date_text(r.due, m.today) + (f", repeats {r.repeat}" if r.repeat else ""),
                             canvas.w, C_GREY)


DueDatesPlugin.widgets = {"list": ListWidget, "next": NextWidget}
