"""Shared palette and drawing primitives for layout and plugin widgets.

Public helpers (all draw into a ``Canvas``, coordinates local, never raise on
tiny canvases):

- ``table(canvas, columns, rows, ...)`` -> number of lines drawn
- ``kv(canvas, pairs, ...)`` -> number of lines drawn
- ``bar(canvas, x, y, w, fraction, fg, bg)``
- ``spark(canvas, x, y, w, values, fg)`` and ``SparkBuffer`` (ring buffer)
- ``border_style(state, phase)`` / ``box_state(problems, store)``
- ``draw_problems``, ``draw_header``, ``draw_footer``, ``fmt_age``
"""

from __future__ import annotations

import enum
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

from ttywall.core.problemgroups import ProblemGroup, group_problems
from ttywall.core.severity import Severity
from ttywall.core.state import Problem, Store, SourceState, SourceView
from ttywall.render.cells import Canvas, sanitize
from ttywall.render.info import HeaderInfo
from ttywall.render.term import (V_ACKED, V_BAR, V_BAR_EMPTY, V_FLASH_A, V_FLASH_A_BG, V_FLASH_B, V_FLASH_B_BG,
                                 V_SPARK)

# ---- palette names (ANSI 0-15) -------------------------------------------------
C_BLACK = 0
C_DARKRED = 1
C_GREEN = 2
C_BROWN = 3
C_BLUE = 4
C_MAGENTA = 5
C_CYAN = 6
C_GREY = 7
C_DIM = 8
C_RED = 9
C_LIGHTGREEN = 10
C_AMBER = 11
C_LIGHTBLUE = 12
C_WHITE = 15
C_TEXT = C_GREY

SEV_WORD = {
    Severity.CRIT: "CRIT",
    Severity.UNKNOWN: "UNKN",
    Severity.WARN: "WARN",
    Severity.INFO: "INFO",
    Severity.OK: "OK",
}
SEV_COLOR = {
    Severity.CRIT: C_RED,
    Severity.UNKNOWN: C_AMBER,
    Severity.WARN: C_AMBER,
    Severity.INFO: C_LIGHTBLUE,
    Severity.OK: C_GREEN,
}


def fmt_age(seconds: float | None) -> str:
    """Compact age: 5s, 12m, 3h, 2d."""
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


def fmt_long_age(seconds: float) -> str:
    s = max(0, int(seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, sec = divmod(rem, 60)
    if d:
        return f"{d}d {h:02d}:{m:02d}"
    return f"{h:02d}:{m:02d}:{sec:02d}"


# ---- box state and border style -----------------------------------------------


class BoxState(enum.Enum):
    CALM = "calm"
    WARN = "warn"
    CRIT_FLASH = "crit_flash"
    ACKED = "acked"
    STALE = "stale"


@dataclass(frozen=True)
class BorderStyle:
    style: str  # single | double | dotted
    fg: int
    bg: int
    bold: bool
    # corners + title colours (fg, bg, bold); None = same as the border.
    # Flashing alternates only the accent (bandwidth budget, section 2.4).
    accent: tuple[int, int, bool] | None = None
    state: BoxState = field(default=BoxState.CALM, compare=False)  # what the border shows (per-box appearance, #92)


def flash_colors(phase: int) -> tuple[int, int, bool]:
    """(fg, bg, bold) of flashing cells: phase A inverted red, phase B red."""
    if phase % 2 == 0:
        return V_FLASH_A, V_FLASH_A_BG, True
    return V_FLASH_B, V_FLASH_B_BG, True


def box_state(problems: Sequence[Problem], store: Store) -> BoxState:
    """State of one box from the open problems of its source."""
    if not problems:
        return BoxState.CALM
    if any(store.is_flashing(p) for p in problems):
        return BoxState.CRIT_FLASH
    unacked = [p for p in problems if not p.acked]
    if any(p.synthetic for p in unacked):
        return BoxState.STALE  # stale / failed / auth-failed source
    if any(p.severity >= Severity.WARN and p.severity is not Severity.UNKNOWN for p in unacked):
        return BoxState.WARN
    if unacked:
        return BoxState.STALE  # unknown values
    return BoxState.ACKED


def border_style(state: BoxState, phase: int) -> BorderStyle:
    if state is BoxState.CRIT_FLASH:
        # steady bright red double border; corners and titles flash
        return BorderStyle("double", C_RED, C_BLACK, True, flash_colors(phase), state)
    if state is BoxState.WARN:
        return BorderStyle("single", C_AMBER, C_BLACK, False, None, state)
    if state is BoxState.ACKED:
        return BorderStyle("single", V_ACKED, C_BLACK, False, None, state)
    if state is BoxState.STALE:
        return BorderStyle("dotted", C_DIM, C_BLACK, False, None, state)
    return BorderStyle("single", C_DIM, C_BLACK, False)


# ---- text cells ---------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    """A table/kv value with its own colour."""

    text: str
    fg: int | None = None
    bold: bool = False


def _txt(v: "str | Cell") -> str:
    return v.text if isinstance(v, Cell) else str(v)


@dataclass(frozen=True)
class Column:
    """Table column. Higher ``priority`` survives longer when narrow; ties drop
    the rightmost first. ``min_width`` is the width below which the column is
    dropped rather than truncated; ``max_width`` caps its natural width."""

    title: str
    min_width: int = 4
    priority: int = 5
    align: str = "l"  # l | r
    max_width: int | None = None


def _align(s: str, w: int, align: str) -> str:
    return s.rjust(w) if align == "r" else s.ljust(w)


def plan_columns(
    columns: Sequence[Column], rows: Sequence[Sequence["str | Cell"]], width: int, gap: int = 2
) -> list[tuple[int, int]]:
    """Choose which columns fit and their widths: [(column index, width)]."""
    keep = list(range(len(columns)))

    def need(idx: Sequence[int]) -> int:
        return sum(columns[i].min_width for i in idx) + gap * max(0, len(idx) - 1)

    while len(keep) > 1 and need(keep) > width:
        drop = min(keep, key=lambda i: (columns[i].priority, -i))
        keep.remove(drop)
    nat = {}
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


def _auto_keys(rows: Sequence[Sequence["str | Cell"]]) -> list[str]:
    """Row keys for a table whose widget gave none: the first cell's text, made unique."""
    seen: dict[str, int] = {}
    out = []
    for r in rows:
        base = "r:" + (_txt(r[0]) if r else "")
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.append(base if n == 0 else f"{base}#{n}")
    return out


def table(
    canvas: Canvas,
    columns: Sequence[Column],
    rows: Sequence[Sequence["str | Cell"]],
    *,
    header: bool = True,
    fg: int = C_TEXT,
    header_fg: int = C_DIM,
    gap: int = 2,
    more_label: str = "+{n} more",
    keys: Sequence[str] | None = None,
    ncols: int = 1,
) -> int:
    """Draw a table; drops low-priority columns when narrow. Returns lines used.
    ``ncols`` > 1 lays the rows out as that many side-by-side lists (filled top to bottom, then the next list).

    Keyboard support (17.8): every drawn row is announced with ``canvas.row(y, key)`` (``keys`` = one item key per
    row, else derived from the first cell), and the table starts at ``canvas.scroll`` when the keyboard has
    scrolled the box."""
    if canvas.w <= 0 or canvas.h <= 0 or not columns:
        return 0
    ncols = max(1, ncols)
    lgap = 3  # between side-by-side lists
    lw = (canvas.w - lgap * (ncols - 1)) // ncols
    plan = plan_columns(columns, rows, lw, gap)
    y = 0
    if header and canvas.h > 1:
        for c in range(ncols):
            x = c * (lw + lgap)
            for i, w in plan:
                canvas.text_ellipsis(x, 0, _align(columns[i].title, w, columns[i].align), w, header_fg, bold=True)
                x += w + gap
        y = 1
    room = canvas.h - y
    off = min(max(0, canvas.scroll), max(0, len(rows) - 1))
    avail = rows[off:]
    reserve = 1 if room >= 2 and (off > 0 or len(avail) > room * ncols) else 0
    per = max(0, room - reserve)
    shown = avail[: per * ncols]
    overflow = len(avail) - len(shown) if reserve else 0
    if canvas.marker is not None:
        row_keys = list(keys) if keys is not None and len(keys) == len(rows) else _auto_keys(rows)
        canvas.marker.keys, canvas.marker.first, canvas.marker.explicit = row_keys, off, True
    for n, r in enumerate(shown):
        x = x0 = (n // per) * (lw + lgap) if per else 0
        ry = y + (n % per if per else 0)
        for i, w in plan:
            cell = r[i] if i < len(r) else ""
            text = _txt(cell)
            cfg = fg
            bold = False
            if isinstance(cell, Cell):
                cfg = fg if cell.fg is None else cell.fg
                bold = cell.bold
            if len(text) > w:
                text = text[: max(0, w - 1)] + canvas.glyphs.ellipsis
            canvas.text(x, ry, _align(text, w, columns[i].align), cfg, bold=bold, max_w=w)
            x += w + gap
        if canvas.marker is not None:  # the selection covers this row's list only, not the one beside it
            (canvas.sub(x0, 0, lw, canvas.h) if ncols > 1 else canvas).row(ry, canvas.marker.keys[off + n])
    y += per if ncols > 1 and len(shown) > per else min(len(shown), per)
    if reserve and y < canvas.h:
        note = more_label.format(n=overflow) if overflow else ""
        if off > 0:
            note = (note + "  " if note else "") + f"{off} above"
        canvas.text_ellipsis(0, y, note, canvas.w, C_DIM)
        y += 1
    return y


def kv(
    canvas: Canvas,
    pairs: Sequence[tuple[str, "str | Cell"]],
    *,
    key_width: int | None = None,
    key_fg: int = C_DIM,
    fg: int = C_TEXT,
    gap: int = 2,
) -> int:
    """Draw ``key  value`` lines. Returns lines used."""
    if canvas.w <= 0 or canvas.h <= 0:
        return 0
    kw = key_width if key_width is not None else max((len(k) for k, _ in pairs), default=0)
    kw = min(kw, max(1, canvas.w // 2))
    n = 0
    for k, v in pairs[: canvas.h]:
        canvas.text_ellipsis(0, n, k, kw, key_fg)
        vx = kw + gap
        cfg, bold = fg, False
        if isinstance(v, Cell):
            cfg = fg if v.fg is None else v.fg
            bold = v.bold
        if vx < canvas.w:
            canvas.text_ellipsis(vx, n, _txt(v), canvas.w - vx, cfg, bold=bold)
        n += 1
    return n


def bar(canvas: Canvas, x: int, y: int, w: int, fraction: float, fg: int = V_BAR, bg: int = C_BLACK) -> None:
    """Horizontal bar ``w`` cells wide filled to ``fraction`` (0..1)."""
    if w <= 0:
        return
    f = 0.0 if fraction != fraction else min(1.0, max(0.0, fraction))  # NaN-safe
    filled = int(round(f * w))
    full = canvas.glyphs.shades[-1]
    empty = canvas.glyphs.shades[1] if len(canvas.glyphs.shades) > 1 else "."
    for i in range(w):
        if i < filled:
            canvas.put(x + i, y, full, fg, bg)
        else:
            canvas.put(x + i, y, empty, V_BAR_EMPTY, bg)


class SparkBuffer:
    """Fixed-size ring buffer of samples for ``spark``."""

    def __init__(self, maxlen: int = 30) -> None:
        self._d: deque[float] = deque(maxlen=maxlen)

    def append(self, v: float) -> None:
        self._d.append(float(v))

    def extend(self, vs: Iterable[float]) -> None:
        for v in vs:
            self.append(v)

    def values(self) -> list[float]:
        return list(self._d)

    def __len__(self) -> int:
        return len(self._d)


def spark(canvas: Canvas, x: int, y: int, w: int, values: Sequence[float], fg: int = V_SPARK) -> None:
    """Sparkline of the last ``w`` values scaled to their own min..max, using the
    canvas glyph set's ``spark`` levels (ASCII fallback comes from the profile)."""
    if w <= 0 or not values:
        return
    vals = [v for v in values[-w:]]
    levels = canvas.glyphs.spark
    lo, hi = min(vals), max(vals)
    n = len(levels)
    for i, v in enumerate(vals):
        idx = 0 if hi <= lo else int((v - lo) / (hi - lo) * (n - 1) + 0.5)
        canvas.put(x + i, y, levels[min(n - 1, max(0, idx))], fg)


# ---- group rows (17.7) ---------------------------------------------------------


@dataclass(frozen=True)
class GroupRow:
    """A heading row between the rows of a table: ``▼ name  summary``; the rows under it are indented."""

    name: str
    summary: str = ""
    fg: int = C_DIM  # of the summary


def group_row(canvas: Canvas, y: int, row: GroupRow) -> None:
    """Draw ``row`` across the canvas. The marker is ``v`` where the font may lack ``▼`` (the stock console font)."""
    if y < 0 or y >= canvas.h or canvas.w <= 0:
        return
    head = ("\u25bc " if canvas.glyphs.arrows else "v ") + row.name
    canvas.text_ellipsis(0, y, head, canvas.w, C_CYAN, bold=True)
    x = len(head) + 2
    if row.summary and canvas.w - x >= 4:
        canvas.text_ellipsis(x, y, row.summary, canvas.w - x, row.fg)


# ---- problems box -------------------------------------------------------------

_PROBLEM_COLUMNS = (
    Column("SEV", 4, 10),
    Column("SOURCE", 6, 5, max_width=14),
    Column("OBJECT", 8, 9),
    Column("AGE", 3, 7, "r"),
    Column("DETAIL", 10, 3),
)


PROBLEMS_MIN_LIST_WIDTH = 60  # `columns: 2` needs this much for each list


def draw_problems(
    canvas: Canvas,
    problems: Sequence[Problem],
    now: float,
    resolved: Sequence[tuple[str, str, float]] = (),
    *,
    group: str = "auto",
    columns: int = 1,
) -> int:
    """PROBLEMS list: unacked first, then acked (dim), then resolved
    ``(source, title, resolved_at)`` entries. ``group: auto`` collapses alike problems into one row
    (core/problemgroups.py); ``columns: 2`` draws two lists side by side when the box is wide enough.
    Returns lines used."""
    unacked = group_problems([p for p in problems if not p.acked], group)
    acked = group_problems([p for p in problems if p.acked], group)
    rows: list[list["str | Cell"]] = []
    keys: list[str] = []
    for p in unacked:
        keys.append(p.key)
        if isinstance(p, ProblemGroup):
            first = p.first
            sev, title, since, detail = first.severity, p.label(), p.since, first.detail
        else:
            sev, title, since, detail = p.severity, p.title, p.since, p.detail
        col = SEV_COLOR.get(sev, C_TEXT)
        rows.append(
            [
                Cell(SEV_WORD[sev], col, True),
                (p.first if isinstance(p, ProblemGroup) else p).source_id,
                Cell(title, C_WHITE if sev is Severity.CRIT else None),
                fmt_age(now - since),
                detail,
            ]
        )
    for p in acked:
        keys.append(p.key)
        if isinstance(p, ProblemGroup):
            first = p.first
            sev, title, since, detail = first.severity, p.label(), p.since, first.detail
        else:
            first = p
            sev, title, since, detail = p.severity, p.title, p.since, p.detail
        rows.append(
            [
                Cell(SEV_WORD[sev].lower(), C_DIM),
                Cell(first.source_id, C_DIM),
                Cell(title, C_DIM),
                Cell(fmt_age(now - since) + " ack", C_DIM),
                Cell(detail, C_DIM),
            ]
        )
    for src, title, at in resolved:
        keys.append(f"resolved:{src}:{title}")
        rows.append([Cell("ok", C_GREEN), Cell(src, C_DIM), Cell(title, C_DIM), Cell(fmt_age(now - at), C_DIM), Cell("resolved", C_DIM)])
    if not rows:
        canvas.text_ellipsis(0, 0, "all clear", canvas.w, C_GREEN, bold=True)
        return 1
    cols = list(_PROBLEM_COLUMNS)
    # AGE column wide enough for the " ack" suffix when something is acked
    if acked:
        cols[3] = Column("AGE", 7, 7, "r")
    # a second list only when the first is full: a short list keeps the whole width
    ncols = 2 if columns == 2 and canvas.w >= 2 * PROBLEMS_MIN_LIST_WIDTH + 3 and len(rows) > canvas.h - 1 else 1
    return table(canvas, cols, rows, keys=keys, ncols=ncols)


# ---- header / footer ----------------------------------------------------------


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def format_clock(now: float, timezone: str, time_format: str = "24h") -> tuple[str, str]:
    """(date, time) strings in ``timezone``: 'Wed 2026-12-16', '14:32:07' (``12h``: '2:32:07 PM', no locale)."""
    from datetime import datetime

    dt = datetime.fromtimestamp(now, _tz(timezone))
    if time_format == "12h":
        return dt.strftime("%a %Y-%m-%d"), f"{dt.hour % 12 or 12}{dt.strftime(':%M:%S')} {'AM' if dt.hour < 12 else 'PM'}"
    return dt.strftime("%a %Y-%m-%d"), dt.strftime("%H:%M:%S")


def format_hhmm(epoch: float, timezone: str, time_format: str = "24h") -> str:
    from datetime import datetime

    dt = datetime.fromtimestamp(epoch, _tz(timezone))
    if time_format == "12h":
        return f"{dt.hour % 12 or 12}{dt.strftime(':%M')} {'AM' if dt.hour < 12 else 'PM'}"
    return dt.strftime("%H:%M")


def format_date(epoch: float, timezone: str) -> str:
    """The date as the header shows it: ``Tue 2026-12-22``."""
    from datetime import datetime

    return datetime.fromtimestamp(epoch, _tz(timezone)).strftime("%a %Y-%m-%d")


def _ok_count(store: Store) -> int:
    return sum(1 for sid in store.source_ids() for it in store.view(sid).items if it.severity <= Severity.INFO)


FLASH_MARK = " ALERT "  # footer marker while the screen flashes


def _strip(canvas: Canvas, flash_phase: int | None) -> tuple[int, int, bool]:
    """(fg, bg, bold) for a header/footer strip. The strip itself stays steady
    while flashing (only the counters and a footer marker flash: inverting
    whole rows costs too many bytes per phase at 240 columns)."""
    return C_GREY, C_BLACK, False


SPINNER = "|/-\\"  # ASCII on purpose: the stock console font has no shade blocks (17.7)


def _header_clock_texts(info: HeaderInfo) -> tuple[str, str]:
    """(long, short) header clock text: date + time, and time only; seconds, date and spinner follow the header options."""
    date, clock = format_clock(info.now, info.timezone, info.time_format)
    if not info.header_seconds:
        clock = re.sub(r"(\d+:\d\d):\d\d", r"\1", clock)
    spin = " " + SPINNER[int(info.now) % len(SPINNER)] if info.header_spinner else ""
    return (f"{date}   {clock}{spin}" if info.header_date else f"{clock}{spin}"), f"{clock}{spin}"


def draw_header(
    canvas: Canvas, store: Store, info: HeaderInfo, flash_phase: int | None = None
) -> None:
    """One-row header: name+page left, date/clock where ``info.header_clock`` puts it (centre by default), counters right."""
    w = canvas.w
    fg, bg, bold = _strip(canvas, flash_phase)
    canvas.fill(0, 0, w, 1, " ", fg, bg, bold)
    c = store.counts()
    left = f" TTYWALL  page {info.page_index + 1}/{info.page_count} {info.page_name.upper()}"
    mid, clock = _header_clock_texts(info)
    pos = info.header_clock
    right_full = f"CRIT {c['crit']}   WARN {c['warn']}   UNKNOWN {c['unknown']}   ACKED {c['acked']}   OK {_ok_count(store)} "
    right_mid = f"CRIT {c['crit']}  WARN {c['warn']}  UNK {c['unknown']}  ACK {c['acked']} "
    right_min = f"C{c['crit']} W{c['warn']} U{c['unknown']} A{c['acked']} "
    # pick the richest counters that still leave room for the clock; the
    # clock (with date when there is room) is centred when it fits, else
    # squeezed between page name and counters.
    right, mid_text, mid_x = right_min, "", 0
    for cand in (right_full, right_mid, right_min):
        if pos == "off":
            right = cand
            if w - len(cand) >= len(left) + 2:
                break
            continue
        rx0 = w - len(cand)
        if pos == "right":
            rx0 = w - len(cand) - 2  # the clock sits at the right edge, the counters before it
        for txt in (mid, clock):
            if pos == "left":
                x0 = len(left) + 2
            elif pos == "right":
                x0 = w - len(txt) - 1
                rx0 = x0 - len(cand) - 1
                if rx0 < len(left) + 1:
                    continue
                right, mid_text, mid_x = cand, txt, x0
                break
            else:
                x0 = (w - len(txt)) // 2
                if x0 < len(left) + 2 or x0 + len(txt) + 2 > rx0:
                    x0 = len(left) + 2 + max(0, (rx0 - len(left) - 4 - len(txt)) // 2)
            if pos != "right" and x0 >= len(left) + 2 and x0 + len(txt) + 2 <= rx0:
                right, mid_text, mid_x = cand, txt, x0
                break
        if mid_text:
            break
    rx = w - len(right)
    if pos == "right" and mid_text:
        rx = mid_x - 1 - len(right)
    canvas.text_ellipsis(0, 0, left, max(0, rx - 1), fg, bg, True)
    if mid_text:
        canvas.text(mid_x, 0, mid_text, fg, bg, bold)
    if rx >= 0:
        if flash_phase is None:
            canvas.text(rx, 0, right, C_RED if c["crit"] else C_GREY, bg, bold or bool(c["crit"]))
        else:
            ff, fb, fbold = flash_colors(flash_phase)
            canvas.text(rx, 0, right, ff, fb, fbold)


def hint_key_text(key: str, arrows: bool) -> str:
    """The text of a hint's key name: ``</>`` and ``^v`` become real arrows where the glyph set has them."""
    if arrows:
        return key.replace("</>", "\u2190\u2192").replace("^v", "\u2191\u2193")
    return key


def _hint_runs(hints: Sequence[tuple[str, str, int]], arrows: bool = False) -> list[tuple[str, int, bool]]:
    """Styled runs of a hint bar: the key bright and bold, its label in normal grey, two spaces between hints."""
    runs: list[tuple[str, int, bool]] = []
    for i, (key, label, _rank) in enumerate(hints):
        runs.append(((" " * 2 if i else "") + hint_key_text(key, arrows), C_WHITE, True))
        if label:
            runs.append((" " + label, C_GREY, False))
    return runs


def _runs_len(runs: Sequence[tuple[str, int, bool]]) -> int:
    return sum(len(t) for t, _, _ in runs)


def draw_footer(
    canvas: Canvas, store: Store, info: HeaderInfo, cols: int, rows: int, flash_phase: int | None = None
) -> None:
    """One-row footer: display id/size, connection age, screen/flash/mute, freshness. With a keyboard in use
    (17.8) its right-hand part is the hint bar, or the answer to the last action."""
    w = canvas.w
    fg, bg, bold = _strip(canvas, flash_phase)
    canvas.fill(0, 0, w, 1, " ", fg, bg, bold)
    parts = [f" display {info.display_id} ({cols}x{rows})"]
    if info.connected_since is not None:
        parts.append("connected " + fmt_long_age(info.now - info.connected_since))
    parts.append("screen on" if info.screen_on else "screen OFF")
    if info.hold:
        parts.append(info.hold)
    elif info.rotating:
        parts.append("rotating")
    parts.append("flash on" if store.flashing_enabled else "flash off")
    until = store.muted_until
    if store.is_muted and until:
        parts.append("MUTED until " + format_hhmm(until, info.timezone, info.time_format))
    ids = store.source_ids()
    fresh = sum(1 for s in ids if store.view(s).status.state is SourceState.FRESH)
    parts.append(f"sources {fresh}/{len(ids)} fresh")
    x0 = 0
    if flash_phase is not None and w >= len(FLASH_MARK) + 10:
        ff, fb, fbold = flash_colors(flash_phase)
        x0 = canvas.text(0, 0, FLASH_MARK, ff, fb, fbold)
    if info.message or info.hints:
        _draw_footer_keys(canvas, info, parts, x0, fg, bg, bold)
        return
    text = "   ".join(parts)
    while len(text) > w - x0 - 1 and len(parts) > 2:
        # drop the least important middle part first
        parts.pop(1)
        text = "   ".join(parts)
    canvas.text_ellipsis(x0, 0, text, w - x0, fg, bg, bold)


def _draw_footer_keys(canvas: Canvas, info: HeaderInfo, parts: list[str], x0: int, fg: int, bg: int,
                      bold: bool) -> None:
    """Footer with a hint bar or message on the right (17.8). Hints go first, whole and from the end of their
    priority order, but ``? help`` outlives the footer fields, which yield from the right; the display's name and
    the alert word never yield."""
    w = canvas.w
    hints = sorted(info.hints, key=lambda h: h[2])  # most important first
    keep_hold = info.hold or None

    def left_text(ps: list[str]) -> str:
        return "   ".join(ps)

    def fits(ps: list[str], right_len: int) -> bool:
        return x0 + len(left_text(ps)) + (2 if right_len else 0) + right_len + 1 <= w

    right_runs: list[tuple[str, int, bool]] = []
    if info.message:
        msg = sanitize(info.message)
        room = max(0, w - x0 - len(parts[0]) - 4)
        if len(msg) > room:
            msg = msg[: max(0, room - 1)] + canvas.glyphs.ellipsis if room > 1 else ""
        right_runs = [(msg, C_WHITE, True)] if msg else []
        while not fits(parts, _runs_len(right_runs)) and len(parts) > 1:
            parts.pop()
    else:
        chosen = list(hints)

        def runs() -> list[tuple[str, int, bool]]:
            return _hint_runs(sorted(chosen, key=lambda h: info.hints.index(h)), canvas.glyphs.arrows)

        while not fits(parts, _runs_len(runs())):
            # footer fields yield first, from the right (the name and the hold marker last); then hints, the
            # least important first, ``? help`` the very last
            idx = len(parts) - 1
            if keep_hold and parts[idx] == keep_hold and idx > 1:
                idx -= 1
            if idx >= 1:
                parts.pop(idx)
                continue
            droppable = [h for h in chosen if h[2] > 0]
            if not droppable:
                break
            chosen.remove(max(droppable, key=lambda h: h[2]))
        right_runs = runs()
    canvas.text_ellipsis(x0, 0, left_text(parts), max(0, w - x0), fg, bg, bold)
    x = w - 1 - _runs_len(right_runs)
    if x < x0 + len(left_text(parts)) + 1:
        return
    for text, rfg, rbold in right_runs:
        x += canvas.text(x, 0, text, rfg, bg, rbold)


def state_label(problems: Sequence[Problem], view: SourceView) -> tuple[str, int]:
    """(title-right text, colour) describing a source's state."""
    st = view.status
    if st.state is SourceState.AUTH_FAILED:
        return "AUTH FAILED", C_RED
    if st.state is SourceState.FAILED:
        # the source is unreachable: the box keeps its last data, so say how old it is (1.2 "staleness")
        if st.last_ok is not None and view.now - st.last_ok >= 60:
            return f"FAILED {int((view.now - st.last_ok) // 60)} min", C_RED
        return "FAILED", C_RED
    if st.state is SourceState.STALE:
        if st.last_ok is None:
            return "NO DATA", C_AMBER
        return f"STALE {max(1, int((view.now - st.last_ok) // 60))} min", C_AMBER
    unacked = [p for p in problems if not p.acked]
    if unacked:
        n_crit = sum(1 for p in unacked if p.severity is Severity.CRIT)
        n_unk = sum(1 for p in unacked if p.severity is Severity.UNKNOWN)
        n_warn = len(unacked) - n_crit - n_unk
        if n_crit:
            return f"{n_crit} crit", C_RED
        if n_unk and not n_warn:
            return f"{n_unk} unknown", C_AMBER
        return f"{n_warn + n_unk} warn", C_AMBER
    if problems:
        return "ack", C_RED
    return "ok", C_GREEN
