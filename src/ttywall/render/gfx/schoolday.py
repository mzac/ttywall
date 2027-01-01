"""The school day page (#822): ``graphics: {scene: schoolday, source}``. Left the period now with the minutes until the
bell and a bar that empties towards it, below it what comes next and what is special today, right today's bells. Labels
only, never names. It reads ``render/schooldaymodel.py`` only. Pillow only, no I/O."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Hashable

from ttywall.render import schooldaymodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

BAR = wx.COLD                       # the time left (identity blue, not a state)
BAR_DONE = wx.mix(wx.COLD, wx.BG, 0.88)
ROW_NOW = wx.mix(wx.COLD, wx.CARD, 0.84)
MARK_ON, MARK_OFF = wx.mix(wx.COLD, wx.BG, 0.66), wx.mix(wx.LABEL, wx.BG, 0.62)
BREAK = wx.HUMID
BELLS_X, BELLS_W = 1288, 600
ROW_MIN = 54                        # below this the list shows the rows round the current one


def _size(c: wx.C, s: str, size: float, least: float, room: float, bold: bool = False) -> float:
    """The size at which ``s`` fits, never below ``least``. A little under the computed one: letters have whole
    pixels, and a text that is a pixel too wide would be cut."""
    got = c.fit(s, size, room, bold)
    return size if got >= size else max(least, got * 0.97)


class SchoolDayScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", hour_format: str = "24h",
                 **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "School day"
        self.hour_format = hour_format

    def model(self, view: Any, t: float) -> Hashable:
        minute = float(int(t // 60) * 60)
        day = M.day_of(view, minute)                # every bell is on a whole minute
        if day is not None and day.count_to is not None and day.count_to - t < M.SECONDS_BELOW:
            day = M.day_of(view, float(int(t)))     # the last five minutes tick
        reason = "" if day is not None else M.problem(view) or "waiting for data"
        return day, reason, int(minute), self.alert

    # ---- parts
    def parts(self, model: Any) -> list:
        day, reason, minute, alert = model
        head = (None if day is None else (day.state, day.phase, day.date, day.week, day.plan, day.row.now,
                                          day.row.next, day.notice, day.notice_period), reason, minute, alert)
        out = [("head", (0, 0, 1920, 116), head, lambda c: self._head(c, day, reason, float(minute))),
               ("foot", (0, 1048, 1920, 32), 0, self._foot)]
        if day is None:
            out.append(("empty", (32, 124, 1856, 916), reason, lambda c: self._empty(c, reason)))
            return out
        out.append(("hero", (32, 124, 1240, 600), day, lambda c: self._hero(c, day)))
        out.append(("next", (32, 740, 612, 300), (day.state, day.row.next, day.then, day.next_day, day.date),
                    lambda c: self._next(c, day)))
        out.append(("today", (660, 740, 612, 300), (day.state, day.week, day.plan, day.override, day.holiday,
                                                    day.phase, day.notice, day.notice_period, day.notice_detail),
                    lambda c: self._today(c, day)))
        out.append(("bells", (BELLS_X, 124, BELLS_W, 916), day, lambda c: self._bells(c, day)))
        return out

    def _t(self, t: float, day: M.Day) -> str:
        return M.clock(t, M.zone(day.tz), self.hour_format)

    def _head(self, c: wx.C, day: M.Day | None, reason: str, now: float) -> None:
        when = datetime.fromtimestamp(now, M.zone(day.tz if day else "UTC"))
        word, live, info, strip = reason, False, "", ""
        if day is not None:
            live = not day.state
            word = day.state.capitalize() if day.state else f"Week {day.week}" if day.week else "Live"
            info = [day.plan] if day.plan else []
            if day.slots:
                info.append(f"last bell {self._t(day.slots[-1].end, day)}")
            info = "  ·  ".join(info)
            strip = self._strip(day)
        crit = self.alert[0] if self.alerts else 0
        alarms = [("crit", f"{crit} critical alert{'s' if crit != 1 else ''}")] if crit else []
        if reason or (day is not None and day.state):
            alarms.append(("unknown", reason or day.state))
        P.header(c, self.title, P.clock_label(when, self.hour_format), f"{when:%A}",
                 f"{when.day} {when:%B} {when.year}", live=live, live_word=word, info=info, strip=strip,
                 alarms=alarms, quiet="", strip_mono=False)

    def _strip(self, day: M.Day) -> str:
        parts = []
        cur, nxt = day.row.now, day.row.next
        if cur:
            parts.append(f"{cur.title} until {self._t(cur.end, day)}")
            if nxt:
                parts.append(f"then {nxt.title}")
        else:
            parts.append(M.headline(day))
            if nxt:
                parts.append(f"{nxt.title} {self._t(nxt.start, day)}")
        pause = next((s for s in day.slots if s.detail == "break" and nxt and s.start > nxt.start - 1
                      and s != nxt), None)
        if pause:
            parts.append(f"{pause.title} {self._t(pause.start, day)}")
        if not nxt and not cur and day.next_day and day.next_day.slots:
            parts.append(M.then_line(day, self.hour_format))
        if day.notice:
            parts.append(", ".join(t for t in (day.notice, day.notice_period) if t))
        return "  ·  ".join(parts)

    def _foot(self, c: wx.C) -> None:
        P.footer(c, "Timetable typed in by the school  ·  changes for today are made at the keyboard, in the web "
                    "interface or by the office's own systems  ·  no pupil or teacher names")

    def _empty(self, c: wx.C, reason: str) -> None:
        P.card(c, 32, 124, 1856, 916, "School day", level="unknown")
        P.sev_glyph(c, 960, 520, 60, "unknown")
        c.text(960, 620, P.fit(c, reason.capitalize(), 40, 1600, True), 40, wx.TXT, anchor="ms", bold=True)

    # ---- the period now
    def _hero(self, c: wx.C, day: M.Day) -> None:
        x, y, w, h = 32, 124, 1240, 600
        P.card(c, x, y, w, h, level="unknown" if day.state else "ok")
        c.caps(x + 40, y + 52, "Now", 20)
        cur, nxt = day.row.now, day.row.next
        span = ""
        if cur:
            span = f"{self._t(cur.start, day)} – {self._t(cur.end, day)}"
        elif day.phase == M.GAP and nxt:
            span = f"next bell {self._t(nxt.start, day)}"
        used = c.tw(span, 36) + 40 if span else 0
        name = M.headline(day)
        size = _size(c, name, 92, 64, w - 80 - used, True)
        c.text(x + 40, y + 150, P.fit(c, name, size, w - 80 - used, True), size, wx.TXT, bold=True)
        if span:
            c.text(x + w - 40, y + 86, span, 36, wx.LABEL, anchor="rs")
        ink, soft = (wx.SOFT, wx.LABEL) if day.state else (wx.TXT, wx.SOFT)
        number, unit = day.count_text
        if number:
            used = c.text(x + 40, y + 400, number, 250, ink, bold=True)
            c.text(x + 70 + used, y + 318, unit, 76, ink)
            c.text(x + 70 + used, y + 394, "until the first bell" if day.phase == M.BEFORE else "until the bell", 56,
                   soft)
            self._bar(c, day, x + 40, y + 440, w - 80, 96)
        elif day.phase == M.EMPTY:
            c.text(x + 40, y + 300, "Add the periods in the source,", 44, soft)
            c.text(x + 40, y + 360, "or paste them on the Boards page.", 44, soft)
        else:
            self._away(c, day, x, y, w, ink, soft)

    def _away(self, c: wx.C, day: M.Day, x: int, y: int, w: int, ink: tuple, soft: tuple) -> None:
        """Outside school hours: when the next bell is."""
        first, words, short = None, "", ""
        if day.phase == M.BEFORE and day.row.next:
            first, words = day.row.next.start, "today"
        elif day.next_day and day.next_day.slots:
            first, words = day.next_day.slots[0].start, M.when(day.next_day.date, day.date, long=True)
            short = M.when(day.next_day.date, day.date)
        if first is None:
            c.text(x + 40, y + 360, "No further school day is in the timetable", 44, soft)
            return
        number = self._t(first, day)
        size = c.fit(number, 250, 760, True)
        used = c.text(x + 40, y + 400, number, size, ink, bold=True)
        room = w - 110 - used
        c.text(x + 70 + used, y + 318, "first bell", c.fit("first bell", 76, room), ink)
        if short and c.fit(words, 56, room) < 44:       # "Mon 4 Jan" before a date that is cut
            words = short
        size = _size(c, words, 56, 36, room)
        c.text(x + 70 + used, y + 394, P.fit(c, words, size, room), size, soft)
        if day.holiday:
            c.text(x + 40, y + 500, P.fit(c, M.holiday_line(day), 44, w - 80), 44, wx.LABEL)

    def _bar(self, c: wx.C, day: M.Day, x: float, y: float, w: float, h: float) -> None:
        """What is left is bright and shrinks towards the right end, which is the bell."""
        end = day.count_to
        assert end is not None
        if day.row.now:
            start = day.row.now.start
        else:
            start = max((s.end for s in day.slots if s.end <= day.now), default=end - M.BEFORE_COUNT_S)
        length = max(1.0, end - start)
        c.rect(x, y, w, h, BAR_DONE, r=20)
        left = w * min(1.0, max(0.0, (end - day.now) / length))
        if left >= 1:
            c.rect(x + w - left, y, left, h, wx.UNKNOWN if day.state else BAR, r=min(20, left / 2))
        step = 300
        while length / step > 24:
            step *= 2
        t = start + step
        while t < end - 1:
            mx = x + (t - start) / length * w
            c.line([(mx, y + h - 26), (mx, y + h - 8)], MARK_ON if t > day.now else MARK_OFF, width=3,
                   round_cap=False)
            t += step
        c.text(x, y + h + 36, self._t(start, day), 26, wx.LABEL)
        c.text(x + w, y + h + 36, f"bell {self._t(end, day)}", 26, wx.TXT, anchor="rs", bold=True)

    # ---- next and today
    def _next(self, c: wx.C, day: M.Day) -> None:
        x, y, w = 32, 740, 612
        P.card(c, x, y, w, 300)
        nxt = day.row.next
        if nxt:
            label, big = "Next", nxt.title
            middle = f"{self._t(nxt.start, day)} – {self._t(nxt.end, day)}"
            last = f"then {day.then.title} at {self._t(day.then.start, day)}" if day.then else "the last of the day"
        elif day.next_day and day.next_day.slots:
            n = day.next_day
            label, big = "Next school day", M.when(n.date, day.date)
            big = big[:1].upper() + big[1:]
            middle = f"first bell {self._t(n.slots[0].start, day)}"
            last = n.plan
        else:
            label, big, middle, last = "Next", "–", "", ""
        c.caps(x + 40, y + 52, label, 20)
        size = _size(c, big, 76, 48, w - 80, True)
        c.text(x + 40, y + 140, P.fit(c, big, size, w - 80, True), size, wx.TXT, bold=True)
        c.text(x + 40, y + 200, P.fit(c, middle, 44, w - 80), 44, wx.SOFT)
        c.text(x + 40, y + 256, P.fit(c, last, 30, w - 80), 30, wx.LABEL)

    def _today(self, c: wx.C, day: M.Day) -> None:
        x, y, w = 660, 740, 612
        P.card(c, x, y, w, 300)
        c.caps(x + 40, y + 52, "Today", 20)
        if day.override:
            big = day.plan or "No school"
        elif day.week and day.slots:
            big = f"Week {day.week}"
        else:
            big = day.plan if day.slots else "–" if day.phase == M.EMPTY else day.holiday or "No school"
        size = _size(c, big, 76, 48, w - 80, True)
        c.text(x + 40, y + 140, P.fit(c, big, size, w - 80, True), size, BAR, bold=True)
        if day.notice:
            line = day.notice
            more = "  ·  ".join(t for t in (day.notice_period, day.notice_detail) if t)
        elif day.override:
            line, more = "Changed for today", "back to normal tomorrow"
        elif day.holiday_until and not day.slots:
            line, more = M.holiday_line(day), ""
        else:
            line, more = (day.plan if day.week and day.slots else ""), ""
        size = _size(c, line, 40, 30, w - 80)
        c.text(x + 40, y + 200, P.fit(c, line, size, w - 80), size, wx.TXT)
        c.text(x + 40, y + 252, P.fit(c, more, 30, w - 80), 30, wx.SOFT)

    # ---- the day
    def _bells(self, c: wx.C, day: M.Day) -> None:
        x, y, w = BELLS_X, 124, BELLS_W
        slots, live, head = day.slots, True, "Today's bells"
        if day.phase in (M.CLOSED, M.AFTER) and day.next_day:
            n = day.next_day
            slots, live = n.slots, False
            word = M.when(n.date, day.date)
            head = f"{word[:1].upper()}{word[1:]}'s bells" if (n.date - day.date).days < 7 else f"Bells {word}"
        P.card(c, x, y, w, 916, level="unknown" if day.state else "ok")
        c.caps(x + 34, y + 52, head, 20)
        if not slots:
            c.text(x + 34, y + 150, "Nothing to ring", 38, wx.LABEL)
            return
        space = 916 - 104
        fits = space // ROW_MIN
        first, shown = 0, list(slots)
        if len(shown) > fits:               # keep what is on, with two rows before it
            cur = next((i for i, s in enumerate(slots) if s.end > day.now), len(slots) - 1) if live else 0
            first = max(0, min(cur - 2, len(slots) - fits + 1))
            shown = list(slots[first:first + fits - 1])
        rows = len(shown) + (1 if len(shown) < len(slots) else 0)
        rh = min(92.0, space / rows)
        k = min(1.0, rh / 90)
        tsize, nsize = max(24.0, 36 * k), max(24.0, 38 * k)
        tw = max(c.tw(self._t(s.start, day), tsize, True) for s in shown)
        if tw > 130:                        # 12 h times: smaller, so that the names keep their room
            tsize, tw = tsize * 0.84, tw * 0.84
        tx = x + 34 + tw                    # the times end here
        for i, s in enumerate(shown):
            ry = y + 84 + i * rh
            done, on = live and s.end <= day.now, live and s == day.row.now
            if on:
                c.rect(x + 16, ry + 4, w - 32, rh - 8, ROW_NOW, r=14, outline=wx.mix(BAR, wx.CARD, 0.4), width=2)
                c.rect(x + 16, ry + 16, 6, rh - 32, BAR, r=3)
            cy = ry + rh / 2
            c.text(tx, cy, self._t(s.start, day), tsize, wx.DIM if done else wx.TXT if on else wx.SOFT, anchor="rm",
                   bold=on)
            right, colour, bold = "", wx.SOFT, False
            if on:
                right, colour, bold = day.count_short, BAR, True
            elif live and not done and M.marked(day, s):
                right, colour = P.fit(c, M.tag(day), 28 * max(0.8, k), 150), BAR
            rsize = (34 if on else 28) * max(0.8, k)
            taken = c.tw(right, rsize, bold) + 24 if right else 60 if done else 0
            ink = wx.DIM if done else BREAK if s.detail == "break" else wx.TXT
            room = x + w - 40 - (tx + 28) - taken
            c.text(tx + 28, cy, P.fit(c, s.title, nsize, room, on), nsize, ink, anchor="lm", bold=on)
            if done:
                _tick(c, x + w - 60, cy, 24, wx.DIM)
            elif right:
                c.text(x + w - 40, cy, right, rsize, colour, anchor="rm", bold=bold)
        if len(shown) < len(slots):
            before, after = first, len(slots) - first - len(shown)
            text = "  ·  ".join(t for t in (f"{before} earlier" if before else "", f"{after} more" if after else "")
                                if t)
            c.text(tx + 28, y + 84 + len(shown) * rh + rh / 2, text, 24, wx.LABEL, anchor="lm")


def _tick(c: wx.C, cx: float, cy: float, s: float, col: tuple) -> None:
    r = s / 2
    c.line([(cx - r * 0.9, cy), (cx - r * 0.25, cy + r * 0.65), (cx + r * 0.95, cy - r * 0.65)], col, width=4)
