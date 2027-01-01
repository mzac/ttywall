"""The text widgets of the ``prayer`` source (#814): ``today`` and ``next``. They read the same model as the
full-screen page (``render/prayermodel.py``)."""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREY, C_WHITE, C_YELLOW, draw_big, notice
from ttywall.render import prayermodel as M


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (80, 20), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view, view.now)
        if not m.rows:
            notice(canvas, view, m.reason)
            return
        self.draw(m, view.now, canvas)

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        raise NotImplementedError


class TodayWidget(_Widget):
    """The day's times, one row each; the next one is highlighted with its countdown."""

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        tz = M.zone(m.tz)
        word = m.old or ("timetable" if m.source != "calculated" else "calculated")
        title = f"Prayer times  {m.day.day} {m.day:%b}"
        canvas.text_ellipsis(0, 0, title, max(0, canvas.w - len(word) - 1), C_WHITE, bold=True)
        canvas.text_ellipsis(max(0, canvas.w - len(word)), 0, word, canvas.w, C_YELLOW if m.old else C_DIM)
        meet = any(r.meet is not None for r in m.rows)
        wide = 8 if m.hour_format == "12h" else 5
        x_at = 10                           # "> Maghrib" and a space
        x_meet = x_at + wide + 2
        x_left = x_meet + (wide + 2 if meet else 0)
        y = 1
        room = canvas.h - 1
        rows = [r for r in m.rows if room >= len(m.rows) or r.key != "sunrise"]
        spare = room - len(rows)
        if spare >= 3 and meet:
            canvas.text(x_at, y, "begins", C_DIM)
            canvas.text_ellipsis(x_meet, y, "cong.", canvas.w - x_meet, C_DIM)
            y += 1
        for r in rows:
            if y >= canvas.h:
                break
            col = C_CYAN if r.next else C_DIM if r.past else C_GREY if r.key == "sunrise" else C_WHITE
            canvas.text_ellipsis(0, y, ("> " if r.next else "  ") + r.name, x_at - 1, col, bold=r.next)
            canvas.text(x_at, y, M.clock(r.at, tz, m.hour_format).rjust(wide), col, bold=r.next)
            if r.meet is not None:
                canvas.text(x_meet, y, M.clock(r.meet, tz, m.hour_format).rjust(wide), col)
            if r.next and r.at is not None and not m.old and canvas.w - x_left >= 6:
                left = M.countdown_text(r.at, now)
                text = f"tomorrow, in {left}" if r.tomorrow else f"in {left}"
                if len(text) > canvas.w - x_left:
                    text = left
                canvas.text_ellipsis(x_left, y, text, canvas.w - x_left, col, bold=True)
            y += 1
        for line in (m.hijri, M.method_text(m)):
            if y + 1 < canvas.h:
                y += 1
                canvas.text_ellipsis(0, y, line, canvas.w, C_DIM)


class NextWidget(_Widget):
    """The next prayer: its name and how long until it begins, large."""

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        tz = M.zone(m.tz)
        r = m.next
        if r is None or r.at is None:
            canvas.text_ellipsis(0, 0, "no next prayer time", canvas.w, C_GREY)
            return
        head = f"{r.name}{' tomorrow' if r.tomorrow else ''} in"
        canvas.text_ellipsis(0, 0, head, canvas.w, C_CYAN, bold=True)
        at = f"at {M.clock(r.at, tz, m.hour_format)}"
        if r.meet is not None:
            at += f"  ·  congregation {M.clock(r.meet, tz, m.hour_format)}"
        if m.old:
            canvas.text_ellipsis(0, 1, m.old, canvas.w, C_YELLOW)
            canvas.text_ellipsis(0, 2, at, canvas.w, C_WHITE)
            return
        h, minutes = M.countdown(r.at, now)
        room = canvas.h - 3
        drawn = draw_big(canvas, 0, 1, f"{h}:{minutes:02d}", C_WHITE, canvas.w, room) if room >= 3 else None
        y = 1 + drawn[1] if drawn else 1
        if not drawn:
            canvas.text_ellipsis(0, y, M.countdown_text(r.at, now), canvas.w, C_WHITE, bold=True)
            y += 1
        elif canvas.w >= drawn[0] + 8:
            canvas.text(drawn[0] + 2, y - 1, "h:min", C_DIM)
        canvas.text_ellipsis(0, min(y + (1 if canvas.h - y > 3 else 0), canvas.h - 2), at, canvas.w, C_WHITE)
        canvas.text_ellipsis(0, canvas.h - 1, f"{m.method} · {'timetable' if m.source != 'calculated' else 'calculated'}",
                             canvas.w, C_DIM)
