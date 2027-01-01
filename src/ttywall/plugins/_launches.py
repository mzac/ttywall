"""The text widgets of the ``launches`` source (#820): ``next`` and ``list``. They read the same model as the
full-screen page (``render/launchesmodel.py``)."""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, draw_big, notice
from ttywall.render import launchesmodel as M

_FG = {"ok": C_GREEN, "info": C_CYAN, "warn": C_YELLOW, "crit": C_RED, "unknown": C_GREY}


def _name(x: M.Launch) -> str:
    return f"{x.rocket}  {x.mission}" if x.mission else x.rocket


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (80, 20), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view, view.now)
        if not m.launches:
            notice(canvas, view, m.reason)
            return
        self.draw(m, view.now, canvas)

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        raise NotImplementedError


class NextWidget(_Widget):
    """The next launch: its name, the countdown in large digits, time, site and status. No count is shown from a
    list that is old."""

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        x = m.launches[0]
        level, word, _ = M.STATUS[x.status]
        canvas.text_ellipsis(0, 0, _name(x), canvas.w, C_WHITE, bold=True)
        sign, number, note = M.countdown(x, now)
        y = 1
        if m.old:
            canvas.text_ellipsis(0, y, f"{m.old}: no countdown", canvas.w, C_YELLOW)
            y += 1
        else:
            room = canvas.h - 5
            drawn = None
            if room >= 3 and all(ch in "0123456789:" for ch in number):
                drawn = draw_big(canvas, 3, y, number, C_WHITE, canvas.w - 3, room, 8)
            if drawn:
                canvas.text(0, y + drawn[1] // 2, sign, C_CYAN, bold=True)
                y += drawn[1]
                canvas.text_ellipsis(0, y, note, canvas.w, C_DIM)
                y += 1
            else:
                canvas.text_ellipsis(0, y, f"{sign}{number}  {note}", canvas.w, C_CYAN, bold=True)
                y += 1
        when = f"NET {M.when_text(x, m.tz, m.hour_format)}"
        if x.was is not None:
            when += f"  (was {M.day_text(x.was, m.tz)} {M.clock(x.was, m.tz, m.hour_format)})"
        rows = [(when, C_WHITE), (", ".join(v for v in (x.pad, x.site) if v), C_GREY),
                (f"Status: {word}", _FG[level])]
        if x.window_start is not None and x.window_end is not None and x.window_end - x.window_start >= 60:
            rows.append((f"Window {M.clock(x.window_start, m.tz, m.hour_format)} to "
                         f"{M.clock(x.window_end, m.tz, m.hour_format)}", C_DIM))
        for text, colour in rows:
            if y >= canvas.h:
                break
            if text:
                canvas.text_ellipsis(0, y, text, canvas.w, colour)
                y += 1


class ListWidget(_Widget):
    """The next launches, one line each: time, rocket and mission, status."""

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        head = "Launches" + (f"  ({m.old})" if m.old else "")
        canvas.text_ellipsis(0, 0, head, canvas.w, C_YELLOW if m.old else C_WHITE, bold=True)
        twelve = m.hour_format == "12h"
        time_w = 18 if twelve else 15               # "Wed 23 Sep 14:00"
        for y, x in enumerate(m.launches, start=1):
            if y >= canvas.h:
                break
            level, _, short = M.STATUS[x.status]
            d = M.launch_day(x, m.tz)
            if x.undated:
                when = M.period_text(x)
            elif x.precision == "day":
                when = f"{d:%a} {d.day} {d:%b}"
            else:
                when = f"{d.day:>2} {d:%b} {'~' if x.precision == 'hour' else ' '}{M.clock(x.net, m.tz, m.hour_format)}"
            canvas.text_ellipsis(0, y, when, time_w, C_CYAN)
            mark = short + ("*" if x.was is not None else "")
            canvas.text_ellipsis(time_w + 1, y, _name(x), max(1, canvas.w - time_w - 2 - len(mark)), C_WHITE)
            canvas.text(canvas.w - len(mark), y, mark, _FG[level])
        if len(m.launches) + 1 < canvas.h and any(x.was is not None for x in m.launches):
            canvas.text_ellipsis(0, canvas.h - 1, "* time moved", canvas.w, C_DIM)
