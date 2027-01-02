"""The core ``value`` widget (issue #158): one number, or a grid of numbers, in big digits readable from across the
room, from any source (a fact, or an item).

Options (``OPTIONS_SCHEMA``, checked like every widget option): ``source``, ``item`` | ``fact``, ``label``, ``unit``,
``digits``, ``format`` (``plain`` | ``compact``), ``min`` / ``max`` (a bar), ``thresholds`` ``{warn, crit,
direction}``, ``size`` (``auto`` | ``small``), ``max_scale``, ``trend``; or ``values: [...]`` for a grid of tiles that
share one digit size. The colour follows the thresholds, else the severity of the item, else white. Missing data
is a big ``--`` in dim, and a value of a stale or failed source keeps its big digits in dim. Text from sources and
from options is sanitised before it reaches the grid.

The optional trend arrow compares the value with the one about ten minutes ago: from the source's own history when it
keeps one (a ``<prefix>/spark`` list fact beside ``<prefix>/value``, as Home Assistant does), else from what this
process saw (samples taken while the page renders; the state store keeps no history), which shows after about a
minute on screen.
"""

from __future__ import annotations

import math
import re
import weakref
from collections import deque
from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, SourceView, Store
from ttywall.render import widgets as W
from ttywall.render.bignum import big_size, fit_best, big_number
from ttywall.render.cells import Canvas, sanitize

MAX_VALUES = 24
NO_VALUE = "--"
TREND_WINDOW = 600.0  # seconds of samples kept
TREND_STEP = 15.0  # at most one sample this often per value
TREND_MIN_SPAN = 60.0  # the oldest sample must be at least this old
TREND_EPS = 0.005  # relative change below which a value counts as steady

_THRESHOLDS = {
    "type": "object", "additionalProperties": False,
    "properties": {"warn": {"type": "number"}, "crit": {"type": "number"},
                   "direction": {"enum": ["above", "below"]}},
}
_COMMON = {
    "source": {"type": "string", "maxLength": 64},
    "item": {"type": "string", "maxLength": 200},
    "fact": {"type": "string", "maxLength": 200},
    "label": {"type": "string", "maxLength": 80},
    "unit": {"type": "string", "maxLength": 16},
    "unit_fact": {"type": "string", "maxLength": 200},
    "digits": {"type": "integer", "minimum": 0, "maximum": 6},
    "format": {"enum": ["plain", "compact"]},
    "thresholds": _THRESHOLDS,
    "trend": {"type": "boolean"},
}
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        **_COMMON,
        "min": {"type": "number"},
        "max": {"type": "number"},
        "size": {"enum": ["auto", "small"]},
        "max_scale": {"type": "integer", "minimum": 1, "maximum": 32},
        "values": {
            "type": "array", "maxItems": MAX_VALUES,
            "items": {"type": "object", "additionalProperties": False, "properties": dict(_COMMON)},
        },
    },
    "anyOf": [{"required": ["item"]}, {"required": ["fact"]}, {"required": ["values"]}],
}


@dataclass
class Reading:
    """One value as the widget shows it."""

    label: str
    number: str = ""  # digits for the big font ("" when there is no number)
    text: str = NO_VALUE  # what to show when it cannot be big digits
    unit: str = ""
    fg: int = W.C_WHITE
    dim: bool = True
    fraction: float | None = None
    trend: int = 0  # -1 down, 0 none/steady, +1 up
    sev: Severity | None = None
    shown: tuple[str, str] | None = None  # (source, item key) when an item was read


# ---- reading values --------------------------------------------------------------------------------------------

_NUM = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


def _number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    elif isinstance(v, str):
        m = _NUM.fullmatch(v.strip())
        if not m:
            return None
        f = float(v.strip().replace(",", "."))
    else:
        return None
    return f if math.isfinite(f) else None


def _first_number(text: str) -> float | None:
    m = _NUM.search(text or "")
    return _number(m.group(0)) if m else None


def format_number(v: float, digits: int | None, fmt: str = "plain") -> tuple[str, str]:
    """The digits of ``v``: ``digits`` decimals when given, else up to two without trailing zeros; ``compact`` uses
    k, M, G for large values (the big font draws no letters: those go to the unit)."""
    def tidy(s: str) -> str:
        if digits is None and "." in s:
            s = s.rstrip("0").rstrip(".")
        if s.startswith("-") and not s.strip("-0."):
            s = s[1:]  # no "-0" for a value that rounds to zero
        return s or "0"

    if fmt == "compact" and abs(v) >= 1000:
        steps = ((1e3, "k"), (1e6, "M"), (1e9, "G"), (1e12, "T"))
        for i, (div, suf) in enumerate(steps):
            s = f"{v / div:.{1 if digits is None else digits}f}"
            if abs(float(s)) < 1000 or i == len(steps) - 1:  # 999 950 rounds to 1000k: that is 1M
                return tidy(s), suf
    return tidy(f"{v:.{2 if digits is None else digits}f}"), ""


_HIST: "weakref.WeakKeyDictionary[Any, dict[tuple[str, str], deque[tuple[float, float]]]]" = weakref.WeakKeyDictionary()


def _trend(store: Any, key: tuple[str, str], now: float, v: float) -> int:
    base = getattr(store, "_store", store)  # a display that never flashes wraps the store
    try:
        series = _HIST.setdefault(base, {}).setdefault(key, deque())
    except TypeError:
        return 0
    if not series or now - series[-1][0] >= TREND_STEP:
        series.append((now, v))
    while series and now - series[0][0] > TREND_WINDOW:
        series.popleft()
    t0, v0 = series[0]
    if now - t0 < TREND_MIN_SPAN:
        return 0
    return _direction(v0, v)


def _direction(v0: float, v: float) -> int:
    delta = v - v0
    if abs(delta) <= TREND_EPS * max(abs(v0), abs(v), 1e-9):
        return 0
    return 1 if delta > 0 else -1


def _source_history(facts: Mapping[str, Any], fact_key: Any) -> float | None:
    """The value about ten minutes ago from a history the source keeps itself: a list fact ``<prefix>/spark`` beside
    ``<prefix>/value`` (Home Assistant: one sample a minute). None when there is none (the widget's own samples
    are used then)."""
    key = str(fact_key)
    if not key.endswith("/value"):
        return None
    series = facts.get(key[: -len("value")] + "spark")
    if not isinstance(series, (list, tuple)):
        return None
    vals = [f for f in (_number(x) for x in series) if f is not None]
    if len(vals) < 2:
        return None
    return vals[-min(len(vals), int(TREND_WINDOW // 60) + 1)]


def _severity(value: float, th: Mapping[str, Any]) -> Severity:
    from ttywall.plugins._common import threshold_severity

    warn, crit = th.get("warn"), th.get("crit")
    return threshold_severity(value, warn if isinstance(warn, (int, float)) else None,
                              crit if isinstance(crit, (int, float)) else None, str(th.get("direction") or "above"))


def read(store: Store, spec: Mapping[str, Any], default_source: str, now: float,
         *, bar: bool = False) -> Reading:
    """Resolve one value spec against the store."""
    src = str(spec.get("source") or default_source or "")
    item_key, fact_key = spec.get("item"), spec.get("fact")
    name = str(spec.get("label") or "")
    unit = sanitize(str(spec.get("unit") or ""))
    rd = Reading(sanitize(name) or sanitize(str(item_key or fact_key or "")))
    if src not in store.source_ids():
        rd.text = NO_VALUE
        return rd
    view: SourceView = store.view(src)
    raw: Any = None
    sev: Severity | None = None
    if item_key is not None:
        it = view.item(str(item_key))
        if it is not None:
            sev = it.severity
            rd.shown = (src, it.key)
            raw = _first_number(it.detail)
            if raw is None:
                raw = _first_number(it.labels.get("value", ""))
            if raw is None:
                rd.text = sanitize(it.detail or it.labels.get("value", "") or W.SEV_WORD[it.severity])[:40]
            if not name:
                rd.label = sanitize(it.title)
    elif fact_key is not None:
        f = view.facts.get(str(fact_key))
        raw = _number(f)
        if raw is None and isinstance(f, str) and f.strip():
            rd.text = sanitize(f.strip())[:40]
    if not unit and spec.get("unit_fact"):
        unit = sanitize(str(view.facts.get(str(spec["unit_fact"])) or ""))[:16]
    live = view.status.state is SourceState.FRESH
    num = raw if isinstance(raw, float) else None
    if num is None:
        # text we can show (not big), or nothing
        if rd.text != NO_VALUE:
            rd.dim = not live
            rd.fg = W.SEV_COLOR.get(sev, W.C_WHITE) if sev is not None else W.C_WHITE
        return rd
    digits = spec.get("digits")
    body, suffix = format_number(num, digits if isinstance(digits, int) else None, str(spec.get("format") or "plain"))
    rd.number, rd.text, rd.unit = body, body, suffix + unit
    rd.dim = not live or sev is Severity.UNKNOWN  # the number in an unknown item is the last one, not a current one
    th = spec.get("thresholds")
    if not rd.dim and isinstance(th, Mapping) and (th.get("warn") is not None or th.get("crit") is not None):
        sev = _severity(num, th)
    rd.sev = sev
    rd.fg = W.SEV_COLOR.get(sev, W.C_WHITE) if sev is not None and not rd.dim else (W.C_DIM if rd.dim else W.C_WHITE)
    if bar:
        lo, hi = spec.get("min"), spec.get("max")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and hi > lo:
            rd.fraction = max(0.0, min(1.0, (num - lo) / (hi - lo)))
    if spec.get("trend") and live:
        hist = _source_history(view.facts, fact_key) if fact_key is not None else None
        rd.trend = _direction(hist, num) if hist is not None else _trend(store, (src, str(item_key or fact_key)), now, num)
    return rd


# ---- drawing ---------------------------------------------------------------------------------------------------


def _arrow(canvas: Canvas, trend: int) -> str:
    g = canvas.glyphs
    if trend > 0:
        return "▲" if g.arrows else "^"
    return "▼" if g.arrows else "v"


def _line(canvas: Canvas, rd: Reading, y: int) -> None:
    """One bold row ``label value unit``, for a box too small for big digits."""
    w = canvas.w
    tail = (" " + rd.unit if rd.unit else "") + (" " + _arrow(canvas, rd.trend) if rd.trend else "")
    value = rd.text + tail
    lab = rd.label
    lw = max(0, w - len(value) - 1)
    if lab and lw >= 3:
        canvas.text_ellipsis(0, y, lab, lw, W.C_DIM if rd.dim else W.C_GREY)
        canvas.text_ellipsis(w - len(value), y, value, len(value), rd.fg, bold=not rd.dim)
    else:
        canvas.text_ellipsis(max(0, (w - len(value)) // 2), y, value, w, rd.fg, bold=not rd.dim)


def draw_single(canvas: Canvas, rd: Reading, options: Mapping[str, Any]) -> None:
    w, h = canvas.w, canvas.h
    if w <= 0 or h <= 0:
        return
    small = options.get("size") == "small"
    cap = int(options.get("max_scale") or 32)
    has_label = bool(rd.label) and h >= 4
    has_bar = rd.fraction is not None and h >= 7
    tail = " ".join(x for x in (rd.unit, _arrow(canvas, rd.trend) if rd.trend else "") if x)
    chrome = (1 if has_label else 0) + (2 if has_bar else 0)
    # a stale value keeps its big digits (dim), and missing data is a big dim "--": the box reads the same from
    # across the room, only the colour says the value is not current
    digits = rd.number or (NO_VALUE if rd.text == NO_VALUE else "")
    if digits and not small and h - chrome >= 3:
        fg = W.C_DIM if rd.dim else rd.fg
        # the unit (and arrow) go beside the digits when they fit, else on a row below them
        for beside in ((True, False) if tail else (False,)):
            aw = w - (len(tail) + 1 if beside else 0)
            ah = h - chrome - (1 if tail and not beside else 0)
            k, st = fit_best(digits, aw, ah, canvas.glyphs, cap)
            if not k:
                continue
            bw, bh = big_size(digits, canvas.glyphs, k, st)
            below = 1 if tail and not beside else 0
            total_w = bw + (len(tail) + 1 if beside else 0)
            content_h = (1 if has_label else 0) + bh + below + (2 if has_bar else 0)
            y0, x0 = max(0, (h - content_h) // 2), max(0, (w - total_w) // 2)
            y = y0
            if has_label:
                canvas.text_ellipsis(max(0, (w - len(rd.label)) // 2), y, rd.label, w, W.C_DIM if rd.dim else W.C_GREY)
                y += 1
            big_number(canvas, x0, y, digits, fg, k, style=st)
            if beside:
                canvas.text_ellipsis(x0 + bw + 1, y + bh - 1, tail, w - x0 - bw - 1, W.C_GREY)
            elif below:
                canvas.text_ellipsis(max(0, (w - len(tail)) // 2), y + bh, tail, w, W.C_GREY)
            if has_bar and rd.fraction is not None:
                W.bar(canvas, 0, y0 + content_h - 1, w, rd.fraction,
                      W.C_DIM if rd.dim else rd.fg if rd.fg != W.C_WHITE else W.C_GREEN)
            return
    # text: label row, the value in bold, a bar when there is room
    if h >= 3 and rd.label:
        rows = 3 if rd.fraction is not None and h >= 3 else 2
        y = max(0, (h - rows) // 2) if h >= 4 else 0
        canvas.text_ellipsis(0, y, rd.label, w, W.C_DIM if rd.dim else W.C_GREY)
        _line(canvas, Reading("", rd.number, rd.text, rd.unit, rd.fg, rd.dim, None, rd.trend), y + 1)
        if rd.fraction is not None and y + 2 < h:
            W.bar(canvas, 0, y + 2, w, rd.fraction, rd.fg if rd.fg != W.C_WHITE else W.C_GREEN)
    else:
        _line(canvas, rd, max(0, (h - 1) // 2))


def draw_tiles(canvas: Canvas, readings: list[Reading], options: Mapping[str, Any]) -> None:
    from ttywall.plugins._common import KpiTile, draw_tile_grid

    from ttywall.plugins._common import _tile_layout

    if canvas.h < len(readings) * 4 - 1 and _tile_layout(len(readings), canvas.w, canvas.h, 22, 16) is None:
        # too small for tiles: one row each (label left, value right), as many as fit
        rows = min(len(readings), canvas.h if len(readings) <= canvas.h else max(1, canvas.h - 1))
        for i, r in enumerate(readings[:rows]):
            _line(canvas.sub(0, i, canvas.w, 1), r, 0)
        if len(readings) > rows:
            canvas.text_ellipsis(max(0, canvas.w - 12), canvas.h - 1, f"+{len(readings) - rows} more".rjust(12), 12,
                                 W.C_DIM)
        return
    tiles = []
    for r in readings:
        # the arrow rides with the unit (beside big digits, or after the text); a stale value keeps big digits in
        # dim and missing data is a big dim "--", like the single value
        tail = " ".join(x for x in (r.unit if r.number else "", _arrow(canvas, r.trend) if r.trend else "") if x)
        value = r.text + (" " + tail if tail else "")
        number = r.number or (NO_VALUE if r.text == NO_VALUE else "")
        fg = W.C_DIM if r.dim and number else r.fg
        tiles.append(KpiTile(r.label, value, fg, number, tail, (), None, r.dim and not number))
    draw_tile_grid(canvas, tiles, size=str(options.get("size") or "auto"))


def shown_sources(options: Mapping[str, Any]) -> list[str]:
    out = []
    top = str(options.get("source") or "")
    specs = options.get("values") if isinstance(options.get("values"), list) else [options]
    for s in specs:
        sid = str((s.get("source") if isinstance(s, Mapping) else None) or top)
        if sid and sid not in out:
            out.append(sid)
    return out


def draw_value(canvas: Canvas, store: Store, options: Mapping[str, Any], now: float) -> None:
    """Draw the widget into ``canvas`` (the inside of its box)."""
    top = str(options.get("source") or "")
    values = options.get("values")
    if isinstance(values, list) and values:
        readings = [read(store, v, top, now) for v in values[:MAX_VALUES] if isinstance(v, Mapping)]
        draw_tiles(canvas, readings, options)
        return
    if options.get("item") is None and options.get("fact") is None:
        canvas.text_ellipsis(0, 0, "value: set item, fact or values", canvas.w, W.C_AMBER)
        return
    draw_single(canvas, read(store, options, top, now, bar=True), options)
