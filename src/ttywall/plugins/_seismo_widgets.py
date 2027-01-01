"""The text widgets of the ``seismo`` source (#826): ``trace`` (the last minutes) and ``activity`` (one bar per
quarter hour). Both draw with the console's own block glyphs."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREY, C_WHITE, C_YELLOW, notice
from ttywall.render import seismomodel as M
from ttywall.render.transitmodel import zone


def bars(canvas: Canvas, x: int, y: int, h: int, values: list[float | None], top: float, fg: int) -> None:
    """One column per value, ``h`` rows high, ``top`` = full height; None stays empty, anything else shows at least
    the lowest glyph."""
    levels = canvas.glyphs.spark
    n = len(levels)
    for i, v in enumerate(values):
        if v is None:
            continue
        fill = max(1, min(h * n, round(v / top * h * n))) if top > 0 else 1
        for r in range(h):
            part = min(n, fill - r * n)
            if part <= 0:
                break
            canvas.text(x + i, y + h - 1 - r, levels[part - 1], fg)


def _head(canvas: Canvas, view: SourceView, m: M.Model, title: str) -> None:
    if m.reason:
        since = f" since {datetime.fromtimestamp(m.last, zone(view.tz)):%H:%M}" if m.last else ""
        canvas.text_ellipsis(0, 0, f"{title}  ({m.reason}{since})", canvas.w, C_YELLOW, bold=True)
    else:
        canvas.text_ellipsis(0, 0, title, canvas.w, C_WHITE, bold=True)


class TraceWidget:
    """The last minutes as a block trace: the height of a column is the largest movement in its time."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "minutes": {"type": "integer", "minimum": 1, "maximum": 60, "default": 5, "title": "Minutes shown"}}}
    size_hints = SizeHints((40, 8), (80, 16), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.minutes = int((options or {}).get("minutes", 5))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view)
        if not m.heard:
            notice(canvas, view, m.reason)
            return
        now = "–" if m.reason else m.amount(m.now)
        _head(canvas, view, m, f"Ground now {now}" + (f"  {m.word}" if m.word and not m.reason else ""))
        end = view.now if m.reason else max(m.last, view.now - 2)
        cols = M.columns(m.drum, end - self.minutes * 60, end, canvas.w)
        values = [None if c is None else float(max(-c[0], c[1])) for c in cols]
        top = max((v for v in values if v is not None), default=0.0)
        bars(canvas, 0, 1, max(1, canvas.h - 2), values, top, C_DIM if m.reason else C_CYAN)
        y = canvas.h - 1
        left, right = f"{self.minutes} min ago", "now"
        canvas.text(0, y, left, C_GREY)
        canvas.text(canvas.w - len(right), y, right, C_GREY)
        peak = f"peak {m.amount(top or None)}"
        if len(peak) + len(left) + len(right) + 4 <= canvas.w:
            canvas.text((canvas.w - len(peak)) // 2, y, peak, C_GREY)


class ActivityWidget:
    """How busy the ground was: one bar per quarter hour, newest at the right."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (96, 10), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view)
        if not m.heard:
            notice(canvas, view, m.reason)
            return
        _head(canvas, view, m, f"Activity per quarter hour ({m.unit}, RMS)")
        n = min(96, canvas.w)
        first = int(view.now // 900) - n + 1
        by = {int(r[0] // 900): M.rms([r]) for r in m.quarters}
        values = [by.get(first + i) for i in range(n)]
        top = max((v for v in values if v is not None), default=0.0)
        h = max(1, canvas.h - 3)
        bars(canvas, canvas.w - n, 1, h, values, top, C_DIM if m.reason else C_CYAN)
        tz = zone(view.tz)
        free = 0
        for i in range(n):
            when = datetime.fromtimestamp((first + i) * 900, tz)
            x = canvas.w - n + i
            if when.minute == 0 and when.hour % 3 == 0 and x >= free and x + 2 <= canvas.w:
                canvas.text(x, 1 + h, f"{when:%H}", C_GREY)
                free = x + 3
        if canvas.h > 2 + h:
            canvas.text_ellipsis(0, 2 + h, f"highest {m.amount(top or None)}", canvas.w, C_GREY)
