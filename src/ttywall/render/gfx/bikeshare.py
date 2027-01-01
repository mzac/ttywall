"""The Bike share page (#821, scene ``bikeshare``): the nearest station large and the others under it, each with its
docks as a row of dots (e-bike, bike, free dock, out of order: told apart by shape as well as colour) and the counts
at the right. The values come from ``render/bikesharemodel.py``. Pillow only, no I/O."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Hashable

from ttywall.render import bikesharemodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

EBIKE = wx.SUN
BIKE = wx.HUMID                          # identity colours: neither is a state
TOP, BOTTOM, GAP = 124, 1040, 12
FIRST_H, ROW_H = 234, 158
NOTE = 130                               # room for "one dot = N"


def bolt(c: wx.C, cx: float, cy: float, s: float) -> None:
    c.poly([(cx + s * .12, cy - s * .5), (cx - s * .30, cy + s * .08), (cx - s * .02, cy + s * .08),
            (cx - s * .12, cy + s * .5), (cx + s * .30, cy - s * .08), (cx + s * .02, cy - s * .08)], P.INK)


def dot(c: wx.C, cx: float, cy: float, d: float, kind: str, bg: Any = wx.CARD) -> None:
    r = d / 2
    if kind == "ebike":
        c.circle(cx, cy, r, fill=EBIKE)
        bolt(c, cx, cy, d * 0.62)
    elif kind == "bike":
        c.circle(cx, cy, r, fill=BIKE)
    elif kind == "broken":
        col = wx.mix(wx.LABEL, bg, 0.45)
        c.circle(cx, cy, r - d * .04, fill=bg, outline=col, width=d * .07)
        k = r * 0.34
        c.line([(cx - k, cy - k), (cx + k, cy + k)], col, width=d * .08)
        c.line([(cx - k, cy + k), (cx + k, cy - k)], col, width=d * .08)
    else:
        c.circle(cx, cy, r - d * .04, fill=bg, outline=wx.mix(wx.LABEL, bg, 0.25), width=d * .08)


def kinds_of(r: M.Row, per: int = 1) -> list[str]:
    """The dots of a station, ``per`` docks or bikes to a dot; a group that is not empty keeps one dot at least.
    The feed does not say which dock holds what: they are ordered by kind."""
    ebikes = min(r.ebikes or 0, r.bikes or 0)
    groups = (("ebike", ebikes), ("bike", (r.bikes or 0) - ebikes), ("broken", r.broken), ("dock", r.docks or 0))
    return [kind for kind, n in groups for _ in range(math.ceil(n / per))]


def plan(r: M.Row, room: float, d: float, pitch: float) -> tuple[list[str], int, float, float, int]:
    """``(dots, rows, diameter, pitch, docks per dot)`` for a rack in ``room`` units: full size, then smaller, then
    two rows, then one dot for several (said behind the dots, for which ``NOTE`` units are kept)."""
    dots = kinds_of(r)
    n = len(dots)
    fit = lambda p: max(1, int((room - p * 0.75) // p) + 1)  # noqa: E731
    if n <= fit(pitch):
        return dots, 1, d, pitch, 1
    small = pitch * 0.72
    if n <= fit(small):
        return dots, 1, d * 0.72, room / n, 1
    p = pitch * 0.62
    per = 1
    while len(dots) > 2 * fit(p):
        if per == 1:
            room -= NOTE
        per += 1
        dots = kinds_of(r, per)
    return dots, 2, d * 0.6, p, per


def rack(c: wx.C, x: float, cy: float, room: float, r: M.Row, d: float, pitch: float) -> None:
    dots, rows, d, pitch, per = plan(r, room, d, pitch)
    across = math.ceil(len(dots) / rows)
    for i, kind in enumerate(dots):
        row, col = divmod(i, max(1, across))
        dot(c, x + d / 2 + col * pitch, cy + (row - (rows - 1) / 2) * pitch, d, kind)
    if per > 1:
        c.text(x + across * pitch + 8, cy + 5, f"one dot = {per}", 16, wx.LABEL)


def number(c: wx.C, right: float, y: float, n: int | None, word: str, size: float, warn: bool,
           sub: str = "") -> None:
    """A big count that ends at ``right`` with its word behind it. Not reported: a dash, never 0."""
    ws = max(15, size * 0.30)
    ww = c.tw(word, ws)
    c.text(right, y, word, ws, wx.LABEL, anchor="rs")
    col = wx.DIM if n is None else wx.AMBER if warn else wx.TXT
    c.text(right - ww - size * .10, y, "–" if n is None else str(n), size, col, anchor="rs")
    if sub:
        c.text(right, y + ws * 1.25, sub, max(15, ws * .8), wx.SOFT, anchor="rs")


def age_text(seconds: float) -> str:
    if seconds < 10:
        return "just now"
    if seconds < 60:
        return f"{int(seconds) // 10 * 10} s ago"
    return f"{int(seconds) // 60} min ago"


def walk_text(r: M.Row, long: bool = False) -> str:
    if r.metres is None:
        return ""
    far = f"{r.metres} m" if r.metres < 1000 else f"{r.metres / 1000:.1f} km"
    return f"{r.walk_min} min{' walk' if long else ''}  ·  {far}"


class BikeshareScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "UTC",
                 hour_format: str = "inherit", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Bikes nearby"
        self.tz = M.zone(str(tz))
        self.hour_format = "12h" if hour_format == "12h" else "24h"

    def model(self, view: Any, t: float) -> Hashable:
        m = M.model(view, t)
        warn = tuple(("warn", i.title) for i in (view.items if view is not None and not m.old else ())
                     if i.severity.label == "warn")[:4]
        age = age_text(max(0, t - m.updated)) if m.rows else ""
        return m, warn, age, int(t // 60)

    def parts(self, model: Any) -> list:
        m, warn, age, minute = model
        now = minute * 60.0
        out = [("head", (0, 0, 1920, 116), (m.reason, m.old, m.system, age, warn, minute),
                lambda c: self._head(c, m, warn, age, now)),
               ("foot", (0, 1048, 1920, 32), (bool(m.rows), tuple(r.metres is None for r in m.rows)),
                lambda c: self._foot(c, m))]
        if not m.rows:
            out.append(("empty", (32, TOP, 1856, BOTTOM - TOP), m.reason, lambda c: self._empty(c, m)))
            return out
        first, rest = m.rows[0], m.rows[1:8]
        near = first.metres is not None
        out.append(("s0", (32, TOP, 1856, FIRST_H), (first, m.old, near),
                    lambda c: self._first(c, m, first, near)))
        if rest:
            top = TOP + FIRST_H + GAP
            h = min(ROW_H, (BOTTOM - top - GAP * (len(rest) - 1)) // len(rest))
            for i, r in enumerate(rest):
                y = top + i * (h + GAP)
                out.append((f"s{i + 1}", (32, y, 1856, h), (r, m.old, y, h),
                            lambda c, r=r, y=y, h=h: self._row(c, m, r, y, h)))
        return out

    # ---- parts
    def _head(self, c: wx.C, m: M.Model, warn: tuple, age: str, now: float) -> None:
        when = datetime.fromtimestamp(now, self.tz)
        bad = m.old or m.reason
        info = "  ·  ".join(x for x in (m.system, age) if x)
        alarms = [("unknown", bad)] if bad else list(warn)
        P.header(c, self.title, P.clock_label(when, self.hour_format), f"{when:%A}", f"{when.day} {when:%B} {when.year}",
                 live=not bad, live_word=bad, info=info, alarms=alarms, quiet="")
        if not m.rows or m.old:
            return
        x = 48.0
        kinds = [("ebike", "e-bike")] if any(r.ebikes is not None for r in m.rows) else []
        kinds += [("bike", "bike"), ("dock", "free dock")]
        if any(r.broken for r in m.rows):
            kinds.append(("broken", "out of order"))
        strip = wx.mix(wx.BG, wx.CARD, 0.5)                  # the header strip
        for kind, word in kinds:
            dot(c, x + 11, 89, 22, kind, strip)
            c.text(x + 30, 96, word, 20, wx.SOFT)
            x += 30 + c.tw(word, 20) + 34

    def _foot(self, c: wx.C, m: M.Model) -> None:
        if not m.rows:
            P.footer(c, "Bikes and docks from a bike share system's public GBFS feed")
            return
        notes = ["free-floating bikes are not shown"]
        if any(r.metres is not None for r in m.rows):
            notes.insert(0, "distances in a straight line from your place, rounded")
        if len(m.rows) > 8:
            notes.append(f"+{len(m.rows) - 8} more stations")
        P.footer(c, "  ·  ".join(notes))

    def _empty(self, c: wx.C, m: M.Model) -> None:
        P.card(c, 32, TOP, 1856, BOTTOM - TOP, "Bike share", level="unknown")
        P.sev_glyph(c, 960, 520, 60, "unknown")
        c.text(960, 620, P.fit(c, (m.reason or "waiting for data").capitalize(), 40, 1600, True), 40, wx.TXT,
               anchor="ms", bold=True)

    def _level(self, m: M.Model, r: M.Row) -> str:
        if m.old or r.mark in ("silent", "missing", "closed"):
            return "unknown"
        return "warn" if r.mark in M.WARNINGS else "ok"

    def _mark(self, c: wx.C, m: M.Model, r: M.Row, x: float, y: float) -> None:
        """The pill of a station that is empty, full or closed, and since when."""
        if m.old or not r.mark:
            return
        w = P.badge(c, x, y, self._level(m, r), r.word, 15)
        note = ""
        if r.mark == "silent" and r.reported is not None:
            day = datetime.fromtimestamp(r.reported, self.tz)        # a day old or more: the hour alone says nothing
            note = f"since {day.day} {day:%b}"
        elif r.mark in ("empty", "full") and r.since is not None:
            note = f"{r.mark} since {M.clock(r.since, self.tz, self.hour_format)}"
        if note:
            c.text(x + w + 18, y + 7, note, 20, wx.LABEL)

    def _counts(self, c: wx.C, m: M.Model, r: M.Row, y: float, size: float, right_bikes: float, word: str,
                subs: bool) -> None:
        electric = f"{r.ebikes} electric" if subs and r.ebikes else ""
        if subs and max(r.bikes or 0, r.docks or 0) > 99:          # the large sizes have room for two digits
            size *= 0.72 if max(r.bikes or 0, r.docks or 0) < 1000 else 0.55
        number(c, right_bikes, y, r.bikes, "bikes", size, r.mark in ("empty", "few_bikes"), electric)
        number(c, 1860, y, r.docks, word, size, r.mark in ("full", "few_docks"))

    def _first(self, c: wx.C, m: M.Model, r: M.Row, near: bool) -> None:
        x, y = 32, TOP
        P.card(c, x, y, 1856, FIRST_H, "Nearest" if near else None, level=self._level(m, r))
        c.text(x + 26, y + 100, P.fit(c, r.name, 64, 900, True), 64, wx.TXT, bold=True)
        walk = walk_text(r, True)
        if walk:
            c.text(x + 28, y + 140, walk, 28, wx.SOFT)
        if m.old:
            c.text(x + 28, y + 196, "No current counts", 30, wx.LABEL)
            return
        self._counts(c, m, r, y + 112, 120, 1420, "free docks", True)
        trend = ""
        if r.trend:
            n, at = r.trend
            trend = f"{abs(n)} {'more' if n > 0 else 'fewer'} bikes than at {M.clock(at, self.tz, self.hour_format)}"
            c.text(1860, y + 206, trend, 26, wx.SOFT, anchor="rs")
        if r.mark:
            self._mark(c, m, r, x + 28 + (c.tw(walk, 28) + 28 if walk else 0), y + 133)
        rack(c, x + 28, y + 190, 1790 - (c.tw(trend, 26) if trend else 0) - 40, r, 44, 54)

    def _row(self, c: wx.C, m: M.Model, r: M.Row, y: float, h: float) -> None:
        x = 32
        P.card(c, x, y, 1856, h, level=self._level(m, r))
        tall = h >= 130
        size = 76 if tall else max(44, h * 0.55)
        ns = max(26, c.fit(r.name, 42 if tall else 30, 374, True))        # smaller before it is cut
        c.text(x + 26, y + (64 if tall else h * 0.48), P.fit(c, r.name, ns, 376, True), ns, wx.TXT, bold=True)
        walk = walk_text(r)
        if tall:
            if walk:
                c.text(x + 28, y + 102, walk, 24, wx.LABEL)
            self._mark(c, m, r, x + 28, y + 132)
        elif r.mark and not m.old:
            P.badge(c, x + 28, y + h * 0.75, self._level(m, r), r.word, 15)
        elif walk:
            c.text(x + 28, y + h * 0.82, walk, 20, wx.LABEL)
        if m.old:
            c.text(1860, y + h / 2 + 8, "no current counts", 24, wx.LABEL, anchor="rs")
            return
        self._counts(c, m, r, y + (102 if tall else h / 2 + size * 0.36), size, 1640, "docks", tall)
        rack(c, 452, y + h / 2, 980, r, 30 if tall else 26, 36 if tall else 31)
