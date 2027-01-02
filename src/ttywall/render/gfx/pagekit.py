"""Shared parts of the full-screen source pages (#742-#746, docs/design/new-graphics.md): the state marks (colour +
shape + word), badges, cards, the curve card (#806), the page header and footer, and ``PageScene``, the base of such a
scene. Drawn with the weather pages' canvas (``wxcanvas``) so the pages are one family. Coordinates are reference units (a full page is
1920 x 1080). Pillow only, no I/O.

The rules for a page (sizes, colours, states, words): docs/design/style-guide.md.

State is named by a level: ``"ok"``, ``"info"``, ``"warn"``, ``"crit"``, ``"unknown"`` (``Severity.label``).

A new page: subclass ``PageScene``, implement ``model(view, t)`` (a hashable value of everything the picture shows:
the picture is drawn again only when it changes) and ``draw(c, model)``; register the scene in ``core/pagescenes.py``
and ``gfx.make_scene``. A page whose cards change at different times subclasses ``PartsScene`` and implements
``parts(model)`` instead of ``draw``."""
from __future__ import annotations

import logging
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from typing import Any, Callable, Hashable, Iterable, Sequence
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

from ttywall.core.credit import credit_of
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.scene import font, scene_colours

log = logging.getLogger(__name__)
RGB = tuple[int, int, int]

INK: RGB = (18, 10, 6)              # text on a coloured pill
CYAN: RGB = (96, 196, 255)          # info
LEVELS = ("ok", "info", "warn", "unknown", "crit")          # lowest first, as Severity
LEVEL_COLOURS: dict[str, RGB] = {"ok": wx.GOOD, "info": CYAN, "warn": wx.AMBER, "crit": wx.RED, "unknown": wx.UNKNOWN}
MIN_W, MIN_H = 480, 270             # below this a full page is not readable: a notice instead


def level_colour(level: str) -> RGB:
    return LEVEL_COLOURS.get(level, wx.UNKNOWN)


def worst(levels: Iterable[str]) -> str:
    return max(levels, key=LEVELS.index, default="ok")


def canvas(w: int, h: int, scale: float) -> wx.C:
    """A canvas for a ``w`` x ``h`` pixel picture in reference units of ``scale`` pixels each, supersampled; reduce it
    with ``c.done(w, h)``."""
    ss = 3 if scale <= 1.01 else 2
    return wx.C(scale=scale * ss / wx.SS, size=(w / scale, h / scale), bg=wx.BG)


# ---------------------------------------------------------------- text helpers
def fit(c: wx.C, s: str, size: float, room: float, bold: bool = False) -> str:
    """``s`` cut to the measured width ``room`` with an ellipsis (``""`` when not even one letter fits)."""
    if c.tw(s, size, bold) <= room:
        return s
    n = min(len(s), max(1, int(room / max(1e-6, size) * 4) + 2))      # text from a source can be long
    s = s[:n]
    while s and c.tw(s.rstrip() + "…", size, bold) > room:
        s = s[:-1]
    return s.rstrip() + "…" if s else ""


def strike(c: wx.C, x: float, y: float, w: float, size: float, col: RGB) -> None:
    """Strike-through for text of ``size`` and width ``w`` whose baseline is ``y``."""
    c.line([(x - size * 0.08, y - size * 0.34), (x + w + size * 0.08, y - size * 0.34)], col,
           width=max(2, size * 0.075), round_cap=False)


# ---------------------------------------------------------------- line helpers
def dashed(c: wx.C, pts: Sequence, col: RGB, width: float = 1.5, dash: float = 8, gap: float = 6) -> None:
    """Dashed polyline through ``pts``."""
    carry, on = 0.0, True
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg <= 0:
            continue
        pos = 0.0
        while pos < seg:
            step = min((dash if on else gap) - carry, seg - pos)
            if on:
                a, b = pos / seg, (pos + step) / seg
                c.line([(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a), (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)], col,
                       width=width, round_cap=False)
            pos += step
            carry += step
            if carry >= (dash if on else gap) - 1e-9:
                carry, on = 0.0, not on


def arrow_head(c: wx.C, x: float, y: float, bearing: float, s: float, col: RGB) -> None:
    """Filled arrow head with its tip at (x, y), pointing along the compass bearing."""
    c.poly([(x, y), wx.pol(x, y, s, bearing + 154), wx.pol(x, y, s * 0.72, bearing + 180),
            wx.pol(x, y, s, bearing + 206)], col)


# ---------------------------------------------------------------- state marks: colour + shape + word
def sev_glyph(c: wx.C, cx: float, cy: float, s: float, level: str, bg: RGB = wx.CARD, col: RGB | None = None) -> None:
    """State mark of diameter ``s``: ok = disc with a tick, info = disc with i, warn = triangle with !, crit = octagon
    with a cross, unknown = ring with ?. The shape alone tells the state."""
    col = col or level_colour(level)
    r = s / 2
    if level == "ok":
        c.circle(cx, cy, r, fill=col)
        c.line([(cx - r * 0.45, cy + r * 0.02), (cx - r * 0.12, cy + r * 0.36), (cx + r * 0.48, cy - r * 0.34)], INK,
               width=max(1.5, s * 0.13))
    elif level == "warn":
        c.poly([(cx, cy - r * 1.02), (cx - r * 1.08, cy + r * 0.86), (cx + r * 1.08, cy + r * 0.86)], col)
        c.line([(cx, cy - r * 0.38), (cx, cy + r * 0.2)], INK, width=max(1.5, s * 0.13))
        c.circle(cx, cy + r * 0.56, max(1, s * 0.075), fill=INK)
    elif level == "crit":
        c.poly([wx.pol(cx, cy, r * 1.08, 22.5 + 45 * i) for i in range(8)], col)
        k = r * 0.42
        c.line([(cx - k, cy - k), (cx + k, cy + k)], INK, width=max(1.5, s * 0.14))
        c.line([(cx - k, cy + k), (cx + k, cy - k)], INK, width=max(1.5, s * 0.14))
    elif level == "info":
        c.circle(cx, cy, r, fill=col)
        c.line([(cx, cy - r * 0.05), (cx, cy + r * 0.5)], INK, width=max(1.5, s * 0.13))
        c.circle(cx, cy - r * 0.45, max(1, s * 0.08), fill=INK)
    else:
        c.circle(cx, cy, r, fill=bg, outline=col, width=max(1.5, s * 0.1))
        c.text(cx, cy + s * 0.02, "?", s * 0.62, col, anchor="mm", bold=True)


def handled_glyph(c: wx.C, cx: float, cy: float, s: float, level: str, bg: RGB = wx.CARD) -> None:
    """A state that somebody has taken care of (acknowledged, in a downtime): the shape of ``sev_glyph`` as an outline,
    so it reads without colour. unknown is a ring with a bar (the filled mark of unknown is a ring already)."""
    k = wx.mix(level_colour(level), bg, 0.2)
    r = s / 2
    wd = max(1.5, s * 0.08)
    if level == "crit":
        c.poly([wx.pol(cx, cy, r * 1.08, 22.5 + 45 * i) for i in range(8)], bg, outline=k, width=wd)
        q = r * 0.36
        c.line([(cx - q, cy - q), (cx + q, cy + q)], k, width=wd)
        c.line([(cx - q, cy + q), (cx + q, cy - q)], k, width=wd)
    elif level == "warn":
        c.poly([(cx, cy - r * 1.02), (cx - r * 1.08, cy + r * 0.86), (cx + r * 1.08, cy + r * 0.86)], bg, outline=k,
               width=wd)
        c.line([(cx, cy - r * 0.3), (cx, cy + r * 0.25)], k, width=wd)
    else:
        c.circle(cx, cy, r, fill=bg, outline=k, width=wd)
        c.line([(cx - r * 0.45, cy), (cx + r * 0.45, cy)], k, width=wd)


def _pill_glyph(c: wx.C, cx: float, cy: float, s: float, level: str, col: RGB) -> None:
    """The mark in ink on a pill of colour ``col`` (shape only)."""
    r = s / 2
    wd = max(1.5, s * 0.14)
    if level == "ok":
        c.line([(cx - r * 0.6, cy + r * 0.05), (cx - r * 0.15, cy + r * 0.5), (cx + r * 0.65, cy - r * 0.45)], INK,
               width=wd)
    elif level == "warn":
        c.poly([(cx, cy - r), (cx - r * 1.05, cy + r * 0.8), (cx + r * 1.05, cy + r * 0.8)], INK)
        c.line([(cx, cy - r * 0.35), (cx, cy + r * 0.15)], col, width=wd, round_cap=False)
        c.circle(cx, cy + r * 0.5, max(1, s * 0.07), fill=col)
    elif level == "crit":
        k = r * 0.62
        c.line([(cx - k, cy - k), (cx + k, cy + k)], INK, width=wd * 1.2)
        c.line([(cx - k, cy + k), (cx + k, cy - k)], INK, width=wd * 1.2)
    elif level == "info":
        c.line([(cx, cy - r * 0.05), (cx, cy + r * 0.6)], INK, width=wd)
        c.circle(cx, cy - r * 0.55, max(1, s * 0.09), fill=INK)
    else:
        c.text(cx, cy, "?", s * 0.9, INK, anchor="mm", bold=True)


def badge_width(c: wx.C, text: str, size: float = 16) -> float:
    return c.tw(text.upper(), size, True) + size * 1.05 + size * 1.5


def badge(c: wx.C, x: float, y: float, level: str, text: str, size: float = 16, anchor: str = "l",
          solid: bool = True, bg: RGB = wx.CARD) -> float:
    """Pill with the state mark and a word; ``y`` = vertical centre, ``anchor`` l|r|m. Returns its width."""
    col = level_colour(level)
    h = size * 1.75
    g = size * 1.05
    w = badge_width(c, text, size)
    if anchor == "r":
        x -= w
    elif anchor == "m":
        x -= w / 2
    if solid:
        c.rect(x, y - h / 2, w, h, col, r=h / 2)
        _pill_glyph(c, x + size * 0.55 + g / 2, y, g, level, col)
        c.text(x + size * 0.85 + g, y, text.upper(), size, INK, anchor="lm", bold=True)
    else:
        c.rect(x, y - h / 2, w, h, wx.mix(col, bg, 0.82), r=h / 2, outline=wx.mix(col, bg, 0.35), width=1.5)
        sev_glyph(c, x + size * 0.55 + g / 2, y, g, level, bg)
        c.text(x + size * 0.85 + g, y, text.upper(), size, col, anchor="lm", bold=True)
    return w


# ---------------------------------------------------------------- page furniture
def card(c: wx.C, x: float, y: float, w: float, h: float, label: str | None = None, note: str | None = None,
         level: str = "ok", r: float = 14) -> None:
    """A card with a caps label (top left) and a dim note (top right); warn, crit and unknown tint the edge."""
    edge = {"warn": wx.mix(wx.AMBER, wx.CARD, 0.45), "crit": wx.mix(wx.RED, wx.CARD, 0.35),
            "unknown": wx.mix(wx.UNKNOWN, wx.CARD, 0.3)}.get(level)
    c.rect(x, y, w, h, wx.CARD, r=r, outline=edge or wx.CARD_EDGE, width=2 if edge else 1)
    if label:
        c.caps(x + 22, y + 32, label, 15)
    if note:
        c.caps(x + w - 20, y + 32, note, 13, wx.DIM, anchor="r", bold=False)


def header(c: wx.C, title: str, clock: str, weekday: str, date: str, *, live: bool = True, live_word: str = "",
           info: str = "", strip: str = "", alarms: Sequence[tuple[str, str]] = (), quiet: str = "no alarms",
           strip_mono: bool = True) -> None:
    """The header of a page: title, live dot, source line, the clock at the right; below it one strip with the page's
    one-line summary (mono) and the alarm pills ``(level, text)`` at its right end."""
    y = 54
    right = c.clock_block(clock, weekday, date, y + 2, y - 22, y + 2) - 24
    title = fit(c, title, 40, 700, True)
    c.text(32, y, title, 40, wx.TXT, bold=True)
    x = 32 + c.tw(title, 40, True) + 20
    lc = wx.LIVE if live else wx.UNKNOWN
    c.circle(x + 7, y - 14, 7, fill=lc)
    if not live:
        c.circle(x + 7, y - 14, 3.5, fill=wx.BG)
    wl = c.caps(x + 22, y - 7, live_word or ("Live" if live else "Stale"), 16, lc)
    if info:
        c.text(x + 22 + wl + 18, y - 6, fit(c, info, 18, right - (x + 22 + wl + 18)), 18, wx.LABEL)
    y2 = 96
    c.rect(32, y2 - 24, 1856, 34, (15, 19, 27), r=8)
    xx = 1876.0
    shown = list(alarms)
    while shown and sum(badge_width(c, t, 14) + 10 for _, t in shown) > 1200:
        shown.pop()                                          # the list is worst first: the last one goes
    if shown:
        for level, text in reversed(shown):
            xx -= badge(c, xx, y2 - 7, level, text, 14, anchor="r") + 10
    else:
        xx -= c.caps(1874, y2 - 1, quiet, 13, wx.DIM, anchor="r", bold=False) + 20
    if strip:
        s = strip[:400]
        room = xx - 46 - 20
        width = c.mono_width if strip_mono else c.tw            # a plain sentence for a page that hangs in public
        while s and width(s, 18) > room:
            s = s[:-2].rstrip(" ·…") + "…" if len(s) > 2 else ""
        (c.mono if strip_mono else c.text)(46, y2, s, 18, wx.SOFT)


def footer(c: wx.C, text: str, y: float = 1064) -> None:
    """The footer line: the credit of the page's source (#805, ``PageScene.credit``) first, then the page's notes. A
    note that already names the credit is left as it is."""
    credit = getattr(c, "credit", None)
    if credit is not None and credit.text not in text:
        text = f"{credit.line}  ·  {text}"
    c.text(32, y, fit(c, text, 14, 1856), 14, wx.DIM)


# ---------------------------------------------------------------- the curve card (#806)
Points = tuple[tuple[float, "float | None"], ...]       # (epoch, value), in time order; None: no value then
CURVE_TEXT = 20                                         # every word and number of a curve: readable across a room
_NIGHT_DASHES = (None, (18, 5), (4, 4), (11, 3))        # red night look: lines differ by more than their colour


@dataclass(frozen=True)
class Series:
    """One curve. ``points`` were measured and are drawn solid, ``forecast`` is drawn dashed (and dimmed when
    stacked). ``colour`` says what the series is (never amber or red). ``line`` keeps a series out of a stack and
    draws it as a line on top (the load over the generation).

    For a curve with its words on it instead of a legend: ``name_size`` (0: the card's), ``name_at`` (the time the
    name should stand at when there is room), ``name_ink``; ``forecast_name`` and ``forecast_name_at`` name the
    forecast part; ``forecast_colour`` and ``dot`` (a mark at the last value) are for a ``line`` series."""

    points: Points
    colour: RGB
    name: str = ""
    forecast: Points = ()
    line: bool = False
    name_size: float = 0
    name_at: float | None = None
    name_ink: RGB | None = None
    forecast_name: str = ""
    forecast_name_at: float | None = None
    forecast_colour: RGB | None = None
    dot: bool = False


@dataclass(frozen=True)
class Curve:
    """What a curve card shows, in ``t0`` .. ``t1`` (epochs; the axis is in ``tz``, so a day of a clock change is 23 or
    25 hours long). ``stacked``: the series are shares of a whole, the first at the bottom, from zero. ``fill``: the
    area under a single line. ``dense``: many points per pixel, drawn as the range of each column. ``band``: the
    typical range as ``(epoch, low, high)``. ``daylight``: ``(sunrise, sunset)`` pairs, the rest of the window is
    shaded. ``max_gap``: points further apart in seconds are not joined (default: 2.5 times the usual step).
    ``head``: the words at the top of the "now" line (default: the current value of the first series, "now" when
    stacked or when there is no current value). ``legend`` off: a ``line`` series is named at its line instead.
    ``days``: ``(start, name)`` of the days in the window, named at the top, a line at each that begins inside it.
    ``foot``: room left free at the bottom of the card, for what a page adds under the time axis. ``hours_only``:
    the time axis of the 24 h clock says ``06``, not ``06:00``. ``minor``: faint grid lines every so many hours.
    ``marks``: thin dashed lines at a value, each with its word (a mark of your own on a river level). ``months``: a
    window of days is marked at the first of each month only (a season of growing degree days). ``bare``: no card of
    its own, for a plot inside a page's card."""

    series: tuple[Series, ...]
    t0: float
    t1: float
    unit: str = ""
    tz: str = "UTC"
    hour_format: str = "24h"
    now: float | None = None
    stacked: bool = False
    fill: bool = False
    dense: bool = False
    band: tuple[tuple[float, float, float], ...] = ()
    daylight: tuple[tuple[float, float], ...] = ()
    peak: bool = False
    low: bool = False
    max_gap: float | None = None
    vmin: float | None = None
    vmax: float | None = None
    head: str | None = None
    empty: str = "No data in this time"
    legend: bool = True
    days: tuple[tuple[float, str], ...] = ()
    foot: float = 0
    hours_only: bool = False
    minor: int = 0
    marks: tuple[tuple[float, str], ...] = ()      # thin level lines with a word: ``(value, label)`` (#810)
    decimals: int | None = None                    # of the peak and low words (default: by the step of the axis)
    months: bool = False                           # by day: a line and a name at each month's start only (#817)
    bare: bool = False                             # no card drawn behind: a plot inside another card (#817)


def _curve_number(v: float, decimals: int) -> str:
    text = f"{abs(v):,.{decimals}f}".replace(",", " " if abs(v) >= 1000 else "")
    return ("−" if v < 0 and float(f"{abs(v):.{decimals}f}") else "") + text


def _value_text(v: float, unit: str, step: float) -> str:
    n = _curve_number(v, 2 if step < 0.1 else 1 if abs(v) < 100 else 0)
    return f"{n} {unit}" if unit else n


def _nice_step(span: float) -> float:
    base = 10 ** math.floor(math.log10(span))
    return next(base * m for m in (1, 2, 2.5, 5, 10) if base * m >= span * 0.999)


def clock_label(d: datetime, hour_format: str, short: bool = False) -> str:
    """``14:05``, or ``2:05 PM`` with 12 h: the header clock of every full-screen page, and the times of a curve
    (``short``: a full hour without its minutes)."""
    if hour_format != "12h":
        return f"{d:%H:%M}"
    minutes = "" if short and not d.minute else f":{d.minute:02d}"
    return f"{d.hour % 12 or 12}{minutes} {'AM' if d.hour < 12 else 'PM'}"


def _time_ticks(curve: Curve, tz: ZoneInfo) -> list[tuple[float, str, float]]:
    """``(epoch of the grid line, label, epoch of the label)``. Hours and minutes are those of the local clock: a
    skipped hour has no tick and a repeated hour has two. Windows of more than 54 hours are labelled by day."""
    t0, t1 = curve.t0, curve.t1
    span = t1 - t0
    out: list[tuple[float, str, float]] = []
    if span > 54 * 3600:
        day = datetime.fromtimestamp(t0, tz).date()
        today = None if curve.now is None else datetime.fromtimestamp(curve.now, tz).date()
        every = max(1, math.ceil(span / 86400 / 10))
        n = 0
        while True:
            start = datetime.combine(day, time(), tz).timestamp()
            end = datetime.combine(day + timedelta(days=1), time(), tz).timestamp()
            if start > t1:
                return out
            a, b = max(start, t0), min(end, t1)
            if curve.months:
                if day.day == 1:
                    out.append((start, f"{day.day} {day:%b}", start))
                day += timedelta(days=1)
                continue
            label = "" if n % every or b - a < 6 * 3600 else "Today" if day == today else f"{day:%a} {day.day}"
            out.append((start, label, (a + b) / 2))
            day += timedelta(days=1)
            n += 1
    if span > 2 * 3600:
        hours = 1 if span <= 8 * 3600 else 2 if span <= 14 * 3600 else 3 if span <= 28 * 3600 else 6
        minutes = hours * 60
    else:
        minutes = next((m for m in (1, 2, 5, 10, 15) if span / 60 / m <= 8), 30)
    quantum = 900 if minutes >= 60 else 60           # zones are whole quarter hours from UTC
    t = math.ceil(t0 / quantum) * quantum
    while t <= t1:
        d = datetime.fromtimestamp(t, tz)
        if (d.hour * 60 + d.minute) % minutes == 0:
            out.append((t, clock_label(d, curve.hour_format, short=True), t))
        t += quantum
    return out


def _runs(points: Points, max_gap: float | None) -> list[list[tuple[float, float]]]:
    """``points`` cut at missing values and at holes in time."""
    if max_gap is None:
        steps = sorted(b[0] - a[0] for a, b in zip(points, points[1:]) if b[0] > a[0])
        max_gap = 2.5 * steps[len(steps) // 2] if steps else 0.0
    out: list[list[tuple[float, float]]] = [[]]
    last = None
    for t, v in points:
        if v is None or not math.isfinite(v):
            out.append([])
            last = None
            continue
        if last is not None and t - last > max_gap:
            out.append([])
        out[-1].append((t, v))
        last = t
    return [r for r in out if r]


def _stack(parts: list[Points], max_gap: float | None = None) -> list[tuple[Points, Points]]:
    """``(base, top)`` of each series of a stack, on the times of all of them: between its own values a series is read
    from its line, so series of a different step still add up. Where a series has a gap, it and everything on it has one
    (a ``None`` between the values); a negative value adds nothing."""
    cut = [_runs(p, max_gap) for p in parts]
    times = {t for runs in cut for run in runs for t, _ in run}
    for runs in cut:
        times.update((a[-1][0] + b[0][0]) / 2 for a, b in zip(runs, runs[1:]))
    grid = sorted(times)
    base: list[float | None] = [0.0] * len(grid)
    out = []
    for runs in cut:
        have: list[float | None] = [None] * len(grid)
        for run in runs:
            k = 0
            for n in range(bisect_left(grid, run[0][0]), bisect_right(grid, run[-1][0])):
                while k + 1 < len(run) and run[k + 1][0] <= grid[n]:
                    k += 1
                t0, v0 = run[k]
                if grid[n] == t0 or k + 1 == len(run):
                    have[n] = v0
                else:
                    t1, v1 = run[k + 1]
                    have[n] = v0 + (v1 - v0) * (grid[n] - t0) / (t1 - t0)
        top = [None if b is None or v is None else b + max(0.0, v) for v, b in zip(have, base)]
        out.append((tuple(zip(grid, (None if t is None else b for b, t in zip(base, top)))), tuple(zip(grid, top))))
        base = top
    return out


def _finite(points: Points) -> Points:
    return tuple((t, v if v is not None and math.isfinite(v) else None) for t, v in points)


def _dashes(pts: list[tuple[float, float]], dash: float, gap: float) -> list[tuple[tuple[float, float], ...]]:
    """The dashes of a polyline, placed by x: a dash stays where it is when points before it change."""
    out: list[tuple[tuple[float, float], ...]] = []
    cur: list[tuple[float, float]] = []
    period = dash + gap
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x1 - x0 <= 1e-9:
            continue
        x = x0
        while x < x1 - 1e-9:
            k = math.floor(x / period + 1e-9)
            on = x - k * period < dash - 1e-9
            end = min(x1, k * period + (dash if on else period))
            if on:
                a, b = ((px, y0 + (y1 - y0) * (px - x0) / (x1 - x0)) for px in (x, end))
                if not cur or cur[-1] != a:
                    if cur:
                        out.append(tuple(cur))
                    cur = [a]
                cur.append(b)
            x = end
    if cur:
        out.append(tuple(cur))
    return out


def _columns(pts: list[tuple[float, float]], width: float = 1.5) -> list[tuple[float, float]]:
    """A dense trace: of the points in each column only the lowest and the highest, in their order."""
    out: list[tuple[float, float]] = []
    column: list[tuple[float, float]] = []
    key = None
    for p in [*pts, (math.inf, 0.0)]:
        k = None if p[0] == math.inf else int(p[0] / width)
        if k != key and column:
            ends = {min(column, key=lambda q: q[1]), max(column, key=lambda q: q[1])}
            out.extend(sorted(ends))
            column = []
        key = k
        column.append(p)
    return out


_measure: wx.C | None = None


def _text_width(s: str, size: float, bold: bool = False) -> float:
    global _measure
    if _measure is None:
        _measure = wx.C(size=(1, 1))
    return _measure.tw(s, size, bold)


def _curve_ops(x: float, y: float, w: float, h: float, label: str | None, curve: Curve, note: str | None, level: str,
               night: bool) -> list[tuple]:
    """The card as a list of drawing steps (plain tuples), so that a part of it can tell whether it changed."""
    ops: list[tuple] = [] if curve.bare else [("card", x, y, w, h, label, note, level)]
    size = CURVE_TEXT

    def text(tx: float, ty: float, s: str, col: RGB, anchor: str = "ls", bold: bool = False, sz: float = size) -> None:
        ops.append(("text", tx, ty, s, sz, col, anchor, bold))

    def line(pts: Sequence, col: RGB, width: float, cap: bool = False) -> None:
        if len(pts) >= 2:
            ops.append(("line", tuple(pts), col, width, cap))

    def stroke(pts: list, col: RGB, width: float, dash: tuple | None) -> None:
        if dash is None:
            line(pts, col, width)
        else:
            for piece in _dashes(pts, *dash):
                line(piece, col, width)

    curve = replace(curve, series=tuple(
        replace(s, points=_finite(s.points), forecast=_finite(s.forecast)) for s in curve.series))
    past = [s.points for s in curve.series]
    ahead = [_joined(s, curve.max_gap) for s in curve.series]
    stacked = [i for i, s in enumerate(curve.series) if curve.stacked and not s.line]
    layers: dict[int, list[tuple[Points, Points, bool]]] = {i: [] for i in stacked}
    for source, is_forecast in ((past, False), (ahead, True)):
        members = [i for i in stacked if source[i]]      # a series without a forecast is not part of that stack
        for i, (base, top) in zip(members, _stack([source[i] for i in members], curve.max_gap)):
            layers[i].append((base, top, is_forecast))

    inside = lambda t: curve.t0 <= t <= curve.t1        # noqa: E731
    values: list[float] = []
    for i, s in enumerate(curve.series):
        sets = [top for _, top, _ in layers[i]] if i in layers else [s.points, s.forecast]
        values += [v for pts in sets for t, v in pts if v is not None and math.isfinite(v) and inside(t)]
    if not values:
        ops.append(("glyph", x + w / 2 - _text_width(curve.empty, 26) / 2 - 16, y + h / 2 + 8, 34, "info"))
        text(x + w / 2 + 16, y + h / 2 + 17, curve.empty, wx.SOFT, "ms", sz=26)
        return ops

    # ---- the value axis
    lo, hi = min(values), max(values)
    for t, a, b in curve.band:
        lo, hi = min(lo, a), max(hi, b)
    reach = (hi - lo) or abs(hi) or 1.0                  # a mark far from every value is left out, not squeezed in
    near = [v for v, _ in curve.marks if lo - reach <= v <= hi + reach]
    lo, hi = min([lo, *near]), max([hi, *near])
    if curve.stacked:
        lo = min(0.0, lo)
    span = (hi - lo) or abs(hi) or 1.0
    top_v = curve.vmax if curve.vmax is not None else hi + span * (0.16 if curve.peak else 0.04)
    bot_v = curve.vmin if curve.vmin is not None else lo if curve.stacked else lo - span * (0.16 if curve.low else 0.04)
    if lo >= 0 and bot_v < 0 and curve.vmin is None:
        bot_v = 0.0
    if top_v <= bot_v:                                   # a fixed limit on the wrong side of every value
        if curve.vmax is not None and curve.vmin is None:
            bot_v = top_v - span
        else:
            top_v = bot_v + span
    step = _nice_step((top_v - bot_v) / 4)
    if curve.vmin is None:
        bot_v = math.floor(bot_v / step + 1e-9) * step
    if curve.vmax is None:
        top_v = math.ceil(top_v / step - 1e-9) * step
    if top_v <= bot_v:
        top_v = bot_v + step
    ticks = [i * step for i in range(math.ceil(bot_v / step - 1e-9), math.floor(top_v / step + 1e-9) + 1)]
    decimals = next((d for d in range(4) if abs(step * 10 ** d - round(step * 10 ** d)) < 1e-6), 3)
    labels = [_curve_number(v, decimals) for v in ticks]

    # ---- places
    legend = [(i, s) for i, s in enumerate(curve.series) if s.name and curve.legend]
    gx0 = x + 24 + max(_text_width(s, size) for s in [*labels, curve.unit]) + 12
    gx1 = x + w - 24
    ops.append(("plot", gx0, gx1))
    rows = []                                            # the legend, in as many rows as it needs
    lx = x + 22
    for i, s in legend:
        name = s.name[:40]
        need = 30 + _text_width(name, size)
        if not rows or lx + need > gx1:
            rows.append([])
            lx = x + 22
        rows[-1].append((lx, i, s, name))
        lx += need + 26
    for r, row in enumerate(rows):
        ry = y + 68 + r * 28
        for lx, i, s, name in row:
            if curve.stacked and not s.line:
                ops.append(("rect", lx, ry - 15, 18, 16, s.colour, 3))
            else:
                stroke([(lx, ry - 7), (lx + 22, ry - 7)], s.colour, 4, _NIGHT_DASHES[i % 4] if night else None)
            text(lx + 30, ry, name, wx.SOFT)
    gy0 = y + 46 + len(rows) * 28 + (38 if curve.now is not None else 14)
    gy1 = y + h - 46 - curve.foot
    tz = ZoneInfo(curve.tz)

    def X(t: float) -> float:
        return gx0 + (gx1 - gx0) * (t - curve.t0) / max(1.0, curve.t1 - curve.t0)

    def Y(v: float) -> float:
        return gy1 - (gy1 - gy0) * (max(bot_v, min(top_v, v)) - bot_v) / (top_v - bot_v)

    def runs(points: Points) -> list[list[tuple[float, float]]]:
        """Screen points of the unbroken stretches inside the window."""
        out = []
        for run in _runs(points, curve.max_gap):
            pts = [(X(t), Y(v)) for t, v in run if inside(t)]
            if pts:
                out.append(pts)
        return out

    # ---- background: night, typical range, grid
    if curve.daylight:
        night_col = wx.mix(wx.CARD, wx.BG, 0.8)
        edge = curve.t0
        for rise, sset in [*sorted(curve.daylight), (curve.t1, curve.t1)]:
            if min(rise, curve.t1) > edge:
                ops.append(("rect", X(edge), gy0, X(min(rise, curve.t1)) - X(edge), gy1 - gy0, night_col, 0))
            edge = max(edge, sset)
    band = [(t, a, b) for t, a, b in curve.band if inside(t)]
    if len(band) >= 2:
        lows = [(X(t), Y(a)) for t, a, _ in band]
        highs = [(X(t), Y(b)) for t, _, b in band]
        ops.append(("poly", tuple(highs + lows[::-1]), wx.mix(wx.LABEL, wx.CARD, 0.84)))
    apart = (gy1 - gy0) * step / (top_v - bot_v)
    every = max(1, math.ceil((size + 2) / apart)) if apart > 0 else 1      # a low card names fewer values
    for n, (v, s) in enumerate(zip(ticks, labels)):
        line([(gx0, Y(v)), (gx1, Y(v))], wx.GRID, 1)
        if n % every == 0:
            text(gx0 - 12, Y(v) + 7, s, wx.LABEL, "rs")
    if curve.unit:
        text(gx0 - 12, gy0 - 14, curve.unit, wx.LABEL, "rs")
    if curve.minor:
        t = math.ceil(curve.t0 / 900) * 900
        while t <= curve.t1:
            d = datetime.fromtimestamp(t, tz)
            if not d.minute and d.hour % curve.minor == 0:
                line([(X(t), gy0), (X(t), gy1)], wx.mix(wx.GRID, wx.CARD, 0.4), 1)
            t += 900
    right = -math.inf
    xn = None if curve.now is None or not inside(curve.now) else X(curve.now)
    by_day = curve.t1 - curve.t0 > 54 * 3600
    for at, s, label_at in _time_ticks(curve, tz):
        if curve.t0 <= at <= curve.t1:
            line([(X(at), gy0), (X(at), gy1)], wx.GRID, 1)
        if curve.hours_only and curve.hour_format != "12h":
            s = s.removesuffix(":00")
        if s:
            half = _text_width(s, size) / 2
            cx = max(x + 8 + half, min(x + w - 8 - half, X(label_at)))
            if cx - half > right + 14 and (not by_day or gx0 <= cx <= gx1):
                text(cx, y + h - 16 - curve.foot, s, wx.LABEL, "ms")
                right = cx + half
    # ---- the curves
    for i in stacked:
        s = curve.series[i]
        for base, top, is_forecast in layers[i]:
            fill = wx.mix(s.colour, wx.CARD, 0.62) if is_forecast else s.colour
            floor = dict(base)
            for run in _runs(top, math.inf):          # its gaps are None already
                seen = [(t, v) for t, v in run if inside(t)]
                if len(seen) < 2:
                    continue
                up = [(X(t), Y(v)) for t, v in seen]
                down = [(X(t), Y(floor[t])) for t, _ in seen]
                ops.append(("poly", tuple(up + down[::-1]), fill))
                if is_forecast:
                    stroke(up, s.forecast_colour or s.colour, 2, (8, 6))
                else:
                    line(up, wx.CARD, 1.5)
    for i, s in enumerate(curve.series):
        if i in layers:
            continue
        for points, is_forecast in ((s.points, False), (ahead[i], True)):
            for pts in runs(points):
                if curve.dense and not is_forecast:
                    pts = _columns(pts)
                elif curve.fill and not is_forecast and len(pts) >= 2:
                    ops.append(("poly", ((pts[0][0], gy1), *pts, (pts[-1][0], gy1)), wx.mix(s.colour, wx.CARD, 0.72)))
                if len(pts) == 1:
                    ops.append(("circle", pts[0][0], pts[0][1], 2.5, s.colour))
                    continue
                dash = (8, 7) if is_forecast else _NIGHT_DASHES[i % 4] if night else None
                colour = s.forecast_colour or s.colour if is_forecast else s.colour
                stroke(pts, colour, 1.5 if curve.dense else 3, dash)

    if len(band) >= 2:                                   # over the curves, or a filled area would hide them
        for word, pts, dy in (("typical high", highs, -7), ("typical low", lows, 22)):
            stroke(pts, wx.LABEL, 1.5, (8, 6))
            text(gx0 + 8, pts[0][1] + dy, word, wx.LABEL)
    for value, word in curve.marks:
        if bot_v <= value <= top_v:
            stroke([(gx0, Y(value)), (gx1, Y(value))], wx.SOFT, 1.5, (3, 6))
            text(gx0 + (gx1 - gx0) * 0.3, Y(value) - 7, word[:40], wx.SOFT)

    # ---- the names inside the bands of a stack: the colour is not the only sign
    for i in stacked:
        s = curve.series[i]
        for base, top, is_forecast in layers[i]:
            name = (s.forecast_name if is_forecast else s.name)[:40]
            if not name:
                continue
            sz = size + 2 if is_forecast else s.name_size or size
            need = _text_width(name, sz, True) + 16
            columns = [(X(t), None if a is None or b is None else (Y(a), Y(b)))
                       for (t, a), (_, b) in zip(base, top) if inside(t)]
            left = xn if is_forecast and xn is not None else gx0
            limit = gx1 if is_forecast or xn is None else xn
            wanted = s.forecast_name_at if is_forecast else s.name_at
            thick = 26 if is_forecast or not s.name_size else sz * 0.9
            best = None
            for cx, _ in columns:
                if not left + need / 2 <= cx <= limit - need / 2:
                    continue
                first = max((k for k, (px, _) in enumerate(columns) if px <= cx - need / 2), default=0)
                last = min((k for k, (px, _) in enumerate(columns) if px >= cx + need / 2), default=len(columns) - 1)
                under = [v for _, v in columns[first:last + 1]]
                if any(v is None for v in under):                  # never over a hole in the data
                    continue
                floor_y, roof_y = min(v[0] for v in under), max(v[1] for v in under)
                if floor_y - roof_y < thick or (wanted is not None and cx - need / 2 + 8 < columns[0][0]):
                    continue
                score = floor_y - roof_y if wanted is None else -abs(cx - X(wanted))
                if best is None or score > best[0]:
                    best = (score, cx, (floor_y + roof_y) / 2)
            if best:
                ink = s.colour if is_forecast else s.name_ink or (INK if sum(s.colour) > 380 else wx.TXT)
                text(best[1], best[2], name, ink, "mm", True, sz)
    if not curve.legend:                                 # the lines are named at themselves
        for i, s in enumerate(curve.series):
            if i in layers:
                continue
            for name, at, pts, dy, colour, bold in (
                    (s.name, s.name_at, s.points, -14, s.colour, True),
                    (s.forecast_name, s.forecast_name_at, s.forecast, -28, s.forecast_colour or s.colour, False)):
                seen = [(t, v) for t, v in pts if v is not None and inside(t)]
                if not name or at is None or not seen:
                    continue
                half = _text_width(name, size, bold) / 2
                near = [v for t, v in seen if abs(X(t) - X(at)) <= half + 6]
                if near:
                    text(X(at), max(gy0 + size, Y(max(near)) + dy), name[:40], colour, "ms", bold)
    for i, s in enumerate(curve.series):
        seen = [(t, v) for t, v in s.points if v is not None and inside(t)]
        if s.dot and seen and i not in layers:
            ops.append(("circle", X(seen[-1][0]), Y(seen[-1][1]), 6, s.colour))
    if curve.days:
        for at, name in curve.days:
            if not curve.t0 <= at < curve.t1:
                continue
            if at > curve.t0:
                line([(X(at), gy0 - 26), (X(at), gy1)], wx.LABEL, 1.5)
            text(X(at) + 8, gy0 - 8, name.upper(), wx.SOFT, "ls", True, 18)

    # ---- "now" and the value at its head
    current = None
    if curve.series and curve.now is not None and not curve.stacked:
        first = curve.series[0]
        done = [(t, v) for t, v in first.points if t <= curve.now]
        if done and done[-1][1] is not None and curve.now - done[-1][0] <= _gap_of(first.points, curve.max_gap):
            current = done[-1][1]
    if xn is not None:
        line([(xn, gy0 - 6), (xn, gy1 + 4)], wx.TXT, 2)
        if current is not None:
            ops.append(("circle", xn, Y(current), 6, wx.TXT))
        head = curve.head if curve.head is not None else \
            "now" if current is None else _value_text(current, curve.unit, step)
        if head:
            half = _text_width(head, size, True) / 2 + 12
            cx = max(gx0 + half, min(gx1 - half, xn))
            ops.append(("rect", cx - half, gy0 - 34, 2 * half, 30, wx.TXT, 15))
            text(cx, gy0 - 19, head, INK, "mm", True)

    # ---- peak and low
    shown: list[tuple[float, float]] = []
    if curve.stacked and stacked:
        for _, top, _ in layers[stacked[-1]]:
            shown += [(t, v) for t, v in top if v is not None and inside(t)]
    elif curve.series:
        first = curve.series[0]
        shown = [(t, v) for t, v in (*first.points, *first.forecast) if v is not None and inside(t)]
    for wanted, pick, word, up in ((curve.peak, max, "peak", True), (curve.low, min, "low", False)):
        if not (wanted and shown):
            continue
        t, v = pick(shown, key=lambda p: p[1])
        px, py = X(t), Y(v)
        at_t = datetime.fromtimestamp(t, tz)
        when = clock_label(at_t, curve.hour_format)
        if by_day:
            when = f"{at_t:%a} {when}"
        said = _value_text(v, curve.unit, step) if curve.decimals is None else \
            f"{_curve_number(v, curve.decimals)} {curve.unit}".rstrip()
        s = f"{word} {said}  ·  {when}"
        half = _text_width(s, size, True) / 2
        ty = py - 14 if up else py + 28
        if ty > gy1 - 6:
            ty = py - 14
        if ty < gy0 + 18:
            ty = py + 28
        ops.append(("circle", px, py, 5, wx.TXT))
        cx = max(gx0 + half + 4, min(gx1 - half - 4, px))
        if xn is not None and abs(cx - xn) < half + 10:   # beside the "now" line, never struck through by it
            sides = [xn - half - 12, xn + half + 12]
            if px > xn:
                sides.reverse()
            cx = next((v for v in sides if gx0 + half + 4 <= v <= gx1 - half - 4), cx)
        text(cx, ty, s, wx.TXT, "ms", True)
    return ops


def _joined(s: Series, max_gap: float | None) -> Points:
    """The forecast, begun at the last measured value when that one is near."""
    if s.points and s.forecast:
        last = s.points[-1]
        if last[1] is not None and 0 < s.forecast[0][0] - last[0] <= _gap_of(s.points, max_gap):
            return (last, *s.forecast)
    return s.forecast


def _gap_of(points: Points, max_gap: float | None) -> float:
    if max_gap is not None:
        return max_gap
    steps = sorted(b[0] - a[0] for a, b in zip(points, points[1:]) if b[0] > a[0])
    return 2.5 * steps[len(steps) // 2] if steps else 0.0


def _draw_ops(c: wx.C, ops: Sequence[tuple]) -> None:
    for op in ops:
        kind, a = op[0], op[1:]
        if kind == "card":
            x, y, w, h, label, note, level = a
            card(c, x, y, w, h, label, note, level)
        elif kind == "line":
            c.line(list(a[0]), a[1], width=a[2], round_cap=a[3])
        elif kind == "poly":
            c.poly(list(a[0]), a[1])
        elif kind == "rect":
            c.rect(a[0], a[1], a[2], a[3], a[4], r=a[5])
        elif kind == "circle":
            c.circle(a[0], a[1], a[2], fill=a[3])
        elif kind == "glyph":
            sev_glyph(c, *a)
        elif kind != "plot":
            tx, ty, s, size, col, anchor, bold = a
            c.text(tx, ty, s, size, col, anchor=anchor, bold=bold)


def _ops_between(ops: Sequence[tuple], a: float, b: float) -> tuple:
    """What of the steps can be seen between x = ``a`` and ``b``."""
    a, b = a - 8, b + 8
    out: list[tuple] = []
    for op in ops:
        kind = op[0]
        if kind in ("line", "poly"):
            pts = op[1] if kind == "line" else (*op[1], op[1][0])
            seen = tuple((p, q) for p, q in zip(pts, pts[1:]) if min(p[0], q[0]) <= b and max(p[0], q[0]) >= a)
            if seen:
                out.append((kind, seen, *op[2:]))
            continue
        if kind == "card":
            out.append(op)
            continue
        if kind == "plot":                               # says where the axes are, draws nothing
            continue
        if kind == "rect":
            x0, x1 = op[1], op[1] + op[3]
        elif kind == "text":
            tw = _text_width(op[3], op[4], op[7])
            x0 = op[1] - (tw if op[6][0] == "r" else tw / 2 if op[6][0] == "m" else 0)
            x1 = x0 + tw
        else:
            x0, x1 = op[1] - op[3], op[1] + op[3]
        if x0 <= b and x1 >= a:
            out.append(op)
    return tuple(out)


def curve_card(c: wx.C, x: float, y: float, w: float, h: float, label: str | None, curve: Curve,
               note: str | None = None, level: str = "ok", night: bool = False) -> tuple[float, float]:
    """A card with a curve over time: see ``Curve``; from about 200 units high. ``night`` (the red look) gives the
    lines different dashes. Returns the left and right edge of the plot, for what a page lines up with it."""
    ops = _curve_ops(x, y, w, h, label, curve, note, level, night)
    _draw_ops(c, ops)
    return next(((op[1], op[2]) for op in ops if op[0] == "plot"), (x + 24, x + w - 24))


# ---------------------------------------------------------------- the scene base
class PageScene:
    """Base of a full-screen source page. The 1920 x 1080 reference picture is scaled to the display (kept in
    proportion, centred, above the key bar) and drawn again only when ``model`` changes; the alert border, the banner,
    the help list and the key bar are laid over it as on the other scenes. Nothing moves."""

    truecolour = True
    night = False           # the red night look is on (#799): give series that differ by colour alone a second cue
    exact = True            # drawn, no camera noise: every changed pixel is sent (#774)

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", alerts: bool = True, tc: Sequence = (),
                 **_ignored: Any) -> None:
        self.size = (max(16, int(w)), max(16, int(h)))
        self.fmt = fmt
        self.alerts = bool(alerts)
        self.tc = scene_colours(tc)
        self.alert = (0, 0, False, 0)
        self.flash = False
        self.too_small = self.size[0] < MIN_W or self.size[1] < MIN_H
        self.builds = 0
        self._view: Any = None
        self._credit: Any = None
        self._banner: tuple = ()
        self._help: tuple | None = None
        self._hints: tuple = ((), "", "")
        self._base: Image.Image | None = None
        self._base_key: Any = None
        self._model: Any = None
        self._model_key: Any = None
        self._out: Image.Image | None = None
        self._out_key: Any = None

    # ---- the page's own part
    def model(self, view: Any, t: float) -> Hashable:
        raise NotImplementedError

    def draw(self, c: wx.C, model: Any) -> None:
        raise NotImplementedError

    def credit(self, view: Any) -> Any:
        """The ``core.credit.Credit`` the footer prints; None for a page that shows nothing of the credited data."""
        return None if view is None else credit_of(view.facts)

    # ---- inputs (called under the pump lock)
    def palette(self) -> bytes:
        return bytes(768)

    def set_data(self, view: Any) -> None:
        """The ``SourceView`` of the page's source (None: there is no such source)."""
        self._view = view
        self._model_key = None

    def set_alert(self, crit: int, warn: int, muted: bool = False, *, flash: bool = True, unknown: int = 0) -> None:
        self.alert = (int(crit), int(warn), bool(muted), int(unknown))
        self.flash = bool(flash)

    def set_hints(self, items: Any = (), note: str = "", message: str = "") -> None:
        self._hints = (tuple(items), str(note), str(message))

    def set_help(self, rows: Any = None) -> None:
        self._help = tuple(rows) if rows else None

    def set_banner(self, banner: tuple = ()) -> None:
        self._banner = tuple(banner) if banner else ()

    # ---- frames
    def _bar_height(self) -> int:
        h = self.size[1]
        fs = max(13, min(26, round(h / 40)))
        return round(fs * 1.75) + 6 + (max(2, h // 160) if self.alerts else 0)

    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        w, h = self.size[0], max(16, self.size[1] - bar)
        s = min(w / wx.REF_W, h / wx.REF_H)
        pw, ph = max(1, round(wx.REF_W * s)), max(1, round(wx.REF_H * s))
        out = Image.new("RGB", self.size, wx.BG)
        try:
            c = canvas(pw, ph, s)
            c.credit = self._credit
            self.draw(c, model)
            out.paste(c.done(pw, ph), ((w - pw) // 2, (h - ph) // 2))
        except Exception:   # noqa: BLE001 a bug in a card must not stop the pump
            log.exception("page picture failed")
            ImageDraw.Draw(out).text((w // 2, h // 2), "page picture failed", font=font(max(12, h // 30), True),
                                     fill=wx.SOFT, anchor="mm")
        self.builds += 1
        return out

    def render(self, t: float) -> Image.Image:
        from ttywall.render.gfx.studioclock import ClockScene, dash_border   # its overlays (border, banner, help, key bar)

        if self.too_small:
            if self._out is None:
                img = Image.new("RGB", self.size, wx.BG)
                ImageDraw.Draw(img).text((self.size[0] // 2, self.size[1] // 2), "display too small",
                                         font=font(max(10, min(28, self.size[1] // 8)), True), fill=wx.SOFT, anchor="mm")
                self._out = img
            return self._out
        bar = self._bar_height() if any(self._hints) else 0
        if self._model_key != int(t):       # nothing on these pages is finer than a second; the pump asks 15 times a second
            self._model, self._model_key = self.model(self._view, t), int(t)
            self._credit = self.credit(self._view)
        model = self._model
        key = (model, bar, self._credit)
        if self._base is None or key != self._base_key:
            self._base, self._base_key = self._draw_base(model, bar), key
            self._out = None
        border = ClockScene._border_colour(self, t) if self.alerts else None  # type: ignore[arg-type]
        bkey = (self._banner[:5], int(t) % 2 if self._banner[3] else 0) if self._banner else None
        okey = (border, bkey, self._help, self._hints)
        if self._out is not None and okey == self._out_key:
            return self._out
        out = self._base.copy()
        w, h = self.size
        if border is not None:
            d = ImageDraw.Draw(out)
            for i in range(max(2, h // 160)):
                d.rectangle([i, i, w - 1 - i, h - 1 - i], outline=border)
            if self.night and not self.alert[0]:
                dash_border(d, self.size, max(2, h // 160))
        if bkey is not None:
            ClockScene._draw_banner(self, out, bkey[1])  # type: ignore[arg-type]
        if self._help:
            ClockScene._draw_help(self, out)  # type: ignore[arg-type]
        if any(self._hints):
            ClockScene._draw_hints(self, out)  # type: ignore[arg-type]
        self._out, self._out_key = out, okey
        return out


class PartsScene(PageScene):
    """A page made of parts that are drawn again only when their own values change."""

    canvas_class: type[wx.C] = wx.C                 # a page with its own way of drawing text (the word wall, #984)

    def __init__(self, w: int, h: int, **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.drawn: dict[str, int] = {}             # how often each part was drawn
        self._parts: dict[str, tuple[Any, Image.Image]] = {}

    def parts(self, model: Any) -> list[tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]]:
        """``(name, rectangle, key, draw)`` in reference units: a part is drawn again only when its key changes."""
        raise NotImplementedError

    def curve_parts(self, name: str, rect: tuple[int, int, int, int], label: str | None, curve: Curve,
                    note: str | None = None, level: str = "ok",
                    ) -> list[tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]]:
        """A ``curve_card`` as parts for ``parts()``: cut beside the "now" line, so that new values draw only the
        head of the curve again while the axes stay as they are."""
        x, y, w, h = rect
        ops = _curve_ops(x, y, w, h, label, curve, note, level, self.night)
        cuts = [x, x + w]
        if curve.now is not None and curve.t0 <= curve.now <= curve.t1:
            xn = x + w * (curve.now - curve.t0) / max(1.0, curve.t1 - curve.t0)
            a, b = int((xn - 140) // 96) * 96, int((xn + 140) // 96 + 1) * 96        # the cuts move seldom
            cuts = [x, *(v for v in (a, b) if x + 48 < v < x + w - 48), x + w]
        out = []
        for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
            def draw(c: wx.C) -> None:
                _draw_ops(c, ops)

            draw.overlap = True  # type: ignore[attr-defined]
            out.append((f"{name}.{i}", (a, y, b - a, h), (a, b, _ops_between(ops, a, b)), draw))
        return out

    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        w, h = self.size[0], max(16, self.size[1] - bar)
        s = min(w / wx.REF_W, h / wx.REF_H)
        ox = (w - max(1, round(wx.REF_W * s))) // 2
        oy = (h - max(1, round(wx.REF_H * s))) // 2
        ss = 3 if s <= 1.01 else 2
        out = Image.new("RGB", self.size, wx.BG)
        for name, rect, key, draw in self.parts(model):
            x, y, rw, rh = rect
            x0, y0, x1, y1 = round(x * s), round(y * s), round((x + rw) * s), round((y + rh) * s)
            hit = self._parts.get(name)
            full = (key, bar, self._credit)
            if hit is None or hit[0] != full:
                pw, ph = max(1, x1 - x0), max(1, y1 - y0)
                try:
                    # a slice of a card (``overlap``) is drawn with a margin on the picture's own pixels and cut, so
                    # that the slices meet without a seam
                    m = 6 if getattr(draw, "overlap", False) else 0
                    origin, size = (((x0 - m) / s, (y0 - m) / s), ((pw + 2 * m) / s, (ph + 2 * m) / s)) if m else \
                        ((x, y), (rw, rh))
                    c = self.canvas_class(scale=s * ss / wx.SS, origin=origin, size=size, bg=wx.BG)
                    c.credit = self._credit
                    draw(c)
                    img = c.done(pw + 2 * m, ph + 2 * m)
                    hit = (full, img.crop((m, m, m + pw, m + ph)) if m else img)
                except Exception:   # noqa: BLE001 a bug in one card must not stop the pump
                    log.exception("page picture: the %s part failed", name)
                    hit = (full, Image.new("RGB", (pw, ph), wx.CARD))
                self._parts[name] = hit
                self.drawn[name] = self.drawn.get(name, 0) + 1
            out.paste(hit[1], (ox + x0, oy + y0))
        self.builds += 1
        return out
