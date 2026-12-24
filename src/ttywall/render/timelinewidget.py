"""The core ``timeline`` widget (issue #133): one row per source, the last 24 hours (1 h to 7 d) as a bar of cells,
and the uptime of the window as a percentage. Data: ``Store.timeline`` (core/timeline.py). Also the core ``sla``
widget: the uptime of each source over 24 h, 7 d or 30 d as tiles, coloured against a target.

Cell of the bar: the worst level in that slice of time. crit red, stale/unknown (source stale, failed, item unknown) grey,
warn amber, ok a dim green line; a slice before the source was first seen is blank. Each level has its own character
as well as its colour (the shades of the glyph profile: ``#`` ``.`` ``:`` in ASCII) so it reads without colour. With
half blocks (xterm, ``linux-blocks``) a cell holds two slices: where a problem starts or ends inside a cell and the
other half is ok, the cell is ``▌`` or ``▐`` (two different problem levels in one cell show the worse one). A header
row shows the span at the left, ticks at whole hours (days beyond 36 h) and ``now`` at the right.

Options (``OPTIONS_SCHEMA``): ``sources`` (order; each an id or ``{source, label}``; default every source with
history), ``hours`` (1-168, default 24), ``strict`` (warn counts as down in the uptime), ``hide_ok`` (leave out sources
without a problem in the window), ``uptime`` (show the percentage, default true), ``objects`` (one row per object, an item of the listed sources that had a problem in the
window, instead of one per source; the label is the item's title, prefixed with the source when several are listed; an
object is tracked from its first problem on), ``annotations`` (a row of marks under the header for ttywall's own acks ``A`` (of the listed sources), a mute
``M`` and its end ``m``, and applied schedule boundaries ``S``; one mark per cell, the first of ack, mute, schedule wins;
shown only with the header and room for two rows below it), ``target`` (percent: the uptime is
green at or above it, red below; without it green from 99.9, amber from 99, else red), ``columns`` (more uptime
percentages over ``24h``, ``7d`` or ``30d``, labelled in the header; dropped from the right in a narrow box),
``pixels`` (``auto`` | ``off``: on a graphics display that shows pixel boxes the bars alone are a picture,
``render/timelinebars.py``; labels, percentages and marks stay text).
Rows that do not fit are replaced by ``+N more``. Needs 3 rows for the header; with 1 or 2 only the rows.
"""

from __future__ import annotations

from typing import Any, Mapping, NamedTuple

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
        "columns": {"type": "array", "maxItems": 3, "items": {"type": "string", "enum": ["24h", "7d", "30d"]},
                    "description": "more uptime columns right of the bars, one per line: 24h, 7d, 30d"},
        "pixels": {"enum": ["auto", "off"], "description": "auto: the bars are drawn in pixels on graphics displays"},
        "objects": {"type": "boolean", "description": "one row per object (an item that had a problem) instead of per source"},
        "annotations": {"type": "boolean", "description": "a row of marks for acks (A), mutes (M start, m end) and schedule boundaries (S)"},
        "target": {"type": "number", "minimum": 0, "maximum": 100},
    },
}
SLA_WINDOWS = {"24h": 86400.0, "7d": 7 * 86400.0, "30d": 30 * 86400.0}
SLA_OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sources": {"type": "array", "maxItems": MAX_SOURCES, "items": _SRC},
        "window": {"enum": list(SLA_WINDOWS)},
        "target": {"type": "number", "minimum": 0, "maximum": 100},
        "strict": {"type": "boolean"},
        "size": {"enum": ["auto", "small", "big"]},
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


def _object_rows(store: Store, options: Mapping[str, Any], start: float, now: float) -> list[tuple[str, str, Any]]:
    """(key in ``Store.object_timeline``, label, timeline) per object with a problem in the window, worst first."""
    srcs = _rows(store, options)
    ot = store.object_timeline
    out = []
    for sid, slabel in srcs:
        items = store._items.get(sid, {})
        for k in TL.objects_of(ot, sid):
            ok = TL.object_key(sid, k)
            segs = ot.segments(ok, start, now)
            if not segs:
                continue
            it = items.get(k)
            name = (it.title if it is not None and it.title else k)
            label = f"{slabel}/{name}" if len(srcs) > 1 else name
            out.append((max(TL.RANK[lv] for _, _, lv in segs), -max(b for _, b, _ in segs), ok, label))
    out.sort(key=lambda r: (-r[0], r[1], r[3]))
    return [(ok, label, ot) for _, _, ok, label in out]


def _fmt(v: float | None) -> str:
    if v is None:
        return "  -  "
    if v >= 99.995:
        return "100%"
    return f"{v:.2f}%" if v >= 99 else f"{v:.1f}%"


def _target(options: Mapping[str, Any]) -> float | None:
    t = options.get("target")
    return float(t) if isinstance(t, (int, float)) and not isinstance(t, bool) and 0 <= t <= 100 else None


def _up_colour(v: float | None, target: float | None) -> int:
    if v is None:
        return W.C_DIM
    if target is not None:
        return W.C_LIGHTGREEN if v >= target else W.C_RED
    return W.C_LIGHTGREEN if v >= 99.9 else W.C_AMBER if v >= 99 else W.C_RED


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


_NOTE_STYLE = {TL.ACK: ("A", W.C_AMBER, 3), TL.MUTE: ("M", W.C_LIGHTBLUE, 2), TL.UNMUTE: ("m", W.C_LIGHTBLUE, 1),
               TL.SCHED: ("S", W.C_CYAN, 0)}


def _notes(canvas: Canvas, store: Store, y: int, x0: int, w: int, start: float, end: float, sources: set[str]) -> None:
    """The row of marks: one letter per cell (acks of other sources than the rows' are left out); a dim line otherwise."""
    canvas.text(x0, y, canvas.glyphs.single.h * w, W.C_DIM)
    step = (end - start) / w
    best: dict[int, tuple[int, str, int]] = {}
    for ts, kind, src in store.annotations.between(start, end):
        if kind == TL.ACK and src not in sources:
            continue
        ch, fg, rank = _NOTE_STYLE[kind]
        x = min(w - 1, int((ts - start) // step))
        if x not in best or rank > best[x][2]:
            best[x] = (fg, ch, rank)
    for x, (fg, ch, _) in best.items():
        canvas.put(x0 + x, y, ch, fg, W.C_BLACK, True)


def _columns(options: Mapping[str, Any]) -> list[tuple[str, float]]:
    raw = options.get("columns")
    names = [c for c in raw if isinstance(c, str) and c in SLA_WINDOWS] if isinstance(raw, list) else []
    return [(c, SLA_WINDOWS[c]) for c in dict.fromkeys(names)][:3]


class Bars(NamedTuple):
    """The bar area of a drawn timeline, in cells of its canvas, and what each row of it shows."""

    x: int
    y: int
    w: int
    timeline: Any
    keys: tuple[str, ...]
    window: float


def draw_timeline(canvas: Canvas, store: Store, options: Mapping[str, Any], pixel_bars: int = 0) -> "Bars | None":
    """Draw the widget. With ``pixel_bars`` (the narrowest bar area, in cells, worth a picture) the bar cells are
    left blank and returned as ``Bars`` for the caller to draw in pixels."""
    if canvas.w <= 0 or canvas.h <= 0:
        return None
    now = store.clock()
    hours = _hours(options)
    window = hours * 3600.0
    strict = bool(options.get("strict"))
    show_up = options.get("uptime") is not False
    target = _target(options)
    tl = store.timeline
    if options.get("objects") is True:
        orows = _object_rows(store, options, now - window, now)
        rows = [(k, lb) for k, lb, _ in orows]
        tl = store.object_timeline
    else:
        rows = _rows(store, options)
        if options.get("hide_ok"):
            rows = [r for r in rows if tl.segments(r[0], now - window, now)]
    if not rows:
        canvas.text_ellipsis(0, 0, "timeline: no history yet" if not options.get("hide_ok") and options.get("objects") is not True
                             else "no incidents", canvas.w, W.C_DIM)
        return None
    g = canvas.glyphs
    half = bool(g.half_blocks)
    labels = [sanitize(lb) for _, lb in rows]
    extra = _columns(options)
    lab_w = min(max([len(x) for x in labels] + ([5] if options.get("annotations") is True else [])), max(4, canvas.w // 3), 14)
    bar_x = lab_w + 1
    # the percentage columns, right of the bars: the window's own first, then ``columns``; 7 cells each
    pct = [(f"{int(hours)}h" if hours < 48 else f"{int(hours // 24)}d", window)] if show_up else []
    pct += [c for c in extra if not (show_up and c[1] == window)]  # the window's own is there already
    while pct and canvas.w - bar_x - 7 * len(pct) < (8 if len(pct) == 1 else 16):
        pct.pop()
    bar_w = canvas.w - bar_x - 7 * len(pct)
    if bar_w < 8:
        lab_w = max(2, canvas.w - 9)
        bar_x = lab_w + 1
        bar_w = canvas.w - bar_x
    if bar_w < 1:
        canvas.text_ellipsis(0, 0, "timeline: too small", canvas.w, W.C_DIM)
        return None
    header = canvas.h >= 3
    y0 = 1 if header else 0
    if header:
        _ticks(canvas, 0, bar_x, bar_w, hours)
        if extra:  # name the columns once there is more than the window's own
            for i, (name, _) in enumerate(pct):
                canvas.text(canvas.w - 7 * (len(pct) - 1 - i) - len(name), 0, name, W.C_GREY)
    room = canvas.h - y0
    if options.get("annotations") is True and header and room >= 3:
        _notes(canvas, store, y0, bar_x, bar_w, now - window, now, {k.split(TL.OBJ_SEP)[0] for k, _ in rows})
        canvas.text_ellipsis(0, y0, "notes", lab_w, W.C_DIM)
        y0 += 1
        room -= 1
    n = len(rows)
    shown = rows[:room] if n <= room else rows[: max(0, room - 1)]
    start = now - window
    step = window / bar_w
    pixels = bool(pixel_bars) and bar_w >= pixel_bars and bool(shown)
    for i, (sid, _) in enumerate(rows[: len(shown)]):
        y = y0 + i
        canvas.text_ellipsis(0, y, labels[i], lab_w, W.C_GREY, bold=True)
        first = tl.first_seen(sid)
        segs = tl.segments(sid, start, now)
        if pixels:
            pass  # the cells stay blank: the picture is drawn over them
        elif half:  # two slices per cell
            hl = TL.bucket_levels(segs, start, step / 2, 2 * bar_w)
            for x in range(bar_w):
                seen = [first is not None and start + (2 * x + k + 1) * step / 2 > first for k in (0, 1)]
                if not any(seen):
                    continue  # before the source was first seen: blank
                a, b = (hl[2 * x] if seen[0] else 0), (hl[2 * x + 1] if seen[1] else 0)
                if a == b or (a and b):  # one level, or two problem levels: the worse fills the cell
                    lv = a if TL.RANK[a] >= TL.RANK[b] else b
                    if lv or all(seen):
                        ch, fg, bold = _cell_style(lv, g)
                        canvas.put(bar_x + x, y, ch, fg, W.C_BLACK, bold)
                    continue
                _, fg, bold = _cell_style(a or b, g)
                canvas.put(bar_x + x, y, "\u258c" if a else "\u2590", fg, W.C_BLACK, bold)
        else:
            levels = TL.bucket_levels(segs, start, step, bar_w)
            for x, lv in enumerate(levels):
                t_end = start + (x + 1) * step
                if first is None or t_end <= first:
                    continue  # before the source was first seen: blank
                ch, fg, bold = _cell_style(lv, g)
                canvas.put(bar_x + x, y, ch, fg, W.C_BLACK, bold)
        for c, (_, w) in enumerate(pct):
            v = tl.uptime(sid, w, now, strict)
            fg = _up_colour(v, target)
            txt = _fmt(v)
            canvas.text(canvas.w - 7 * (len(pct) - 1 - c) - len(txt), y, txt, fg, bold=fg in (W.C_RED, W.C_AMBER))
    if len(shown) < n:
        canvas.text_ellipsis(0, y0 + room - 1, f"+{n - len(shown)} more", canvas.w, W.C_DIM)
    if not pixels:
        return None
    return Bars(bar_x, y0, bar_w, tl, tuple(sid for sid, _ in shown), window)


def _sla_fmt(v: float) -> str:
    if v >= 99.995:
        return "100"
    return f"{v:.2f}" if v >= 99 else f"{v:.1f}"


def draw_sla(canvas: Canvas, store: Store, options: Mapping[str, Any]) -> None:
    """The core ``sla`` widget: one tile per source with its uptime over ``window`` (24h, 7d, default 30d), green at
    or above ``target`` (default 99.9), red below, dim without history. The label carries the window and the target."""
    from ttywall.plugins._common import KpiTile, _tile_layout, draw_tile_grid

    if canvas.w <= 0 or canvas.h <= 0:
        return
    now = store.clock()
    wname = options.get("window") if options.get("window") in SLA_WINDOWS else "30d"
    window = SLA_WINDOWS[str(wname)]
    target = _target(options)
    if target is None:
        target = 99.9
    strict = bool(options.get("strict"))
    rows = _rows(store, options)
    if not rows:
        canvas.text_ellipsis(0, 0, "sla: no history yet", canvas.w, W.C_DIM)
        return
    tgt = f"{target:g}"
    tiles = []
    for sid, label in rows:
        v = store.timeline.uptime(sid, window, now, strict)
        lab = f"{sanitize(label)} {wname} (SLA {tgt}%)"
        if v is None:
            tiles.append(KpiTile(lab, "--", W.C_DIM, "--", "", (), None, True))
            continue
        num = _sla_fmt(v)
        tiles.append(KpiTile(lab, f"{num}%", _up_colour(v, target), num, "%"))
    if _tile_layout(len(tiles), canvas.w, canvas.h, 22, 16) is None:
        # too small for tiles: one row each (label left, value right)
        room = canvas.h if len(tiles) <= canvas.h else max(1, canvas.h - 1)
        for i, t in enumerate(tiles[:room]):
            canvas.text(max(0, canvas.w - len(t.value)), i, t.value, t.fg, bold=t.fg == W.C_RED)
            canvas.text_ellipsis(0, i, t.label, max(0, canvas.w - len(t.value) - 1), W.C_GREY)
        if len(tiles) > room:
            canvas.text_ellipsis(0, canvas.h - 1, f"+{len(tiles) - room} more", canvas.w, W.C_DIM)
        return
    draw_tile_grid(canvas, tiles, size=str(options.get("size") or "auto"))
