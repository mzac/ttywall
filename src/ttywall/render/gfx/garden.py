"""The Field and garden page (#817, scene ``garden``): the soil under the grass as layers coloured by their moisture
with the temperature through them, beside it the water balance and the coming night, below the dry and calm hours and
the growing degree days. The browns and slate blue of the soil say how wet it is, never how good: amber and red stay
for state. The values come from ``render/gardenmodel.py``. Pillow only, no I/O."""
from __future__ import annotations

import random
from datetime import datetime
from typing import Any, Callable, Hashable, Sequence

from ttywall.render import gardenmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

# identity colours of the approved mockup (#817)
SKY = (24, 34, 52)
GRASS, BLADE, LEAF = (74, 120, 70), (88, 140, 80), (112, 164, 98)
ROOT, CARROT = (214, 200, 176), (226, 214, 190)
T_LINE = (255, 138, 108)                 # the soil temperature
CASING = (10, 13, 19)
EVAPORATED = (222, 178, 118)
MOIST = ((10, (164, 128, 84)), (18, (128, 98, 68)), (25, (96, 78, 66)), (32, (66, 68, 84)), (40, (48, 62, 96)))
SHARE = (0.0, 0.21, 0.45, 0.71, 1.0)     # the layers' share of the height: not to scale, so each has room
Part = tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]


def soil_colour(moisture: float | None) -> tuple:
    return wx.CARD if moisture is None else wx.scale_col(MOIST, moisture)


def plants(c: wx.C, x: float, y: float) -> None:
    """A lettuce, a carrot and a tall plant with deep roots on the ground line ``y``: decoration only."""
    for a in (-52, -26, 0, 26, 52):
        c.poly([(x + 253, y), wx.pol(x + 260, y, 40, a), (x + 267, y)], LEAF)
    c.ellipse(x + 260, y - 14, 24, 16, fill=wx.mix(LEAF, wx.TXT, 0.15))
    c.line([(x + 260, y), (x + 254, y + 30), (x + 264, y + 62)], ROOT, width=3.5)
    for a in (-30, -10, 12, 32):
        c.line([(x + 360, y), wx.pol(x + 360, y, 62, a)], LEAF, width=5)
    c.poly([(x + 346, y + 2), (x + 374, y + 2), (x + 362, y + 120)], CARROT)
    c.line([(x + 362, y + 118), (x + 366, y + 150)], ROOT, width=3.5)
    tx = x + 470
    c.line([(tx, y), (tx, y - 104)], LEAF, width=6)
    for dy, side in ((-34, 1), (-58, -1), (-82, 1)):
        c.ellipse(tx + side * 22, y + dy - 6, 22, 9, fill=LEAF)
    c.circle(tx, y - 110, 11, fill=wx.mix(LEAF, wx.TXT, 0.2))
    for p, q in (((8, 70), (52, 118)), ((-6, 150), (-54, 204)), ((12, 240), (50, 284))):
        c.line([(tx + p[0], y + p[1]), (tx + q[0], y + q[1])], ROOT, width=2.5)
    c.line([(tx, y), (tx + 8, y + 70), (tx - 6, y + 150), (tx + 12, y + 240), (tx + 2, y + 318)], ROOT, width=3.5)


def soil_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    P.card(c, x, y, w, h, level="unknown" if not m.live else "ok")
    gy, bot = y + 190, y + h - 1
    edges = [gy + (bot - gy) * s for s in SHARE]
    c.rect(x + 1, y + 1, w - 2, gy - y + 12, SKY, r=13)
    for i, layer in enumerate(m.layers):
        ya, yb = edges[i], edges[i + 1]
        c.rect(x + 1, ya, w - 2, yb - ya + 1, soil_colour(layer.moisture), r=13 if i == 3 else 0)
        if i == 3:
            c.rect(x + 1, ya, w - 2, 20, soil_colour(layer.moisture))
    rnd = random.Random(4)
    for _ in range(90):                                  # stones, flat and sparse
        sx, sy = x + 20 + rnd.random() * (w - 40), gy + 14 + rnd.random() * (bot - gy - 30)
        under = next((k for k in range(4) if sy <= edges[k + 1]), 3)
        rr = 2 + rnd.random() * 5
        c.ellipse(sx, sy, rr * 1.4, rr, fill=wx.mix(soil_colour(m.layers[under].moisture), (0, 0, 0), 0.16))
    for i in range(1, 4):
        P.dashed(c, [(x + 1, edges[i]), (x + w - 1, edges[i])],
                 wx.mix(soil_colour(m.layers[i].moisture), (0, 0, 0), 0.35), 1.5, 8, 6)
    c.rect(x + 1, gy - 5, w - 2, 9, GRASS)
    rnd, xx = random.Random(2), x + 6
    while xx < x + w - 6:
        tall = 8 + rnd.random() * 14
        c.line([(xx, gy - 2), (xx + rnd.uniform(-4, 4), gy - 2 - tall)], BLADE, width=2.5)
        xx += 5 + rnd.random() * 6
    plants(c, x, gy - 2)

    c.caps(x + 22, y + 34, "Under your feet", 15, wx.SOFT)
    c.caps(x + w - 20, y + 34, "colour = soil moisture  ·  line = soil temperature", 13, wx.LABEL, anchor="r",
           bold=False)
    if m.silent:
        c.text(x + w - 20, y + 64, P.fit(c, f"probe silent, model value: {m.silent}", 18, 560), 18, wx.SOFT,
               anchor="rs")
    if not m.live:
        c.text(x + w - 20, y + 64, "data is old: no current values", 20, wx.SOFT, anchor="rs")
    c.caps(x + 24, y + 96, "Air", 15, wx.LABEL)
    c.value(x + 24, y + 158, M.degrees(m.air), "°C", 64)
    ink = [wx.TXT if layer.moisture is None or layer.moisture >= 18 else P.INK for layer in m.layers]
    for i, layer in enumerate(m.layers):
        ym = (edges[i] + edges[i + 1]) / 2
        probe = layer.temp_sensor or layer.moisture_sensor
        c.text(x + 28, ym - (12 if probe else 0), f"{layer.top}–{layer.bottom} cm", 26, ink[i], anchor="lm", bold=True)
        if probe:
            what = "temperature and water" if layer.temp_sensor and layer.moisture_sensor else \
                "temperature" if layer.temp_sensor else "water"
            c.text(x + 28, ym + 20, f"{what}: your probe", 18, ink[i], anchor="lm")

    # the temperature through the layers
    temps = [t for t in (m.air, *(layer.temp for layer in m.layers)) if t is not None]
    low, high = min(temps, default=0.0), max(temps, default=0.0)
    span = max(10.0, high - low + 4)
    low = (low + high) / 2 - span / 2
    fx = lambda t: x + 545 + 205 * (t - low) / span  # noqa: E731
    points: list[tuple[float, float] | None] = [None if m.air is None else (fx(m.air), gy - 40)]
    points += [None if layer.temp is None else (fx(layer.temp), (edges[i] + edges[i + 1]) / 2)
               for i, layer in enumerate(m.layers)]
    run: list[tuple[float, float]] = []
    for p in (*points, None):
        if p is not None:
            run.append(p)
            continue
        dense = []
        for (xa, ya), (xb, yb) in zip(run, run[1:]):
            for k in range(12):
                u = k / 12
                dense.append((xa + (xb - xa) * u * u * (3 - 2 * u), ya + (yb - ya) * u))
        if dense:
            dense.append(run[-1])
            c.line(dense, CASING, width=11)
            c.line(dense, T_LINE, width=6)
        run = []
    if points[0] is not None:
        c.circle(points[0][0], points[0][1], 9, fill=T_LINE, outline=SKY, width=3)
        c.text(points[0][0] + 22, points[0][1], f"air {M.degrees(m.air)}°", 26, wx.SOFT, anchor="lm")
    for i, (layer, p) in enumerate(zip(m.layers, points[1:])):
        ym = (edges[i] + edges[i + 1]) / 2
        if p is None:
            c.text(x + 620, ym, "–", 50, ink[i], anchor="lm", bold=True)
        else:
            c.circle(p[0], p[1], 11, fill=T_LINE, outline=CASING, width=3)
            used = c.text(p[0] + 26, p[1] + 1, M.degrees(layer.temp, 1), 50, ink[i], anchor="lm", bold=True)
            c.text(p[0] + 30 + used, p[1] - 8, "°C", 24, ink[i], anchor="lm")
        c.text(x + w - 150, ym + 1, "–" if layer.moisture is None else f"{layer.moisture:.0f}", 50, ink[i],
               anchor="rm", bold=True)
        if layer.moisture is not None:
            c.text(x + w - 142, ym - 8, "%", 24, ink[i], anchor="lm")
        if layer.word:
            c.text(x + w - 28, ym + 2, layer.word, 26, ink[i], anchor="rm", bold=True)
    c.caps(x + w - 28, gy - 34, "water in the soil", 13, wx.LABEL, anchor="r", bold=False)


def water_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    water = m.water
    P.card(c, x, y, w, h, "Water balance", f"{'old  ·  ' if not m.live else ''}rain − evaporation, last "
           f"{water.count} days",
           level="unknown" if not m.live else "ok")
    # a drop
    c.circle(x + 62, y + 130, 30, fill=wx.RAIN)
    c.poly([(x + 62, y + 58), (x + 89, y + 116), (x + 35, y + 116)], wx.RAIN)
    if water.balance is None:
        c.text(x + 112, y + 160, "–", 110, wx.DIM)
        c.text(x + 30, y + 218, "not known", 30, wx.SOFT, bold=True)
    else:
        n = M.amount(water.balance)
        size = 120.0
        while size > 70 and c.tw(n, size) > 200:
            size -= 6
        used = c.text(x + 112, y + 166, n, size, wx.TXT)
        c.text(x + 120 + used, y + 166, "mm", 32, wx.LABEL)
        word = "EVEN" if n == "0" else "SHORT" if water.balance < 0 else "OVER"
        c.text(x + 30, y + 218, word, 40, wx.TXT, bold=True)
    sub = water.sentence
    c.text(x + 30, y + 256, P.fit(c, sub, 22, 380), 22, wx.SOFT)
    if water.deficit is not None and water.balance is not None and -water.balance >= water.deficit > 0:
        mark, left, size = f"past your {water.deficit:g} mm mark", x + 44 + c.tw("SHORT", 40, True), 19.0
        while size > 13 and left + c.tw(mark, size) > x + 418:
            size -= 1
        c.text(left, y + 216, mark, size, wx.SOFT)
    notes = [water.next_rain, f"{water.missing} days missing" if water.missing else ""]
    c.text(x + 30, y + 290, P.fit(c, "  ·  ".join(n for n in notes if n), 19, 390), 19, wx.LABEL)
    if not water.days:
        return
    bx, right, mid = x + 428, x + w - 22, y + 170
    step = (right - bx) / len(water.days)
    bw = max(6.0, step - 4)
    top = max([4.0, *(v for d in water.days for v in d[1:] if v is not None)])
    sc = 66.0 / top
    c.line([(bx - 8, mid), (right, mid)], wx.LABEL, width=1.5, round_cap=False)
    for i, (letter, rain, et0) in enumerate(water.days):
        xx = bx + i * step
        if rain:
            c.rect(xx, mid - rain * sc, bw, rain * sc, wx.RAIN, r=3)
        if et0:
            c.rect(xx, mid + 1, bw, et0 * sc, EVAPORATED, r=3)
        if rain is None:
            c.text(xx + bw / 2, mid - 8, "–", 17, wx.DIM, anchor="ms")
        last = i == len(water.days) - 1
        c.text(xx + bw / 2, mid + 86, letter, 17 if step >= 22 else 13, wx.TXT if last else wx.LABEL, anchor="ms",
               bold=last)
    if water.rain is not None:
        c.text(bx, mid - 82, f"rain {water.rain:.0f} mm", 20, wx.RAIN, bold=True)
        c.text(bx, mid + 118, f"evaporated {water.et0:.0f} mm", 20, EVAPORATED, bold=True)


def frost_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float, night_look: bool = False) -> None:
    n = m.night
    frost = n.frost or n.ground_frost
    P.card(c, x, y, w, h, "Frost tonight", f"forecast  ·  {n.window}",
           level="warn" if frost else "unknown" if n.low is None else "ok")
    size = 58.0
    while size > 26 and c.tw(n.word, size, True) + (58 if frost else 0) > 316:
        size -= 2
    tx = x + 30
    if frost:
        P.sev_glyph(c, tx + 22, y + 100, 44, "warn")
        tx += 58
    c.text(tx, y + 118, n.word, size, wx.TXT if n.low is not None else wx.LABEL, bold=True)
    if n.low is None:
        c.text(x + 30, y + 206, "–", 84, wx.DIM)
        return
    used = c.text(x + 30, y + 206, M.near(n.low, n.below), 84, wx.TXT)
    low = f"°C lowest, {n.low_when}"
    size = c.fit(low, 20, 314 - used)
    if size < 15:                                               # the hour matters more than the word
        low = f"°C, {n.low_when}"
        size = max(15, c.fit(low, 20, 314 - used))
    c.text(x + 38 + used, y + 206, P.fit(c, low, size, 316 - used), size, wx.LABEL)
    if n.ground_low is not None:
        c.text(x + 30, y + 246, f"at the ground about {M.near(n.ground_low, n.ground_below)} °C", 22, wx.SOFT)
    c.text(x + 30, y + 276, f"frost at or below {M.degrees(n.below)} °C", 19, wx.LABEL)
    if len(n.air) >= 2:
        span = n.end - n.start
        curve = P.Curve((P.Series(n.air, wx.TXT, "air", name_at=n.start + span * 0.72),
                         P.Series((), wx.COLD, forecast=n.ground, forecast_name="at the ground",
                                  forecast_name_at=n.start + span * 0.4, forecast_colour=wx.COLD)),
                        n.start, n.end, tz=m.tz, hour_format=m.hour_format, head="", marks=((n.below, ""),),
                        hours_only=True, legend=False, bare=True, low=False)
        P.curve_card(c, x + 350, y + 24, w - 362, h - 24, None, curve, night=night_look)


def hours_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    P.card(c, x, y, w, h, "Dry and calm hours", m.rule or None, level="unknown" if not m.live else "ok")
    if not m.hours:
        c.text(x + w / 2, y + h / 2 + 20, "No current forecast hours", 28, wx.LABEL, anchor="ms")
        return
    lx0, lx1 = x + 196, x + w - 24
    cw = (lx1 - lx0) / M.HOURS
    ay = y + h - 18
    for i, hour in enumerate(m.hours):
        cx = lx0 + i * cw
        if hour.label:
            c.line([(cx, y + 56), (cx, ay - 20)], wx.mix(wx.LABEL, wx.CARD, 0.3), width=1.5, round_cap=False)
            c.text(cx + 6, ay, f"{hour.label}  {hour.day}".strip(), 17, wx.SOFT if hour.day else wx.LABEL)
    c.text(lx0, ay, "now", 17, wx.TXT, bold=True)
    for r, (name, unit) in enumerate((("Rain", "mm"), ("Wind", "km/h"))):
        ry = y + 62 + r * 42
        c.text(x + 22, ry + 22, name, 22, wx.TXT)
        c.text(x + 30 + c.tw(name, 22), ry + 22, unit, 14, wx.LABEL)
        for i, hour in enumerate(m.hours):
            cx = lx0 + i * cw
            v = hour.rain if r == 0 else hour.wind
            col = wx.mix(wx.CARD, wx.TRACK, 0.7)
            if r == 1 and v is not None and v <= m.max_wind:
                col = wx.mix(wx.HUMID, col, 0.65)
            if r == 0 and v:
                col = wx.mix(col, wx.RAIN, min(1.0, v / 2.0) * 0.85 + 0.15)
            c.rect(cx + 1.5, ry, cw - 3, 34, col, r=5)
            if v is None:
                c.text(cx + cw / 2, ry + 17, "–", 14, wx.DIM, anchor="mm")
            elif r == 1:
                c.text(cx + cw / 2, ry + 17, f"{v:.0f}", 14, wx.TXT, anchor="mm")
            elif v:
                c.text(cx + cw / 2, ry + 17, f"{v:.1f}", 13, wx.TXT, anchor="mm")
    for r, (name, key, col) in enumerate((("Dry and calm", "calm", wx.HUMID), ("Dry", "dry", wx.SUN))):
        ry = y + 146 + r * 42
        c.text(x + 22, ry + 24, name, 22, wx.TXT, bold=True)
        c.rect(lx0, ry + 4, lx1 - lx0, 26, wx.mix(wx.CARD, wx.TRACK, 0.5), r=6)
        i = 0
        while i < len(m.hours):
            if not getattr(m.hours[i], key):
                i += 1
                continue
            j = i
            while j < len(m.hours) and getattr(m.hours[j], key):
                j += 1
            xa, xb = lx0 + i * cw + 1.5, lx0 + j * cw - 1.5
            c.rect(xa, ry, xb - xa, 34, col, r=8)
            label = f"{m.hours[i].short}–{m.hours[j - 1].end_short}"
            if xb - xa > c.tw(label, 18, True) + 12:
                c.text((xa + xb) / 2, ry + 17, label, 18, P.INK, anchor="mm", bold=True)
            i = j


def degrees_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float, night: bool = False) -> None:
    g = m.gdd
    note = f"since {g.since}  ·  base {g.base} °C" if g.since else None
    P.card(c, x, y, w, h, "Growing degree days", note, level="unknown" if not m.live else "ok")
    if g.total is None:
        c.text(x + 30, y + 150, "–", 112, wx.DIM)
        why = g.error or (f"the season starts on {g.since}" if g.since else "not known")
        c.text(x + 30, y + 206, P.fit(c, why, 22, w - 60), 22, wx.SOFT)
        return
    total = f"{g.total:.0f}"
    size = 112.0
    while size > 70 and c.tw(total, size) > 250:
        size -= 6
    used = c.text(x + 30, y + 160, total, size, wx.TXT)
    c.text(x + 40 + used, y + 160, "°C·d", 30, wx.LABEL)
    if g.lead is not None:
        c.text(x + 30, y + 202, P.fit(c, g.lead_words, 22, 330, True), 22, wx.HUMID, bold=True)
    today = "" if g.today is None else f"+{g.today:.1f} today (forecast)"
    if not m.live:
        today = "old: not up to today"
    c.text(x + 30, y + 234, today, 20, wx.LABEL)
    end = max(g.start + 86400, g.this[-1][0] if g.this else g.start)
    at = lambda share: g.start + (end - g.start) * share  # noqa: E731
    series = [P.Series(g.this, wx.HUMID, "this year", name_at=at(0.45))]
    if g.last:
        series.append(P.Series((), wx.SOFT, forecast=g.last, forecast_name="last year", forecast_name_at=at(0.8),
                               forecast_colour=wx.LABEL))
    curve = P.Curve(tuple(series), g.start, end, tz=m.tz, head="", marks=g.marks, vmin=0.0, fill=True, months=True,
                    max_gap=3 * 86400, legend=False, bare=True)
    P.curve_card(c, x + 356, y + 22, w - 368, h - 22, None, curve, night=night)


def header_part(c: wx.C, m: M.Model) -> None:
    d = datetime.fromtimestamp(m.now, M.zone(m.tz))
    P.header(c, m.title, P.clock_label(d, m.hour_format), f"{d:%A}", f"{d.day} {d:%B %Y}", live=m.live,
             live_word=m.live_word, info=m.info, strip=m.strip, alarms=m.pills)


NOTE = "model values for a cell of about 11 km, not for your bed  ·  thresholds are yours to set"


class GardenScene(P.PartsScene):
    """The full-screen Field and garden page."""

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
        tail: Part = ("footer", (0, 1044, 1920, 36), (), lambda c: P.footer(c, NOTE))
        if not m.layers:
            def empty(c: wx.C) -> None:
                P.card(c, 32, 124, 1856, 916, "Field and garden", level="unknown")
                P.sev_glyph(c, 960, 500, 64, "unknown")
                reason = m.reason[:1].upper() + m.reason[1:]
                c.text(960, 610, P.fit(c, reason, 40, 1700, True), 40, wx.TXT, anchor="ms", bold=True)
                c.text(960, 660, "The garden is shown as soon as the source delivers it.", 22, wx.LABEL, anchor="ms")

            return [head, ("empty", (32, 124, 1856, 916), (m.reason,), empty), tail]
        night = self.night
        return [
            head,
            ("soil", (32, 124, 1160, 640), (m.air, m.layers, m.live, m.silent),
             lambda c: soil_card(c, m, 32, 124, 1160, 640)),
            ("water", (1208, 124, 680, 320), (m.water, m.live), lambda c: water_card(c, m, 1208, 124, 680, 320)),
            ("frost", (1208, 460, 680, 304), (m.night, m.tz, m.hour_format, night),
             lambda c: frost_card(c, m, 1208, 460, 680, 304, night)),
            ("hours", (32, 780, 1160, 260), (m.hours, m.rule, m.live), lambda c: hours_card(c, m, 32, 780, 1160, 260)),
            ("gdd", (1208, 780, 680, 260), (m.gdd, m.tz, m.live, night),
             lambda c: degrees_card(c, m, 1208, 780, 680, 260, night)),
            tail]
