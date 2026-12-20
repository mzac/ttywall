"""The core ``timeline`` widget (issue #133): one row per source, the last 24 hours (1 h to 7 d) as a bar of cells,
and the uptime of the window as a percentage. Data: ``Store.timeline`` (core/timeline.py).

Cell of the bar: the worst level in that slice of time. crit red, stale/unknown (source stale, failed, item unknown) grey,
warn amber, ok a dim green line; a slice before the source was first seen is blank. Each level has its own character
as well as its colour (the shades of the glyph profile: ``#`` ``.`` ``:`` in ASCII) so it reads without colour. A
header row shows the span at the left, ticks at whole hours (days beyond 36 h) and ``now`` at the right.

Options (``OPTIONS_SCHEMA``): ``sources`` (order; each an id or ``{source, label}``; default every source with
history), ``hours`` (1-168, default 24), ``strict`` (warn counts as down in the uptime), ``hide_ok`` (leave out sources
without a problem in the window), ``uptime`` (show the percentage, default true).
Rows that do not fit are replaced by ``+N more``. Needs 3 rows for the header; with 1 or 2 only the rows.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.core import timeline as TL
from ttywall.core.state import Store
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize
from ttywall.render.stripwidget import _SRC, shown_sources, specs  # noqa: F401  (shown_sources: refs)

MAX_SOURCES = 40
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sources": {"type": "array", "maxItems": MAX_SOURCES, "items": _SRC},
        "hours": {"type": "number", "minimum": 1, "maximum": 168},
        "strict": {"type": "boolean"},
        "hide_ok": {"type": "boolean"},
        "uptime": {"type": "boolean"},
    },
}


def _hours(options: Mapping[str, Any]) -> float:
    h = options.get("hours")
    return float(min(168, max(1, h))) if isinstance(h, (int, float)) and not isinstance(h, bool) else 24.0


def _rows(store: Store, options: Mapping[str, Any]) -> list[tuple[str, str]]:
    raw = options.get("sources")
    if isinstance(raw, list):
        return specs(store, options)
    have = set(store.timeline.sources())
    return [(s, s.upper()) for s in store.source_ids() if s in have]


def _fmt(v: float | None) -> str:
    if v is None:
        return "  -  "
    if v >= 99.995:
        return "100%"
    return f"{v:.2f}%" if v >= 99 else f"{v:.1f}%"


def _cell_style(level: int, g: Any) -> tuple[str, int, bool]:
    if level == TL.CRIT:
        return g.shades[-1], W.C_RED, True
    if level == TL.STALE:
        return g.shades[1], W.C_GREY, False
    if level == TL.WARN:
        return g.shades[2], W.C_AMBER, True
    return g.single.h, W.C_GREEN, False


def _ticks(canvas: Canvas, y: int, x0: int, w: int, hours: float) -> None:
    """Header row: the span at the left, tick marks at whole hours (or days) back, ``now`` at the right."""
    step = 1 if hours <= 6 else 6 if hours <= 36 else 24
    left = f"-{int(hours)}h" if hours < 48 else f"-{int(hours // 24)}d"
    row = [" "] * w
    for k in range(1, int(hours // step) + 1):
        pos = w - 1 - round(k * step / hours * w)
        if 0 <= pos < w:
            row[pos] = "'"
    canvas.text(x0, y, "".join(row), W.C_DIM)
    canvas.text(x0, y, left, W.C_GREY, max_w=w)
    if w > len(left) + 4:
        canvas.text(x0 + w - 3, y, "now", W.C_GREY, max_w=3)


def draw_timeline(canvas: Canvas, store: Store, options: Mapping[str, Any]) -> None:
    if canvas.w <= 0 or canvas.h <= 0:
        return
    now = store.clock()
    hours = _hours(options)
    window = hours * 3600.0
    strict = bool(options.get("strict"))
    show_up = options.get("uptime") is not False
    rows = _rows(store, options)
    if options.get("hide_ok"):
        rows = [r for r in rows if store.timeline.segments(r[0], now - window, now)]
    if not rows:
        canvas.text_ellipsis(0, 0, "timeline: no history yet" if not options.get("hide_ok") else "no incidents", canvas.w, W.C_DIM)
        return
    g = canvas.glyphs
    labels = [sanitize(lb) for _, lb in rows]
    up_w = 6 if show_up else 0
    lab_w = min(max(len(x) for x in labels), max(4, canvas.w // 3), 14)
    bar_x = lab_w + 1
    bar_w = canvas.w - bar_x - (up_w + 1 if show_up else 0)
    if bar_w < 8:  # very narrow: drop the percentage, then shrink the label
        show_up, up_w = False, 0
        bar_w = canvas.w - bar_x
    if bar_w < 8:
        lab_w = max(2, canvas.w - 9)
        bar_x = lab_w + 1
        bar_w = canvas.w - bar_x
    if bar_w < 1:
        canvas.text_ellipsis(0, 0, "timeline: too small", canvas.w, W.C_DIM)
        return
    header = canvas.h >= 3
    y0 = 1 if header else 0
    if header:
        _ticks(canvas, 0, bar_x, bar_w, hours)
    room = canvas.h - y0
    n = len(rows)
    shown = rows[:room] if n <= room else rows[: max(0, room - 1)]
    start = now - window
    step = window / bar_w
    for i, (sid, _) in enumerate(rows[: len(shown)]):
        y = y0 + i
        canvas.text_ellipsis(0, y, labels[i], lab_w, W.C_GREY, bold=True)
        first = store.timeline.first_seen(sid)
        levels = TL.bucket_levels(store.timeline.segments(sid, start, now), start, step, bar_w)
        for x, lv in enumerate(levels):
            t_end = start + (x + 1) * step
            if first is None or t_end <= first:
                continue  # before the source was first seen: blank
            ch, fg, bold = _cell_style(lv, g)
            canvas.put(bar_x + x, y, ch, fg, W.C_BLACK, bold)
        if show_up:
            v = store.timeline.uptime(sid, window, now, strict)
            fg = W.C_DIM if v is None else W.C_LIGHTGREEN if v >= 99.9 else W.C_AMBER if v >= 99 else W.C_RED
            txt = _fmt(v)
            canvas.text(canvas.w - len(txt), y, txt, fg, bold=v is not None and v < 99)
    if len(shown) < n:
        canvas.text_ellipsis(0, y0 + room - 1, f"+{n - len(shown)} more", canvas.w, W.C_DIM)
