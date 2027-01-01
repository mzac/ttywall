"""The River levels page (#810, scene ``rivers``): a staff gauge with the water line and the level as one large number,
the last days on the curve card with the typical range, and the other gauges as small cards in river order. The blues
say water, never how it is: amber and red stay for state, and the page must not read as a flood warning. The values come
from ``render/riversmodel.py``. Pillow only, no I/O."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Callable, Hashable, Sequence

from ttywall.render import riversmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

LINE = (104, 204, 255)           # the water line (the tide page's blues)
WATER, WATER_DEEP = (24, 86, 134), (18, 64, 104)
BED = (46, 42, 40)
BOARD, BOARD_INK = (228, 226, 214), (22, 26, 34)
POST = (56, 62, 76)
NOTE = "information only: not a flood warning and not for safety decisions"
Part = tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]
Box = tuple[float, float, float, float]          # x0, y0, x1, y1
ROW_Y, ROW_H = 610, 430


def arrow(c: wx.C, cx: float, cy: float, s: float, trend: str, col: tuple) -> None:
    """A block arrow up or down, a level bar for steady."""
    if trend == "steady":
        c.rect(cx - s * 0.4, cy - s * 0.11, s * 0.8, s * 0.22, col, r=s * 0.06)
        return
    k = 1 if trend == "rising" else -1
    w = s * 0.5
    c.poly([(cx, cy - k * s / 2), (cx - w, cy), (cx - w * 0.42, cy), (cx - w * 0.42, cy + k * s / 2),
            (cx + w * 0.42, cy + k * s / 2), (cx + w * 0.42, cy), (cx + w, cy)], col)


def fit_caps(c: wx.C, s: str, size: float, room: float, bold: bool = True) -> str:
    """``s`` in capitals, cut to ``room`` as ``C.caps`` draws it (its letters stand 0.14 of the size apart)."""
    s = s.upper()
    wide = lambda t: c.tw(t, size, bold) + 0.14 * size * len(t)  # noqa: E731
    if wide(s) <= room:
        return s
    while s and wide(s.rstrip() + "…") > room:
        s = s[:-1]
    return s.rstrip() + "…" if s else ""


def _number(v: float) -> str:
    return f"{v:g}".replace("-", "−")


def staff(c: wx.C, x: float, w: float, board: M.Board, y_of: Callable[[float], float], water: float | None) -> None:
    """The staff gauge from ``board.lo`` to ``board.hi``: E marks in tenths of a major step, a side per step, the part
    under water tinted."""
    yt, yb = y_of(board.hi), y_of(board.lo)
    yw = yb if water is None else max(yt, min(yb, y_of(water)))
    c.rect(x - 7, yt - 16, w + 14, yb - yt + 16, POST, r=6)
    cell = board.major / 10
    count = int(round((board.hi - board.lo) / cell))
    px = (yb - yt) / max(1, count)
    for wet in (False, True):
        y0, y1 = (yw, yb) if wet else (yt, yw)
        if y1 - y0 < 0.5:
            continue
        ink = wx.mix(BOARD_INK, WATER_DEEP, 0.35) if wet else BOARD_INK
        c.rect(x, y0, w, y1 - y0, wx.mix(BOARD, WATER, 0.62) if wet else BOARD)
        for d in range(count):
            low = board.lo + d * cell
            ya, yz = y_of(low + cell), y_of(low)
            if yz <= y0 or ya >= y1 or d % 2:
                continue
            left = math.floor(low / board.major + 1e-6) % 2 == 0
            bx = x if left else x + w * 0.56
            c.rect(bx, max(ya, y0), w * 0.14, min(yz, y1) - max(ya, y0), ink)
            for k in (0, 2, 4):
                ta = ya + px * k / 5
                a, b = max(ta, y0), min(ta + px / 5, y1)
                if b > a:
                    c.rect(bx, a, w * 0.44, b - a, ink)
        half = abs(board.major - 1) < 1e-9
        for n in range(math.floor(board.lo / board.major), math.ceil(board.hi / board.major) + 1):
            for value, word, size, dy in ((n * board.major, _number(n * board.major), 50, -6),
                                          ((n + 0.5) * board.major, "5" if half else "", 24, -4)):
                if not word or not board.lo < value < board.hi or (value == 0 and board.lo == 0):
                    continue
                size *= 1.0 if len(word) < 2 else 0.74 if len(word) == 2 else 0.54 if len(word) == 3 else 0.42    # inside the board
                base = y_of(value) + dy               # above its line, beside the marks of the step over it
                if not y0 + size * 0.75 <= base <= y1:
                    continue
                left = n % 2 == 0
                c.text(x + w * 0.74 if left else x + w * 0.26, base, word, size, ink, anchor="ms", bold=True)
    c.rect(x, yt, w, yb - yt, None, outline=POST, width=2)


def _hline(c: wx.C, y: float, x0: float, x1: float, boxes: Sequence[Box], col: tuple, width: float,
           dash: bool) -> None:
    """A level line that stops short of the words it would cross."""
    pieces = [(x0, x1)]
    for a, top, b, bottom in boxes:
        if not top - 2 <= y <= bottom + 2:
            continue
        pieces = [(p, q) for u, v in pieces for p, q in ((u, min(v, a - 10)), (max(u, b + 10), v)) if q - p > 60]
    for u, v in pieces:
        if dash:
            P.dashed(c, [(u, y), (v, y)], col, width, 10, 7)
        else:
            c.line([(u, y), (v, y)], col, width=width, round_cap=False)


def board_card(c: wx.C, m: M.Model, g: M.Gauge, x: float, y: float, w: float, h: float) -> None:
    P.card(c, x, y, w, h, level="unknown" if g.old or g.level is None else "ok")
    yt, yb = y + 84, y + h - 62
    b = g.board
    y_of = lambda v: yb - (yb - yt) * (v - b.lo) / (b.hi - b.lo)  # noqa: E731
    water = (lambda col: wx.mix(col, wx.CARD, 0.5)) if g.old else (lambda col: col)
    yw = yb if g.level is None else max(yt, min(yb, y_of(g.level)))
    if g.level is not None:
        c.rect(x + 1, yw, w - 2, y + h - yw - 1, water(WATER), r=13)
        c.rect(x + 1, yw, w - 2, min(30.0, yb - yw), water(WATER))
        yd = yw + (yb - yw) * 0.5
        swell = min(9.0, (yb - yw) * 0.5)         # never above the water line
        wave = [(x + 1 + i * (w - 2) / 60, yd + swell * math.sin(i / 60 * 5 * math.pi)) for i in range(61)]
        c.poly(wave + [(x + w - 1, yb + 8), (x + 1, yb + 8)], water(WATER_DEEP))
    c.rect(x + 1, yb, w - 2, y + h - yb - 1, BED, r=13)
    c.rect(x + 1, yb, w - 2, 20, BED)

    hx, right = x + 264, x + w - 22
    room = right - hx
    texts: list[tuple[float, float, str, float, tuple, bool]] = []        # x, baseline, words, size, colour, bold
    boxes: list[Box] = []

    def words(tx: float, base: float, s: str, size: float, col: tuple, bold: bool = False) -> float:
        s = P.fit(c, s, size, right - tx, bold)
        width = c.tw(s, size, bold)
        texts.append((tx, base, s, size, col, bold))
        boxes.append((tx, base - size * 0.8, tx + width, base + size * 0.22))
        return width

    arrow_at = None
    ink = wx.LABEL if g.old else wx.TXT
    if g.level is None:
        words(hx, y + 126, "NO READING", 52, wx.LABEL, True)
        words(hx, y + 322, "–", 160, wx.DIM)
        words(hx, y + 380, g.error or "this gauge has sent nothing", 26, wx.SOFT)
    else:
        if g.old:
            words(hx, y + 126, "OLD READING", 48, wx.LABEL, True)
        elif g.trend:
            arrow_at = (hx + 34, y + 104)
            boxes.append((hx, y + 68, hx + 70, y + 140))
            words(hx + 84, y + 126, g.word, 60, wx.TXT, True)
        size = 160.0
        while size > 80 and c.tw(g.text, size) + c.tw(g.unit, 52) + 8 > room:
            size -= 6
        wn = words(hx - 6, y + 322, g.text, size, ink)
        words(hx + wn + 2, y + 322, g.unit, 52, wx.LABEL)
        if g.old:
            words(hx, y + 380, f"as of {g.when}", 40, wx.SOFT, True)
            words(hx, y + 422, "not the level now", 24, wx.SOFT)
        else:
            if g.rate:
                words(hx, y + 380, g.rate, 40, LINE, True)
            if g.sentence:
                words(hx, y + 422, g.sentence, 24, wx.SOFT if g.sentence.startswith("within") else wx.TXT)
        top = min(max(yw + 46, y + 480), yb - 252)
        if top - 24 < yw < top + 110:      # the water line would run through the flow: above it instead
            top = max(y + 480, yw - 130)
        pale = wx.mix(LINE, wx.TXT, 0.35)
        if g.flow:
            texts.append((hx, top, "", 17, pale, True))
            boxes.append((hx, top - 16, hx + 90, top + 6))
            wn = words(hx, top + 92, g.flow, 88, wx.TXT)
            words(hx + wn + 12, top + 92, "m³/s", 36, pale)
        if g.week_low is not None:
            words(hx, top + 196, f"lowest this week  {M.fmt_level(g.week_low, g.unit)} {g.unit}", 24, pale)
            words(hx, top + 228, g.week_low_when, 22, wx.mix(LINE, wx.TXT, 0.2))

    # reference lines: the typical range, marks (yours, the provider's by its name) and the record
    refs: list[tuple[float, str, tuple]] = []
    if g.typical:
        refs += [(g.typical[1], f"typical high  {M.fmt_level(g.typical[1], g.unit)} {g.unit}", wx.LABEL),
                 (g.typical[0], f"typical low  {M.fmt_level(g.typical[0], g.unit)} {g.unit}", wx.mix(LINE, WATER, 0.25))]
    refs += [(v, f"{name}  {M.fmt_level(v, g.unit)} {g.unit}", wx.SOFT) for v, name, own in g.marks]
    if g.record is not None:
        year = f"  ·  {g.record_year}" if g.record_year else ""
        refs.append((g.record, f"highest on record  {M.fmt_level(g.record, g.unit)} {g.unit}{year}", wx.LABEL))
    labels: list[Box] = []
    for value, label, col in refs:
        if not b.lo <= value <= b.hi:
            continue
        yy = y_of(value)
        _hline(c, yy, x + 250, right - 2, boxes, col, 2, True)
        label = P.fit(c, label, 20, room)
        width = c.tw(label, 20)
        for base in (yy + 24, yy - 8):
            box = (right - width, base - 16, right, base + 4)
            if not overlaps(box, [*boxes, *labels]) and base < yb - 4:
                c.text(right, base, label, 20, col, anchor="rs")
                labels.append(box)
                break
    if g.typical:
        bx = x + 226
        lo_y, hi_y = (max(yt, min(yb, y_of(v))) for v in g.typical)
        c.line([(bx, hi_y), (bx, lo_y)], wx.SOFT, width=5, round_cap=False)
        for yy in (hi_y, lo_y):
            c.line([(bx - 8, yy), (bx + 14, yy)], wx.SOFT, width=3, round_cap=False)
    staff(c, x + 82, 120, b, y_of, g.level)
    if g.level is not None:
        _hline(c, yw, x + 1, x + w - 1, boxes, wx.UNKNOWN if g.old else LINE, 4, False)

    c.caps(hx, y + 40, fit_caps(c, g.name, 17, room - 60), 17, wx.SOFT)
    c.caps(right, y + 40, "old" if g.old else "now", 13, wx.DIM, anchor="r", bold=False)
    if arrow_at:
        arrow(c, *arrow_at, 70, g.trend, LINE)
    for tx, base, s, size, col, bold in texts:
        if s:
            c.text(tx, base, s, size, col, bold=bold)
        else:
            c.caps(tx, base, "Flow", size, col)
    if g.datum:
        foot = f"{g.unit} above the station's datum"
    elif b.lo == 0:
        foot = f"0 {g.unit} = gauge zero"
    else:
        foot = f"the board starts at {_number(b.lo)} {g.unit}"
    c.text(x + 34, y + h - 24, P.fit(c, foot, 17, w - 68), 17, wx.LABEL)


def overlaps(a: Box, boxes: Sequence[Box]) -> bool:
    return any(a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1] for b in boxes)


def curve_of(m: M.Model) -> P.Curve:
    g = m.focal
    assert g is not None
    now = m.now // 300 * 300                 # the "now" line moves every 5 minutes
    t0 = now - m.days * 86400
    band = () if not g.typical else ((t0, *g.typical), (now, *g.typical))
    head = "old data" if g.old else f"{g.text} {g.unit}"
    end = max(now, m.history[-1][0]) if m.history else now
    return P.Curve((P.Series(m.history, wx.LABEL if g.old else LINE),), t0, end, unit=g.unit, tz=m.tz,
                   hour_format=m.hour_format, now=end, band=band, low=True, fill=True, head=head,
                   marks=tuple((v, name) for v, name, _ in g.marks), empty="No readings in this time",
                   decimals=M.UNITS.get(g.unit, M.UNITS["m"])[1])


def curve_part(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float, night: bool = False) -> None:
    g = m.focal
    assert g is not None
    change = g.change_24h
    wide = c.tw(change, 24, True) if change else 0.0
    label = P.fit(c, f"{g.name}  ·  last {m.days} days".upper(), 15, w - wide - 90, True)
    P.curve_card(c, x, y, w, h, label, curve_of(m), level="unknown" if g.old else "ok", night=night)
    if change:
        c.text(x + w - 22, y + 36, change, 24, wx.TXT, anchor="rs", bold=True)


def tile(c: wx.C, g: M.Gauge, x: float, y: float, w: float, h: float) -> None:
    P.card(c, x, y, w, h, level="unknown" if g.old or g.level is None else "ok")
    name = fit_caps(c, g.name, 15, w - 44)
    used = c.caps(x + 22, y + 32, name, 15)
    river = fit_caps(c, g.river, 13, w - used - 62, bold=False)
    if river and len(river) > 3:
        c.caps(x + w - 20, y + 32, river, 13, wx.DIM, anchor="r", bold=False)
    cx, cw, y0, y1 = x + 30, 62, y + 74, y + h - 44
    b = g.board
    y_of = lambda v: y1 - (y1 - y0) * (max(b.lo, min(b.hi, v)) - b.lo) / (b.hi - b.lo)  # noqa: E731
    c.rect(cx, y0, cw, y1 - y0, (30, 37, 50), r=6)
    if g.level is not None:
        water = wx.mix(WATER, wx.CARD, 0.5) if g.old else WATER
        c.rect(cx, y_of(g.level), cw, y1 - y_of(g.level), water, r=6)
        c.rect(cx, y_of(g.level), cw, min(8.0, y1 - y_of(g.level)), water)
    for n in range(int(round((b.hi - b.lo) / b.major)) * 2 + 1):
        v, major = b.lo + n * b.major / 2, n % 2 == 0
        c.line([(cx, y_of(v)), (cx + (26 if major else 14), y_of(v))], wx.SOFT if major else wx.LABEL, width=2,
               round_cap=False)
        if major and b.lo < v < b.hi:
            c.text(cx + cw - 6, y_of(v), _number(v), 16, wx.SOFT, anchor="rm", bold=True)
    if g.level is not None:
        c.line([(cx - 4, y_of(g.level)), (cx + cw + 4, y_of(g.level))], wx.UNKNOWN if g.old else LINE, width=4,
               round_cap=False)
    if g.typical:
        bx = cx + cw + 16
        c.line([(bx, y_of(g.typical[1])), (bx, y_of(g.typical[0]))], wx.SOFT, width=4, round_cap=False)
        for v in g.typical:
            c.line([(bx - 6, y_of(v)), (bx + 8, y_of(v))], wx.SOFT, width=2.5, round_cap=False)
    tx = x + 140
    room = x + w - 16 - tx
    size = 66.0
    while size > 36 and c.tw(g.text, size) + c.tw(g.unit, 26) + 6 > room:
        size -= 4
    wn = c.text(tx, y + 160, g.text, size, wx.LABEL if g.old else wx.TXT if g.level is not None else wx.DIM)
    if g.level is not None:
        c.text(tx + wn + 6, y + 160, g.unit, 26, wx.LABEL)
    if g.level is None:
        c.text(tx, y + 228, "NO READING", 28, wx.LABEL, bold=True)
        c.text(tx, y + 274, P.fit(c, g.error, 20, room), 20, wx.SOFT)
        return
    if g.old:
        c.text(tx, y + 228, "OLD", 32, wx.LABEL, bold=True)
        c.text(tx, y + 274, P.fit(c, f"as of {g.when}", 24, room), 24, wx.SOFT)
        c.text(tx, y + 318, "not the level now", 20, wx.SOFT)
        return
    if g.trend:
        arrow(c, tx + 16, y + 216, 40, g.trend, LINE)
        c.text(tx + 44, y + 228, g.word, 32, wx.TXT, bold=True)
        c.text(tx, y + 274, P.fit(c, g.rate, 24, room), 24, LINE if g.trend != "steady" else wx.SOFT)
    if g.sentence:
        first, _, last = g.sentence.partition(" the ")
        c.text(tx, y + 318, f"{first} the", 20, wx.SOFT)
        c.text(tx, y + 344, last, 20, wx.SOFT)
    c.text(tx, y + h - 30, P.fit(c, f"reading {g.when}", 17, room), 17, wx.LABEL)


def header_part(c: wx.C, m: M.Model) -> None:
    d = datetime.fromtimestamp(m.now, M.zone(m.tz))
    P.header(c, m.title, P.clock_label(d, m.hour_format), f"{d:%A}", f"{d.day} {d:%B %Y}", live=m.live,
             live_word=m.live_word, info=m.info, strip=m.strip, alarms=m.pills)


class RiversScene(P.PartsScene):
    """The full-screen River levels page."""

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", alerts: bool = True, tc: Sequence = (),
                 **options: Any) -> None:
        super().__init__(w, h, fmt=fmt, alerts=alerts, tc=tc)
        self.options = {**options, "alerts": bool(alerts)}

    def model(self, view: Any, t: float) -> M.Model:
        return M.build(view, t, self.options)

    def parts(self, m: M.Model) -> list[Part]:
        d = datetime.fromtimestamp(m.now, M.zone(m.tz))
        head: Part = ("header", (0, 0, 1920, 116), (P.clock_label(d, m.hour_format), d.date(), m.title, m.info, m.live,
                                                   m.live_word, m.strip, m.pills), lambda c: header_part(c, m))
        note = NOTE + (f"  ·  {m.more} more gauge{'s' if m.more != 1 else ''} not shown" if m.more else "")
        tail: Part = ("footer", (0, 1044, 1920, 36), (note,), lambda c: P.footer(c, note))
        g = m.focal
        if g is None:
            def empty(c: wx.C) -> None:
                P.card(c, 32, 124, 1856, 916, "River levels", level="unknown")
                P.sev_glyph(c, 960, 500, 64, "unknown")
                reason = m.reason[:1].upper() + m.reason[1:]
                c.text(960, 610, P.fit(c, reason, 40, 1700, True), 40, wx.TXT, anchor="ms", bold=True)
                c.text(960, 660, "The levels are shown as soon as the source delivers them.", 22, wx.LABEL,
                       anchor="ms")

            return [head, ("empty", (32, 124, 1856, 916), (m.reason,), empty), tail]
        ch = 470 if m.others else 916
        # "now" moves on the curve every 5 minutes
        out = [head,
               ("board", (32, 124, 700, 916), (g,), lambda c: board_card(c, m, g, 32, 124, 700, 916)),
               ("curve", (748, 124, 1140, ch), (g, m.history, m.now // 300, m.days, m.tz, m.hour_format, self.night),
                lambda c: curve_part(c, m, 748, 124, 1140, ch, self.night))]
        n = len(m.others)
        for i, other in enumerate(m.others):
            width = (1140 - 16 * (n - 1)) // n
            x = 748 + i * (width + 16)
            out.append((f"tile{i}", (x, ROW_Y, width, ROW_H), (other,),
                        lambda c, o=other, x=x, width=width: tile(c, o, x, ROW_Y, width, ROW_H)))
        out.append(tail)
        return out
