"""The text widgets of the ``birds`` source (#819): ``today``, ``latest`` and ``chorus``. They read the same model as
the full-screen page (``render/birdsmodel.py``)."""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, Column, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREEN, C_GREY, C_WHITE, C_YELLOW, draw_table, notice
from ttywall.render import birdsmodel as M


def _head(m: M.Model, canvas: Canvas, title: str) -> None:
    if m.old:
        canvas.text_ellipsis(0, 0, f"{title}  ({m.old})", canvas.w, C_YELLOW, bold=True)
        return
    canvas.text_ellipsis(0, 0, title, canvas.w, C_WHITE, bold=True)
    more = f"{m.species_count} species  {m.detections} detections"
    if len(title) + 2 + len(more) <= canvas.w:
        canvas.text(canvas.w - len(more), 0, more, C_DIM)


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (80, 20), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view, view.now)
        if not m.species:
            notice(canvas, view, m.reason)
            return
        self.draw(m, view.now, canvas)

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        raise NotImplementedError


class TodayWidget(_Widget):
    """Every species of today, the one heard last on top: count, first and last time."""

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        _head(m, canvas, "Birds today")
        rows = [[s.name, str(s.count), M.clock(s.first, m.tz, m.hour_format), M.clock(s.last, m.tz, m.hour_format)]
                for s in sorted(m.species, key=lambda s: -s.last)]
        draw_table(canvas.sub(0, 1, canvas.w, canvas.h - 1),
                   [Column("SPECIES", 10, 9), Column("COUNT", 5, 7, "r"), Column("FIRST", 5, 3, "r"),
                    Column("LAST", 5, 6, "r")], rows)


class LatestWidget(_Widget):
    """The species heard last: names, time, how sure, how often today."""

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        s = m.latest
        assert s is not None
        when = M.clock(s.last, m.tz, m.hour_format) + ("" if m.old else f"  {M.ago(s.last, now)}")
        _head(m, canvas, "Latest bird")
        y = 2 if canvas.h > 8 else 1
        canvas.text_ellipsis(0, y, s.name.upper(), canvas.w, C_GREEN, bold=True)
        canvas.text_ellipsis(0, y + 1, s.sci, canvas.w, C_GREY)
        canvas.text_ellipsis(0, y + 2, when, canvas.w, C_CYAN)
        y += 3
        if s.conf is not None:
            bar = max(0, min(20, canvas.w - 11))
            full = round(bar * s.conf / 100)
            shades = canvas.glyphs.shades
            canvas.text(0, y, shades[-1] * full + shades[1] * (bar - full), C_CYAN)
            canvas.text_ellipsis(bar + 1, y, f"{s.conf} % sure", canvas.w - bar - 1, C_WHITE)
            y += 1
        canvas.text_ellipsis(0, y, f"{s.count} time{'' if s.count == 1 else 's'} today", canvas.w, C_WHITE)
        y += 2
        if m.new is not None and y < canvas.h:
            canvas.text_ellipsis(0, y, f"New this year: {m.new.name}", canvas.w, C_CYAN, bold=True)


class ChorusWidget(_Widget):
    """A grid of species by hour in characters: denser means more detections (each row against its own maximum)."""

    def draw(self, m: M.Model, now: float, canvas: Canvas) -> None:
        _head(m, canvas, "Dawn chorus" if m.sun else "Species by hour")
        lo, hi = M.span(m)
        hours = hi - lo
        name_w = max(8, min(22, canvas.w - hours - 6))
        cw = max(1, min(4, (canvas.w - name_w - 6) // hours))
        x0 = name_w + 1
        # no room for every hour: the latest ones
        shown = max(1, min(hours, (canvas.w - x0 - 5) // cw))
        now_h = int(M.hour_of(now, m.tz))
        start = max(lo, min(hi - shown, now_h - shown + 1))
        shades = canvas.glyphs.shades
        room = canvas.h - 2
        rows = m.species[:room] if len(m.species) <= room else m.species[:max(0, room - 1)]
        for y, s in enumerate(rows, start=1):
            canvas.text_ellipsis(0, y, s.name, name_w, C_WHITE)
            per = M.per_hour(s.series(), lo, hi)
            top = max(per) or 1
            for i in range(shown):
                h = start + i
                v = per[h - lo]
                if v:
                    ch = shades[1 + min(len(shades) - 2, int((len(shades) - 1) * v / top * 0.999))]
                    canvas.text(x0 + i * cw, y, ch * max(1, cw - (cw > 2)), C_GREEN)
                elif h <= now_h:
                    canvas.text(x0 + i * cw, y, ".", C_DIM)
            count = str(s.count) if s.count < 10000 else f"{min(s.count // 1000, 999)}k"
            canvas.text(canvas.w - len(count), y, count, C_WHITE, bold=True)
        if len(m.species) > len(rows):
            canvas.text_ellipsis(0, len(rows) + 1, f"+{m.species_count - len(rows)} more species", canvas.w, C_GREY)
        axis = canvas.h - 1
        step = max(1, -(-3 // cw))
        sun_h = int(M.hour_of(m.sun[1], m.tz)) if m.sun and m.sun[1] is not None else None
        mark = (sun_h - start) * cw if sun_h is not None and start <= sun_h < start + shown else None
        for i in range(0, shown, step):
            if mark is None or not i * cw - 1 <= mark <= i * cw + 2:       # the sunrise mark has its place
                if x0 + i * cw + 2 <= canvas.w:
                    canvas.text(x0 + i * cw, axis, f"{start + i:02d}", C_GREY)
        if mark is not None:
            canvas.text(x0 + mark, axis, "^", C_YELLOW)
            canvas.text_ellipsis(0, axis, f"^ sunrise {M.clock(m.sun[1], m.tz, m.hour_format)}", name_w, C_YELLOW)
