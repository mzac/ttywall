"""Drawing helpers shared by the built-in source plugins.

Imports only ``ttywall.plugin_api``, ``aiohttp`` and the standard library, like any plugin. It is internal to
the built-ins (the plugin API has no table/bar/spark helpers yet, see docs/plugins.md "Gaps"); a
third-party plugin copies what it needs (``examples/plugin-template/`` does).
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any, Callable, Iterator, Mapping, Sequence

import aiohttp

from ttywall.plugin_api import Canvas, Column, Item, Severity, SourceView, TermProfile
from ttywall.plugin_api import SizeHints, big_number, big_size
from ttywall.render.bignum import fit_best
from ttywall.render.cells import sanitize  # noqa: F401 (re-exported to plugins)
from ttywall.render.tempramp import draw_range_bars, temp_colour  # noqa: F401 (re-exported to plugins)
from ttywall.render.widgets import GroupRow, group_row  # noqa: F401 (re-exported to plugins)
from ttywall.render.term import V_BAR, V_BAR_EMPTY, V_SPARK  # noqa: F401 (V_SPARK re-exported to plugins)

SINCE_BUDGET = 48 * 1024  # bytes of JSON (roughly) that write_since saves at most


def read_since(ctx: Any, field: str = "since") -> dict[str, tuple[Severity, float]]:
    """``key -> (severity, since)`` saved by an earlier run with ``write_since`` (a damaged value is ignored)."""
    raw = ctx.load_state()
    doc = raw.get(field) if isinstance(raw, dict) else None
    out: dict[str, tuple[Severity, float]] = {}
    if isinstance(doc, dict):
        for k, v in doc.items():
            try:
                sev, at = Severity.parse(v[0]), v[1]
                if isinstance(at, (int, float)) and not isinstance(at, bool):
                    out[str(k)] = (sev, float(at))
            except (TypeError, ValueError, KeyError, IndexError):
                continue
    return out


def write_since(ctx: Any, since: Mapping[str, tuple[Severity, float]], saved: dict[str, Any],
                field: str = "since") -> None:
    """Save ``since`` for the next start when it differs from ``saved`` (a dict the caller keeps; updated here).
    Only keys, severity names and times go in, nothing from the source."""
    doc: dict[str, list[Any]] = {}
    size = 0
    for k, v in sorted(since.items(), key=lambda kv: (kv[1][1], kv[0])):  # the oldest first: they matter most
        size += len(json.dumps(k)) + 40
        if size > SINCE_BUDGET:  # stay well under the 64 KiB of save_state: the newest are left out
            break
        doc[k] = [v[0].name.lower(), v[1]]
    doc = dict(sorted(doc.items()))
    if doc != saved.get(field):
        saved[field] = doc
        ctx.save_state(dict(saved))  # every field the caller keeps, not only this one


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


@dataclass(frozen=True)
class MeterCell(Cell):
    """A table value drawn as a meter: a bar ``width`` cells wide, then ``text``. A narrow column shows the text."""

    fraction: float = 0.0
    width: int = 8


def _txt(c: "str | Cell") -> str:
    if isinstance(c, MeterCell):
        return " " * (c.width + 1) + c.text  # the room it wants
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


EMPTY_CELLS = frozenset({"", "-", "--"})


def non_empty_columns(columns: Sequence[Column], rows: Sequence[Sequence["str | Cell"]]) -> list[int]:
    """Indexes of the columns that show something in at least one row (``-``, ``--`` and blanks are nothing).
    With no rows every column stays (the header still tells what the table is); at least one column is kept."""
    if not rows:
        return list(range(len(columns)))
    keep = [i for i in range(len(columns)) if any(i < len(r) and _txt(r[i]).strip() not in EMPTY_CELLS for r in rows)]
    return keep or [0]


def draw_table(canvas: Canvas, columns: Sequence[Column], rows: Sequence[Sequence["str | Cell"]],
               *, header: bool = True, gap: int = 2, hide_empty: bool = True) -> int:
    """Draw a table; low-priority columns drop when narrow; columns empty in every row are hidden (with their
    header) unless ``hide_empty`` is false; overflow becomes ``+N more``. A ``GroupRow`` among the rows is a
    heading across the table; it does not count as a row of data."""
    if canvas.w <= 0 or canvas.h <= 0 or not columns:
        return 0
    data = [r for r in rows if not isinstance(r, GroupRow)]
    if hide_empty:
        keep = non_empty_columns(columns, data)
        if len(keep) < len(columns):
            cols = [columns[i] for i in keep]
            rows = [r if isinstance(r, GroupRow) else [r[i] if i < len(r) else "" for i in keep] for r in rows]
            data = [r for r in rows if not isinstance(r, GroupRow)]
            columns = cols
    plan = plan_columns(columns, data, canvas.w, gap)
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
        shown = rows[:keep_n]
        while shown and isinstance(shown[-1], GroupRow):  # no heading without a row under it
            shown = shown[:-1]
        overflow = len(data) - sum(not isinstance(r, GroupRow) for r in shown) if room >= 2 else 0
    for r in shown:
        if isinstance(r, GroupRow):
            group_row(canvas, y, r)
            y += 1
            continue
        x = 0
        for i, w in plan:
            cell = r[i] if i < len(r) else ""
            if isinstance(cell, MeterCell):
                bw = min(cell.width, w - len(cell.text) - 1)
                if bw >= 3:
                    bar(canvas, x, y, bw, cell.fraction, cell.fg)
                    canvas.text(x + bw + 1, y, cell.text, cell.fg, bold=cell.bold, max_w=w - bw - 1)
                else:
                    canvas.text_ellipsis(x, y, cell.text, w, cell.fg, bold=cell.bold)
                x += w + gap
                continue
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


# smallest range (per unit) a sparkline stretches to: a series that moves less than this is drawn flat
SPARK_FLOORS: dict[str, float] = {"W": 5.0, "kW": 0.05, "%": 5.0, "°C": 1.0, "°F": 2.0, "V": 2.0, "A": 0.5, "dBm": 3.0,
                                  "ppm": 25.0, "hPa": 2.0, "mbar": 2.0, "lx": 20.0, "Mbit/s": 5.0, "Mbps": 5.0}
SPARK_MIN_POINTS = 5  # fewer samples than this draw nothing (a 2-4 cell stub looks like data and is not)


def spark_span_floor(values: Sequence[float], unit: str = "", min_span: float | None = None) -> float:
    """The span a sparkline is stretched to at least: ``min_span`` when given, else the unit's floor or 5 % of the
    values' magnitude (whichever is larger)."""
    if min_span is not None:
        return max(0.0, float(min_span))
    mag = max((abs(v) for v in values), default=0.0)
    return max(SPARK_FLOORS.get(unit.strip(), 0.0), 0.05 * mag)


def spark(canvas: Canvas, x: int, y: int, w: int, values: Sequence[float], fg: int = V_SPARK, *,
          unit: str = "", min_span: float | None = None, min_points: int = SPARK_MIN_POINTS) -> None:
    """Sparkline of the last ``w`` values (glyphs from the profile), right-aligned in ``w`` cells so a short
    history grows from the right. Scaled to the series' own min..max but at least ``min_span`` (default: the unit's
    floor, else 5 % of the magnitude), so noise on a flat value stays flat. Nothing below ``min_points`` samples."""
    if w <= 0 or len(values) < max(2, min_points):
        return
    vals = list(values)[-w:]
    levels = canvas.glyphs.spark
    lo, hi = min(vals), max(vals)
    floor = spark_span_floor(vals, unit, min_span)
    if hi - lo < floor:
        mid = (hi + lo) / 2
        lo, hi = mid - floor / 2, mid + floor / 2
    n = len(levels)
    x0 = x + w - len(vals)
    for i, v in enumerate(vals):
        idx = 0 if hi <= lo else int((v - lo) / (hi - lo) * (n - 1) + 0.5)
        canvas.put(x0 + i, y, levels[min(n - 1, max(0, idx))], fg)


def bar(canvas: Canvas, x: int, y: int, w: int, fraction: float, fg: int = V_BAR) -> None:
    """Bar ``w`` cells wide. The filled part uses the theme's ``bar`` role (``V_BAR``; C_GREEN, the "fine" colour,
    means the same), the empty part ``bar_empty``; red/yellow/cyan are state or accent colours and stay."""
    if fg == C_GREEN:
        fg = V_BAR
    if w <= 0:
        return
    f = 0.0 if fraction != fraction else min(1.0, max(0.0, fraction))
    filled = int(round(f * w))
    full = canvas.glyphs.shades[-1]
    empty = canvas.glyphs.shades[1] if len(canvas.glyphs.shades) > 1 else "."
    for i in range(w):
        canvas.put(x + i, y, full if i < filled else empty, fg if i < filled else V_BAR_EMPTY)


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

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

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

    def preferred_size(self, view: SourceView, cols: int) -> tuple[int, int]:
        """Issue #280: a header line and one line per problem (at most ``max``); the longest title and detail wide."""
        items = sorted(view.problems, key=lambda i: (-int(i.severity), i.title))  # the rows render() shows
        items = items[: self.max] if self.max else items
        if not items:
            return 24, 4
        w = max(len(i.title) + min(len(i.detail), 40) for i in items) + 20
        return min(max(w, 32), max(cols, 32)), len(items) + 3


# ---- number formatting, thresholds, meters and tiles (used by promql and http_json) --------------------------------


def fmt_num(v: float, unit: str = "") -> str:
    """A number for a table cell: no trailing zeros, k/M/G for large unit-less values and bytes."""
    if v != v:
        return "NaN"
    if v in (float("inf"), float("-inf")):
        return "+Inf" if v > 0 else "-Inf"
    a = abs(v)
    if unit in ("", "B") and a >= 1000:
        for div, suf in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k")):
            if a >= div:
                n = f"{v / div:.1f}".rstrip("0").rstrip(".") + suf
                return n + (" B" if unit == "B" else "")
    n = f"{v:.2f}".rstrip("0").rstrip(".") if a < 1e6 else f"{v:.3g}"
    if n in ("-0", ""):
        n = "0"
    if not unit:
        return n
    return n + unit if unit == "%" else f"{n} {unit}"


def threshold_severity(value: float, warn: float | None, crit: float | None, direction: str = "above") -> Severity:
    """``above``: value >= threshold is bad; ``below``: value <= threshold is bad. crit wins over warn."""
    def hit(t: float | None) -> bool:
        return t is not None and (value >= t if direction != "below" else value <= t)
    if hit(crit):
        return Severity.CRIT
    if hit(warn):
        return Severity.WARN
    return Severity.OK


def meter_row(canvas: Canvas, y: int, name: str, fraction: float, text: str, fg: int, name_w: int,
              val_w: int = 0) -> None:
    """``name  ████░░░░  value`` on one row; the bar takes what the name and value leave."""
    if y < 0 or y >= canvas.h or canvas.w <= 0:
        return
    name_w = max(0, min(name_w, canvas.w // 2))
    canvas.text_ellipsis(0, y, name, name_w, C_WHITE)
    vw = min(max(len(text), val_w), max(0, canvas.w - name_w - 4))
    bw = canvas.w - name_w - vw - 2 - (1 if vw else 0)
    x = name_w + 1
    if bw >= 3:
        bar(canvas, x, y, bw, fraction, fg)
        x += bw + 1
    if vw:
        canvas.text_ellipsis(max(x, canvas.w - vw), y, text.rjust(vw), vw, fg, bold=fg in (C_RED, C_YELLOW))


@dataclass(frozen=True)
class Tile:
    label: str
    value: str
    fg: int = C_GREEN
    note: str = ""


def draw_tiles(canvas: Canvas, tiles: Sequence[Tile], tile_w: int = 18) -> None:
    """KPI blocks: label (dim), value (bright, coloured by threshold), note (dim); three rows each."""
    if canvas.w <= 0 or canvas.h <= 0 or not tiles:
        return
    cols = max(1, canvas.w // tile_w)
    w = canvas.w // cols
    rows_fit = max(1, canvas.h // 3)
    shown = tiles[: cols * rows_fit]
    for n, t in enumerate(shown):
        x, y = (n % cols) * w, (n // cols) * 3
        iw = max(1, w - 1)
        canvas.text_ellipsis(x, y, t.label, iw, C_DIM)
        if y + 1 < canvas.h:
            canvas.text_ellipsis(x, y + 1, t.value, iw, t.fg, bold=True)
        if y + 2 < canvas.h and t.note:
            canvas.text_ellipsis(x, y + 2, t.note, iw, C_DIM)
    hidden = len(tiles) - len(shown)
    if hidden > 0 and canvas.h > 0:
        canvas.text_ellipsis(max(0, canvas.w - 8), canvas.h - 1, f"+{hidden}", 8, C_DIM)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001  (unknown or missing zone data: UTC)
        return ZoneInfo("UTC")


def parse_iso(text: Any) -> datetime | None:
    """An ISO 8601 timestamp as an aware datetime (no offset = UTC), or None."""
    try:
        dt = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=ZoneInfo("UTC"))


def local_dt(text: Any, tz: str) -> datetime | None:
    dt = parse_iso(text)
    return dt.astimezone(zone(tz)) if dt else None


def fmt_stamp(text: Any, now: float, tz: str) -> str:
    """A timestamp for a person: ``in 3h`` / ``5 min ago`` when within 6 hours, ``HH:MM`` later today (in ``tz``),
    ``Dec 18 07:31`` otherwise. Text that is not a timestamp comes back unchanged."""
    dt = local_dt(text, tz)
    if dt is None:
        return str(text)
    delta = dt.timestamp() - now
    a = abs(delta)
    if a < 60:
        return "now"
    if a < 6 * 3600:
        n = f"{int(a // 60)} min" if a < 3600 else f"{int(a // 3600)}h"
        return f"in {n}" if delta > 0 else f"{n} ago"
    today = datetime.fromtimestamp(now, zone(tz)).date()
    return dt.strftime("%H:%M") if dt.date() == today else dt.strftime("%b %d %H:%M")


@dataclass(frozen=True)
class KpiTile:
    """One tile of ``draw_tile_grid``: label, value (``number`` + ``unit`` when numeric), colour, history."""

    label: str
    value: str
    fg: int = C_WHITE
    number: str = ""  # the numeric part of the value (drawn in big digits when the tile is tall enough)
    unit: str = ""
    series: Sequence[float] = field(default_factory=tuple)
    min_span: float | None = None
    dim: bool = False
    note: str = ""  # a dim last line, in a tile four rows tall or more


def shorten_labels(names: Sequence[str]) -> list[str]:
    """Drop the words every name starts with (a station serial, a room): 'ST-0001 Wind', 'ST-0001 Rain' -> 'Wind',
    'Rain'. Only with two or more names, whole words, and never down to nothing."""
    if len(names) < 2:
        return list(names)
    words = [n.split(" ") for n in names]
    k = 0
    while all(len(w) > k + 1 for w in words) and len({w[k] for w in words}) == 1:
        k += 1
    out = [" ".join(w[k:]) for w in words]
    return out if k and len(set(out)) == len(out) else list(names)  # never leave two names the same


def _tile_layout(n: int, w: int, h: int, min_w: int, max_h: int) -> tuple[int, int, int] | None:
    """(columns, tile height, row stride) that fits all ``n`` tiles in ``w`` x ``h`` with the biggest tiles (a tile
    is scored by the smaller of its width / 3 and its height: a value is about three times wider than tall), or
    None when even 3-row tiles do not fit."""
    best: tuple[float, int, int, int, int] | None = None
    max_cols = max(1, min(n, w // max(1, min(min_w, w))))
    for cols in range(1, max_cols + 1):
        rows = -(-n // cols)
        if rows * 4 - 1 > h:
            continue
        th = max(3, min(max_h, (h + 1) // rows - 1))
        score = (min((w // cols) / 3, th), -(rows * cols - n), cols)
        if best is None or score > best[:3]:
            best = (*score, cols, th)  # type: ignore[assignment]
    if best is None:
        return None
    cols, th = best[3], best[4]
    rows = -(-n // cols)
    return cols, th, max(th + 1, (h + 1) // rows)  # leftover height spreads the rows over the box


def draw_tile_grid(canvas: Canvas, tiles: Sequence[KpiTile], *, min_w: int = 22, size: str = "auto",
                   max_h: int = 16, gap: int = 1) -> None:
    """KPI tiles filling the box: the number of columns (each at least ``min_w`` wide, the width shared) that gives
    the biggest tiles; rows grow to fill the height (at most ``max_h``, the rest is spread between the rows). A tile
    five rows tall or more (``size: big``: four) draws its number in big digits, one size for every tile, with the
    label above and the history below; ``size: small`` never does. Tiles that do not fit become ``+N more``.
    ``gap``: blank columns between two tiles (big digits that fill a tile otherwise touch the next tile's)."""
    if canvas.w <= 0 or canvas.h <= 0 or not tiles:
        return
    shown = list(tiles)
    lay = _tile_layout(len(tiles), canvas.w, canvas.h, min_w, max_h)
    if lay is not None:
        cols, th, stride = lay
    else:
        cols = max(1, min(len(tiles), canvas.w // max(1, min(min_w, canvas.w))))
        th = 3 if canvas.h >= 3 else 1
        stride = th + (1 if th > 1 else 0)
        fit = max(1, (canvas.h + 1) // stride)
        if len(tiles) > cols * fit:
            fit = max(1, canvas.h // stride)  # the last line is for "+N more"
        shown = shown[: cols * fit]
    tw = canvas.w // cols
    inner_w = max(1, tw - max(1, min(gap, tw // 4)))
    # one digit size for all tiles (the smallest that every tile's number fits), so the grid reads evenly
    cap = 0
    if size != "small" and th >= (4 if size == "big" else 5):
        for t in shown:
            if t.number and not t.dim:
                avail_h = th - 1 - (1 if len(t.series) >= SPARK_MIN_POINTS and th >= 6 else 0)
                sc, _ = fit_best(t.number, inner_w - (len(t.unit) + 1 if t.unit else 0), avail_h, canvas.glyphs)
                if sc:
                    cap = sc if not cap else min(cap, sc)
    for i, t in enumerate(shown):
        cx, cy = (i % cols) * tw, (i // cols) * stride
        if cy + th > canvas.h:
            break
        _draw_kpi(canvas.sub(cx, cy, inner_w, th), t, cap)
    hidden = len(tiles) - len(shown)
    if hidden > 0:
        canvas.text_ellipsis(max(0, canvas.w - 12), canvas.h - 1, f"+{hidden} more".rjust(12), 12, C_DIM)


def draw_big(canvas: Canvas, x: int, y: int, text: str, fg: int, w: int, h: int,
             max_scale: int = 32) -> tuple[int, int] | None:
    """``text`` in the biggest digits (at most ``max_scale``) that fit ``w`` x ``h`` cells (filled blocks on every
    console font that has the full block, lines in ASCII), top-left at (x, y); (width, height) drawn, or None when
    none fit."""
    sc, style = fit_best(text, w, h, canvas.glyphs, max_scale)
    if not sc:
        return None
    bw, bh = big_size(text, canvas.glyphs, sc, style)
    big_number(canvas, x, y, text, fg, sc, style=style)
    return bw, bh


def _draw_kpi(t: Canvas, k: KpiTile, scale: int) -> None:
    """One tile; ``scale`` > 0: the number in big digits at most that size (else as text)."""
    t.text_ellipsis(0, 0, k.label, t.w, C_DIM if k.dim else C_GREY)
    if t.h < 2:
        return
    has_spark = len(k.series) >= SPARK_MIN_POINTS
    if k.note and t.h >= 4:  # the last row; the rest of the tile is drawn above it
        t.text_ellipsis(0, t.h - 1, k.note, t.w, C_DIM)
        t = t.sub(0, 0, t.w, t.h - 1)
    if scale and k.number and not k.dim:
        spark_row = has_spark and t.h >= 6
        avail_h = t.h - 1 - (1 if spark_row else 0)
        unit_w = len(k.unit) + 1 if k.unit else 0
        drawn = draw_big(t, 0, 1, k.number, k.fg, t.w - unit_w, avail_h, scale)
        if drawn:
            bw, bh = drawn
            if k.unit and bw + unit_w <= t.w:
                t.text_ellipsis(bw + 1, bh, k.unit, t.w - bw - 1, C_GREY)
            if spark_row:
                spark(t, 0, t.h - 1, t.w, k.series, unit=k.unit, min_span=k.min_span)
            return
    t.text_ellipsis(0, 1, k.value, t.w, C_DIM if k.dim else k.fg, bold=not k.dim)
    if t.h >= 3 and has_spark and not k.dim:
        spark(t, 0, 2, t.w, k.series, unit=k.unit, min_span=k.min_span)


def parse_options(text: str, allowed: Mapping[str, Any], where: str) -> dict[str, Any]:
    """``key=value key="a value" ...`` -> dict. ``allowed`` maps a key to ``float``, ``int``, ``str``, ``list``
    (comma separated) or a tuple of allowed words. Errors name ``where`` (a line number), never a value."""
    import shlex

    try:
        parts = shlex.split(text)
    except ValueError:
        raise ValueError(f"{where}: unbalanced quotes in the options") from None
    out: dict[str, Any] = {}
    for p in parts:
        k, eq, v = p.partition("=")
        if not eq or k not in allowed:
            raise ValueError(f"{where}: unknown option {k[:30]!r} (known: {', '.join(sorted(allowed))})")
        kind = allowed[k]
        try:
            if kind is float:
                out[k] = float(v)
            elif kind is int:
                out[k] = int(v)
            elif kind is list:
                out[k] = [x.strip() for x in v.split(",") if x.strip()]
            elif isinstance(kind, tuple):
                if v not in kind:
                    raise ValueError
                out[k] = v
            else:
                out[k] = v
        except ValueError:
            raise ValueError(f"{where}: option {k} needs {'one of ' + '/'.join(kind) if isinstance(kind, tuple) else getattr(kind, '__name__', 'a value')}") from None
    return out


async def read_capped(response: Any, limit: int, what: str = "the answer") -> bytes:
    """The whole body of an aiohttp response, refused (``ValueError``) when it is larger than ``limit`` bytes.
    (``content.read(n)`` returns what has arrived so far, not ``n`` bytes: a large answer would be cut.)"""
    buf = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        buf += chunk
        if len(buf) > limit:
            raise ValueError(f"{what} is too large (over {limit // (1024 * 1024)} MiB)")
    return bytes(buf)


# page editor sizes in characters (docs/plugins.md, size_hints)
ProblemsWidget.size_hints = SizeHints((32, 8), (100, 24), None, "both")


# ---- positions: "lat,lon" or a Maidenhead grid square -------------------------------------------------------------

EARTH_KM = 6371.0
# field (A-R), square (0-9), subsquare (A-X), extended square (0-9): 4, 6 or 8 characters in any case
_LOCATOR = re.compile(r"[A-Ra-r]{2}[0-9]{2}(?:[A-Xa-x]{2}(?:[0-9]{2})?)?")
_STEPS = (18, 10, 24, 10)  # how many cells each pair of characters divides the one before into
_CELLS = math.prod(_STEPS)  # cells around the globe (and pole to pole) at 8 characters
_FORMS = "'lat,lon' in decimal degrees or a grid square (locator) of 4, 6 or 8 characters"


class LocationError(ValueError):
    """The location secret is malformed: a configuration error that fails the source (never a grey row).
    The message never quotes the value."""


def locator_to_position(locator: str) -> tuple[float, float]:
    """``(lat, lon)`` of the centre of a Maidenhead square of 4, 6 or 8 characters."""
    text = locator.strip()
    if not _LOCATOR.fullmatch(text):
        raise LocationError("not a grid square (locator) of 4, 6 or 8 characters")
    lat = lon = 0.0
    size = 1.0  # of the current cell, as a part of the whole range
    for i in range(len(text) // 2):
        size /= _STEPS[i]
        x, y = (int(c) if i % 2 else ord(c.upper()) - ord("A") for c in text[2 * i:2 * i + 2])
        lon += x * size
        lat += y * size
    return (lat + size / 2) * 180 - 90, (lon + size / 2) * 360 - 180


def position_to_locator(lat: float, lon: float, length: int = 6) -> str:
    """The Maidenhead square of 4, 6 or 8 characters that holds a position (``JJ00aa`` style). A square owns its
    south and west edges; the north pole and 180 degrees east fall in the last row and column."""
    if length not in (4, 6, 8):
        raise ValueError("a locator has 4, 6 or 8 characters")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("the position is outside -90..90, -180..180")
    # round before cutting: a float just below an edge (5 degrees east gave 22199.999...) belongs to the next square
    x = min(int(round((lon + 180) / 360 * _CELLS, 6)), _CELLS - 1)
    y = min(int(round((lat + 90) / 180 * _CELLS, 6)), _CELLS - 1)
    out, cell = "", _CELLS
    for i in range(length // 2):
        cell //= _STEPS[i]
        for n in (x // cell % _STEPS[i], y // cell % _STEPS[i]):
            out += str(n) if i % 2 else chr(ord("A" if i == 0 else "a") + n)
    return out


def parse_position(text: str, *, altitude: bool = False, min_chars: int = 4) -> tuple[float, float, float | None]:
    """``(lat, lon, altitude_m or None)`` from ``"lat,lon"`` or a locator (the centre of its square); with
    ``altitude`` either may be followed by ``,metres``. ``min_chars`` refuses locators too coarse for the source.
    Raises ``LocationError``, which never quotes the value."""
    form = _FORMS + (", optionally followed by ',altitude_m'" if altitude else "")
    parts = [x.strip() for x in text.strip().split(",")]
    square = bool(_LOCATOR.fullmatch(parts[0]))
    if square and len(parts[0]) < min_chars:
        raise LocationError(f"the location secret is a {len(parts[0])} character grid square: this source needs "
                            f"{min_chars} or more characters, or 'lat,lon'")
    head = 1 if square else 2  # parts that make up the position
    try:
        if len(parts) - head not in ((0, 1) if altitude else (0,)):
            raise ValueError
        nums = [float(x) for x in parts[1 if square else 0:]]
    except ValueError:
        raise LocationError(f"the location secret must be {form}") from None
    lat, lon = locator_to_position(parts[0]) if square else (nums[0], nums[1])
    alt = nums[-1] if len(parts) > head else None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (alt is not None and not math.isfinite(alt)):
        raise LocationError("the location secret is outside -90..90, -180..180")
    return lat, lon, alt


def parse_location(text: str, *, min_chars: int = 4) -> tuple[float, float]:
    """``(lat, lon)`` from ``"lat,lon"`` or a locator. The message never quotes the value."""
    lat, lon, _ = parse_position(text, min_chars=min_chars)
    return lat, lon


def distance_bearing(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """Great-circle ``(km, initial bearing in degrees from north)`` from the first position to the second."""
    p1, p2, dl = math.radians(lat0), math.radians(lat), math.radians(lon - lon0)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return km, math.degrees(math.atan2(y, x)) % 360


def locator_distance_bearing(here: str, there: str) -> tuple[float, float]:
    """``distance_bearing`` between the centres of two locators (the short path)."""
    return distance_bearing(*locator_to_position(here), *locator_to_position(there))


@contextmanager
def private_url(what: str) -> Iterator[None]:
    """Around a request whose URL holds something private (a place, a password, a session id). The text of aiohttp's
    response, URL and connection timeout errors (a redirect loop, a bad redirect target) quotes the URL with its query,
    and the scheduler only redacts a secret's own value, not its parts or every encoding of it. They become a
    ``ConnectionError`` that names only the error type."""
    try:
        yield
    except (aiohttp.ClientResponseError, aiohttp.InvalidURL, aiohttp.ConnectionTimeoutError) as e:
        raise ConnectionError(f"{what} request failed ({type(e).__name__})") from None


# ---- polite fetching of a public service (#807; for keyless feeds with a usage policy) ----------------------------

PROJECT_USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
"""The project's name and repository: never anything about the installation or its owner."""


class PoliteError(ConnectionError):
    """A polite fetch that got no usable answer; ``status`` is the HTTP status, 0 when no request was sent."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class PoliteFetch:
    """GET for a public service that asks its clients to behave. Keep one per plugin instance.

    - ``User-Agent`` is ``PROJECT_USER_AGENT``; a caller's headers cannot replace it.
    - ``Cache-Control: max-age`` is honoured (the saved body is returned without a request), and a saved ``ETag`` or
      ``Last-Modified`` is sent back, so an unchanged answer costs a 304.
    - At most ``per_hour`` requests in any hour; over that ``get`` raises without sending.
    - After 403, 429 or 5xx nothing is sent for 1, 2, 4 ... minutes (at most an hour), or longer when the answer's
      ``Retry-After`` says so.
    """

    def __init__(self, *, per_hour: int = 30, max_bytes: int = 4_000_000, entries: int = 8,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.per_hour, self.max_bytes, self.entries, self._clock = per_hour, max_bytes, entries, clock
        self._sent: deque[float] = deque()
        self._cache: dict[str, tuple[bytes, str, str, float]] = {}     # url -> body, etag, last-modified, fresh until
        self._failures = 0
        self._wait_until = 0.0
        self._refused = 0           # the status that started the wait

    def _allow(self, now: float, what: str) -> None:
        """Raise (nothing is sent) during a back-off or over the hourly limit."""
        if now < self._wait_until:
            raise PoliteError(f"{what} answered {self._refused}: waiting {int(self._wait_until - now) + 1} s before "
                              "asking again")
        while self._sent and now - self._sent[0] >= 3600:
            self._sent.popleft()
        if len(self._sent) >= self.per_hour:
            raise PoliteError(f"{what}: {self.per_hour} requests in the last hour, not asking again yet")

    def _refuse(self, r: Any, now: float, what: str) -> None:
        if r.status in (403, 429) or r.status >= 500:
            self._failures += 1
            wait = min(3600.0, 60.0 * 2 ** min(6, self._failures - 1))
            asked = r.headers.get("Retry-After", "").strip()
            if asked.isdigit():
                wait = max(wait, min(86400.0, float(asked)))
            self._wait_until, self._refused = now + wait, r.status
        raise PoliteError(f"{what} answered {r.status}", r.status)

    async def post(self, session: Any, url: str, *, headers: Mapping[str, str] | None = None,
                   what: str = "the service", data: Any = None, json: Any = None) -> bytes:
        """A POST that only reads (an OAuth token, a query too large for a URL): the same limits and back-off as
        ``get``, nothing cached, no redirect followed."""
        now = self._clock()
        self._allow(now, what)
        self._sent.append(now)
        sent = {**(headers or {}), "User-Agent": PROJECT_USER_AGENT}
        async with session.post(url, headers=sent, data=data, json=json, allow_redirects=False) as r:
            if r.status != 200:
                self._refuse(r, now, what)
            body = await read_capped(r, self.max_bytes, what)
        self._failures, self._wait_until = 0, 0.0
        return body

    async def get(self, session: Any, url: str, *, headers: Mapping[str, str] | None = None,
                  what: str = "the service", redirects: bool = True) -> bytes:
        """``redirects`` off: a redirect is an error, for a request whose headers hold a secret."""
        now = self._clock()
        hit = self._cache.get(url)
        if hit is not None and now < hit[3]:
            return hit[0]
        self._allow(now, what)
        sent = {**(headers or {}), "User-Agent": PROJECT_USER_AGENT}
        if hit is not None and hit[1]:
            sent["If-None-Match"] = hit[1]
        if hit is not None and hit[2]:
            sent["If-Modified-Since"] = hit[2]
        self._sent.append(now)
        async with session.get(url, headers=sent, **({} if redirects else {"allow_redirects": False})) as r:
            if r.status == 304 and hit is not None:
                body, etag, modified = hit[0], hit[1], hit[2]
            elif r.status == 200:
                body = await read_capped(r, self.max_bytes, what)
                etag, modified = r.headers.get("ETag", ""), r.headers.get("Last-Modified", "")
            else:
                self._refuse(r, now, what)
            control = r.headers.get("Cache-Control", "").lower()
        self._failures, self._wait_until = 0, 0.0
        age = re.search(r"(?<![-\w])max-age=(\d{1,9})", control)
        fresh = now + (int(age.group(1)) if age and "no-cache" not in control else 0)
        self._cache.pop(url, None)
        if "no-store" not in control:
            self._cache[url] = (body, etag, modified, fresh)
            while len(self._cache) > self.entries:
                del self._cache[next(iter(self._cache))]
        return body
