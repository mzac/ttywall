"""Drawing helpers shared by the built-in source plugins.

Imports only ``ttywall.plugin_api`` and the standard library, like any plugin. It is internal to
the built-ins (the plugin API has no table/bar/spark helpers yet, see docs/plugins.md "Gaps"); a
third-party plugin copies what it needs (``examples/plugin-template/`` does).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ttywall.plugin_api import Canvas, Column, Item, Severity, SourceView, TermProfile

C_RED, C_GREEN, C_YELLOW, C_BLUE, C_CYAN, C_GREY, C_DIM, C_WHITE = 1, 2, 3, 4, 6, 7, 8, 15
SEV_FG = {Severity.OK: C_GREEN, Severity.INFO: C_CYAN, Severity.WARN: C_YELLOW,
          Severity.UNKNOWN: C_GREY, Severity.CRIT: C_RED}
SEV_WORD = {Severity.OK: "OK", Severity.INFO: "INFO", Severity.WARN: "WARN",
            Severity.UNKNOWN: "UNKN", Severity.CRIT: "CRIT"}


@dataclass(frozen=True)
class Cell:
    text: str
    fg: int = C_GREY
    bold: bool = False


def fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def _txt(c: "str | Cell") -> str:
    return c.text if isinstance(c, Cell) else str(c)


def plan_columns(columns: Sequence[Column], rows: Sequence[Sequence["str | Cell"]], width: int,
                 gap: int = 2) -> list[tuple[int, int]]:
    """Which columns fit, and their widths: ``[(column index, width)]``. Low priority goes first."""
    keep = list(range(len(columns)))

    def need(idx: Sequence[int]) -> int:
        return sum(columns[i].min_width for i in idx) + gap * max(0, len(idx) - 1)

    while len(keep) > 1 and need(keep) > width:
        keep.remove(min(keep, key=lambda i: (columns[i].priority, -i)))
    nat: dict[int, int] = {}
    for i in keep:
        c = columns[i]
        n = max([len(c.title)] + [len(_txt(r[i])) for r in rows if i < len(r)])
        if c.max_width:
            n = min(n, c.max_width)
        nat[i] = max(n, c.min_width)
    widths = {i: min(columns[i].min_width, max(1, width)) for i in keep}
    spare = width - sum(widths.values()) - gap * max(0, len(keep) - 1)
    for i in sorted(keep, key=lambda i: (-columns[i].priority, i)):
        grow = min(max(0, nat[i] - widths[i]), max(0, spare))
        widths[i] += grow
        spare -= grow
    return [(i, widths[i]) for i in keep]


def draw_table(canvas: Canvas, columns: Sequence[Column], rows: Sequence[Sequence["str | Cell"]],
               *, header: bool = True, gap: int = 2) -> int:
    """Draw a table; low-priority columns drop when narrow; overflow becomes ``+N more``."""
    if canvas.w <= 0 or canvas.h <= 0 or not columns:
        return 0
    plan = plan_columns(columns, rows, canvas.w, gap)
    y = 0
    if header and canvas.h > 1:
        x = 0
        for i, w in plan:
            t = columns[i].title
            canvas.text_ellipsis(x, 0, t.rjust(w) if columns[i].align == "r" else t, w, C_DIM, bold=True)
            x += w + gap
        y = 1
    room = canvas.h - y
    shown, overflow = rows, 0
    if len(rows) > room:
        keep_n = max(0, room - 1) if room >= 2 else room
        overflow = len(rows) - keep_n if room >= 2 else 0
        shown = rows[:keep_n]
    for r in shown:
        x = 0
        for i, w in plan:
            cell = r[i] if i < len(r) else ""
            text = _txt(cell)
            if len(text) > w:
                text = text[: max(0, w - 1)] + canvas.glyphs.ellipsis
            text = text.rjust(w) if columns[i].align == "r" else text.ljust(w)
            fg, bold = (cell.fg, cell.bold) if isinstance(cell, Cell) else (C_GREY, False)
            canvas.text(x, y, text, fg, bold=bold, max_w=w)
            x += w + gap
        y += 1
    if overflow and y < canvas.h:
        canvas.text_ellipsis(0, y, f"+{overflow} more", canvas.w, C_DIM)
        y += 1
    return y


def spark(canvas: Canvas, x: int, y: int, w: int, values: Sequence[float], fg: int = C_CYAN) -> None:
    """Sparkline of the last ``w`` values scaled to their own min..max (glyphs from the profile)."""
    if w <= 0 or len(values) < 2:
        return
    vals = list(values)[-w:]
    levels = canvas.glyphs.spark
    lo, hi = min(vals), max(vals)
    n = len(levels)
    for i, v in enumerate(vals):
        idx = 0 if hi <= lo else int((v - lo) / (hi - lo) * (n - 1) + 0.5)
        canvas.put(x + i, y, levels[min(n - 1, max(0, idx))], fg)


def bar(canvas: Canvas, x: int, y: int, w: int, fraction: float, fg: int = C_GREEN) -> None:
    if w <= 0:
        return
    f = 0.0 if fraction != fraction else min(1.0, max(0.0, fraction))
    filled = int(round(f * w))
    full = canvas.glyphs.shades[-1]
    empty = canvas.glyphs.shades[1] if len(canvas.glyphs.shades) > 1 else "."
    for i in range(w):
        canvas.put(x + i, y, full if i < filled else empty, fg if i < filled else C_DIM)


def notice(canvas: Canvas, view: SourceView, text: str) -> None:
    """One dim line saying why there is nothing to show (and how old the data is)."""
    if view.status.state.value != "fresh" and view.age is not None:
        text = f"{text} (data {fmt_age(view.age)} old)"
    canvas.text_ellipsis(0, 0, text, canvas.w, C_GREY)


PROBLEM_COLUMNS = (
    Column("SEV", 4, 10),
    Column("OBJECT", 8, 9),
    Column("AGE", 3, 7, "r"),
    Column("DETAIL", 10, 3),
)


class ProblemsWidget:
    """The warn/crit items of this source, worst first. Options: ``max`` (rows)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items: list[Item] = sorted(view.problems, key=lambda i: (-int(i.severity), i.title))
        if self.max:
            items = items[: self.max]
        if not items:
            notice(canvas, view, "no problems" if view.items else "no data")
            return
        rows = []
        for it in items:
            fg = SEV_FG.get(it.severity, C_GREY)
            age = fmt_age(view.now - it.since) if it.since else "-"
            rows.append((Cell(SEV_WORD[it.severity], fg, True), Cell(it.title, C_WHITE),
                         age, Cell(it.detail, C_GREY)))
        draw_table(canvas, PROBLEM_COLUMNS, rows)
