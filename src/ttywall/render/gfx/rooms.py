"""The rooms page (#811): ``graphics: {scene: rooms, source}``. One row per room with what is on now and a time bar
of the next hours, a "now" line through all rows. More than eight rooms turn in pages. Pillow only, no I/O."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Hashable

from ttywall.render import roomsmodel as M
from ttywall.render import resourcemodel as R
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import resourcerows as RR
from ttywall.render.gfx import wxcanvas as wx

PER_PAGE = 8


class RoomsScene(P.PageScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "", hour_format: str = "24h",
                 turn: int = 10, **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title)       # empty: "Rooms" or "Instruments", as the source says
        self.tz, self.hour_format, self.turn = str(tz), hour_format, max(5, int(turn))

    def model(self, view: Any, t: float) -> Hashable:
        minute = int(t // 60) * 60
        board = M.board(view, tz=self.tz, now=float(minute))
        missing = "source not found" if view is None else "waiting for data"
        if board is None:
            if view is not None and view.status.state.value != "starting":
                missing = M.STATES.get(view.status.state.value, "not a rooms source")
            return missing, None, 0, 0, minute
        n = len(board.rows)
        pages = max(1, math.ceil(n / PER_PAGE))
        return "", board, int(t // self.turn) % pages, pages, minute

    def draw(self, c: wx.C, model: Any) -> None:
        missing, board, page, pages, minute = model
        tz = M.zone(board.tz if board else self.tz)
        now = datetime.fromtimestamp(minute, tz)
        clock, weekday, date = P.clock_label(now, self.hour_format), f"{now:%A}", f"{now.day} {now:%B %Y}"
        noun, heading = (board.noun, board.heading) if board else ("room", "Rooms")
        title = self.title or heading
        if board is None:
            P.header(c, title, clock, weekday, date, live=False, live_word=missing,
                     alarms=[("unknown", missing)], quiet="")
            P.card(c, 32, 124, 1856, 916, "Rooms", level="unknown")
            P.sev_glyph(c, 960, 520, 60, "unknown")
            c.text(960, 620, missing.capitalize(), 40, wx.TXT, anchor="ms", bold=True)
            P.footer(c, f"{heading}: now and next")
            return
        per = math.ceil(len(board.rows) / pages) if board.rows else 0
        rows = board.rows[page * per:(page + 1) * per]
        total = len(board.rows)
        info = [f"{total} {noun if total == 1 else noun + 's'}"]
        if board.age is not None:
            info.append(f"calendars read {RR._age(board.age)} ago")
        if pages > 1:
            info.append(f"page {page + 1} of {pages}")
        alarms = []
        if board.state:
            alarms.append(("unknown", board.state))
        elif board.failing:
            alarms.append(("unknown", f"{board.failing} {noun if board.failing == 1 else noun + 's'} not current"))
        P.header(c, title, clock, weekday, date, live=not board.state, live_word=board.state.capitalize(),
                 info="  ·  ".join(info), alarms=alarms, quiet="")
        self._strip(c, board, alarms)
        ax = RR.axis(board.now, tz)
        RR.hour_scale(c, ax, tz, self.hour_format)
        c.caps(RR.NAME_X, 180, noun.capitalize(), 15)
        c.caps(RR.NOW_X, 180, "On now", 15)
        h, gap = RR.heights(len(rows))
        for i, r in enumerate(rows):
            RR.row(c, RR.TOP + i * (h + gap), h, r, board, ax, self.hour_format)
        if rows:
            RR.now_line(c, ax, RR.TOP + len(rows) * (h + gap) - gap)
        else:
            P.sev_glyph(c, 960, 520, 50, "info")
            c.text(960, 610, f"No {noun} has events today", 32, wx.SOFT, anchor="ms")
        note = "titles are not shown" if board.busy_only else "titles as published in the calendars"
        P.footer(c, f"{heading} from calendar feeds and schedules  ·  {note}")

    def _strip(self, c: wx.C, board: M.Board, alarms: list) -> None:
        """A sentence in the proportional font, today's all-day notices at its right."""
        rows = board.rows
        busy = sum(1 for r in rows if r.state == R.BUSY)
        free = sum(1 for r in rows if r.state in (R.FREE, R.SOON))
        if board.state:
            text = f"Old data ({board.state}): what is on may have changed"
        else:
            noun = board.noun if busy == 1 else board.noun + "s"
            text = f"{busy} {noun} in use  ·  {free} {board.free_text.lower()}"
            broken = sum(1 for r in rows if r.state == R.OUT)
            if broken:
                text += f"  ·  {broken} out of order"
            coming = min(((r.next.start, r.name, r.next.title) for r in rows
                          if r.next and not r.next.out and r.state != R.OUT and r.next.start < board.day_end),
                         default=None)
            if coming:
                at = M.clock(coming[0], M.zone(board.tz), self.hour_format)
                what = "" if board.busy_only and board.kind == "instruments" else f"{coming[2]}, "     # "Busy" says nothing
                text += f"  ·  next to start: {what}{coming[1]}, {at}"
        end = 1874 - sum(P.badge_width(c, t, 14) + 10 for _, t in alarms)
        notes = "All day: " + "  ·  ".join(f"{t} ({r})" for r, t in board.notices) if board.notices else ""
        text = P.fit(c, text, 18, (end - 70) * (0.55 if notes else 1.0))
        used = c.text(46, 96, text, 18, wx.SOFT)
        if notes:
            room = end - 14 - (46 + used + 48)
            if room > 120:
                c.text(end - 14, 96, P.fit(c, notes, 18, room), 18, P.CYAN, anchor="rs")
