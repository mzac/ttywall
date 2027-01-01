"""The text widgets of the ``onthisday`` source (#807): ``today`` and ``one``. They read the same model as the
full-screen page (``render/onthisdaymodel.py``)."""

from __future__ import annotations

import textwrap
from typing import Any, Mapping

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREY, C_WHITE, C_YELLOW, draw_big, notice
from ttywall.render import onthisdaymodel as M
from ttywall.render.onthisdaymodel import date_text, local_now  # noqa: F401 (re-exported to the plugin)


_WORD = {"birth": "born: ", "death": "died: ", "event": "", "holiday": ""}
FEW_NOTE = "few entries pass the filter today"
FEW_SHORT = "filter: few"       # beside the date, when the box has no row for the note


def _wrap(text: str, width: int, lines: int) -> list[str]:
    out = textwrap.wrap(text, max(1, width))
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][:max(0, width - 1)].rstrip() + "~"
    return out


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view, view.now)
        if m.day is None or not m.main:
            notice(canvas, view, m.reason)
            return
        title = f"On this day  {M.date_text(m.day)}"
        old = "old set" if m.old else ""
        canvas.text_ellipsis(0, 0, title, canvas.w - (len(old) + 1 if old else 0), C_YELLOW if old else C_WHITE,
                             bold=True)
        if old:
            canvas.text_ellipsis(max(0, canvas.w - len(old)), 0, old, canvas.w, C_YELLOW)
        noted = self.draw(m, canvas, M.index(m, view.now))
        if m.few and not old and not noted and canvas.w >= len(title) + 1 + len(FEW_SHORT):
            canvas.text(canvas.w - len(FEW_SHORT), 0, FEW_SHORT, C_DIM)

    def draw(self, m: M.Model, canvas: Canvas, at: int) -> bool:
        """Draws below the title line; true when it had room to say that the filter left only a few."""
        raise NotImplementedError


class TodayWidget(_Widget):
    """The date, then year and text of each entry; the one that is up is highlighted and written out."""

    size_hints = SizeHints((40, 8), (80, 20), None, "both")

    def draw(self, m: M.Model, canvas: Canvas, at: int) -> bool:
        rows = list(m.main) + list(m.also)
        years = max((len(M.year_text(e.year)) for e in rows), default=4)
        left = years + 2 if years else 0
        width = max(1, canvas.w - left)
        room = canvas.h - 1
        current = _wrap(_WORD[rows[at].kind] + rows[at].text, width, max(1, min(room, max(3, room // 3))))
        # every other entry takes one row, wrapped to two when the box has rows to spare
        each = 2 if room - len(current) >= 2 * (len(rows) - 1) else 1
        blocks = [current if i == at else _wrap(_WORD[e.kind] + e.text, width, each) for i, e in enumerate(rows)]
        start = 0       # the first entry drawn: as early as the one that is up still fits
        while start < at and sum(map(len, blocks[start:at + 1])) > room:
            start += 1
        y = 1
        for i in range(start, len(rows)):
            if y >= canvas.h:
                break
            hot = i == at
            canvas.text_ellipsis(0, y, M.year_text(rows[i].year).rjust(years), years, C_CYAN, bold=hot)
            for line in blocks[i]:
                if y >= canvas.h:
                    break
                canvas.text_ellipsis(left, y, line, width, C_WHITE if hot else C_GREY, bold=hot)
                y += 1
        if not m.few or y >= canvas.h:
            return False
        canvas.text_ellipsis(0, canvas.h - 1, FEW_NOTE, canvas.w, C_DIM)
        return True


class OneWidget(_Widget):
    """One entry in the whole box, the year large; the next one every ``rotate_seconds``."""

    size_hints = SizeHints((40, 8), (80, 20), None, "both")

    def draw(self, m: M.Model, canvas: Canvas, at: int) -> bool:
        e = m.main[at]
        y = 1
        ago = M.ago_text(e.year, m.this_year)
        if e.year is not None:
            digits = str(abs(e.year))
            tail = f"BC, {ago}" if e.year < 0 else ago
            drawn = draw_big(canvas, 0, 1, digits, C_CYAN, canvas.w, max(3, min(canvas.h // 2, 17)), max_scale=6) \
                if canvas.h >= 8 else None
            if drawn and drawn[0] + 2 + len(tail) <= canvas.w:
                canvas.text(drawn[0] + 2, 1 + drawn[1] // 2, tail, C_GREY)
                y = 1 + drawn[1]
            elif drawn:
                canvas.text_ellipsis(0, 1 + drawn[1], tail, canvas.w, C_GREY)
                y = 2 + drawn[1]
            else:
                canvas.text_ellipsis(0, y, f"{M.year_text(e.year)}  {ago}", canvas.w, C_CYAN, bold=True)
                y += 1
        if canvas.h - y > 4:
            y += 1
        count = f"{at + 1} of {len(m.main)}" if canvas.h - y > 3 else ""
        if count and m.few:
            count += f"  ·  {FEW_NOTE}"
        room = canvas.h - y - (1 if count else 0)
        for line in _wrap(_WORD[e.kind] + e.text, min(canvas.w, 100), max(1, room)):
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, line, canvas.w, C_WHITE, bold=True)
            y += 1
        if count and y < canvas.h:
            canvas.text_ellipsis(0, canvas.h - 1, count, canvas.w, C_DIM)
        return bool(count) and m.few
