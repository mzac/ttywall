"""The tide and surf page (#786, scene ``tides``) and the picture of the ``tides.board`` box: tide now and next, the
tide as a seascape under the day's sky, swell and wind against the beach, water, daylight, moon and the week. A page for
a shop window, so few numbers and large type. The values come from ``render/tidesmodel.py``. Pillow only, no I/O."""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Callable, Hashable, Mapping, Sequence

from PIL import Image, ImageDraw

import ttywall.core.astro as astro
import ttywall.plugins._tides as td
from ttywall.render import tidesmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

SKY_DAY, SKY_TWI, SKY_NIGHT = (27, 39, 60), (19, 27, 42), (11, 14, 21)
SEA, SEA_DEEP, SEA_PAST, SEA_PAST_DEEP = (24, 86, 134), (18, 64, 104), (20, 48, 74), (16, 38, 60)
TIDE = (104, 204, 255)           # the tide line, the swell (identity colour, not a state)
SAND = (96, 82, 58)
SHORE_LINE = (226, 214, 180)
TODAY_BG = (25, 32, 44)
SHORE_COL = {"OFFSHORE": wx.HUMID, "CROSS-OFFSHORE": wx.HUMID, "CROSS-SHORE": wx.TXT, "CROSS-ONSHORE": wx.SUN,
             "ONSHORE": wx.SUN}
ROW2_Y, ROW2_H, WEEK_Y = 590, 290, 896
Part = tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]


def _overlaps(a: tuple, boxes: Sequence[tuple]) -> bool:
    return any(a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1] for b in boxes)


def big_arrow(c: wx.C, cx: float, cy: float, s: float, way: int, col: tuple) -> None:
    """A block arrow of height ``s`` up (1) or down (-1); 0 is the slack water mark: two level bars."""
    w = s * 0.5
    if not way:
        for dy in (-s * 0.18, s * 0.18):
            c.rect(cx - w, cy + dy - s * 0.09, 2 * w, s * 0.18, col, r=s * 0.05)
        return
    k = 1 if way > 0 else -1
    c.poly([(cx, cy - k * s / 2), (cx - w, cy - k * s * 0.02), (cx - w * 0.42, cy - k * s * 0.02),
            (cx - w * 0.42, cy + k * s / 2), (cx + w * 0.42, cy + k * s / 2), (cx + w * 0.42, cy - k * s * 0.02),
            (cx + w, cy - k * s * 0.02)], col)


def _text(c: wx.C, x: float, y: float, s: str, size: float, room: float, col: tuple, anchor: str = "ls",
          bold: bool = False) -> None:
    """Text that shrinks to ``0.7`` of its size and is then cut."""
    width = c.tw(s, size, bold)
    if width > room:
        size = max(size * 0.7, size * room / width * 0.98)
    c.text(x, y, P.fit(c, s, size, room, bold), size, col, anchor=anchor, bold=bold)


def _wrap(c: wx.C, s: str, size: float, room: float, lines: int) -> list[str]:
    out = [""]
    for word in s.split():
        trial = f"{out[-1]} {word}".strip()
        if out[-1] and c.tw(trial, size) > room:
            out.append(word)
        else:
            out[-1] = trial
    if len(out) > lines:
        out = out[:lines - 1] + [" ".join(out[lines - 1:])]
    return [P.fit(c, line, size, room) for line in out]


# ---------------------------------------------------------------- the tide picture
def seascape(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float, *, before: float = M.CHART_BEFORE,
             span: float = 48, big: bool = True) -> list[tuple[float, float, float, float]]:
    """The tide from ``now - before`` hours over ``span`` hours: sky bands for day, twilight and night, sun and moon
    in the sky, the water under the curve (the past dimmer), a "now" line, highs and lows labelled. Returns the boxes
    of the labels (none lies over another)."""
    table = m.table
    assert table is not None
    t0, t1 = m.now - before * 3600, m.now + (span - before) * 3600
    top, bot = y + (100 if big else 64), y + h - (40 if big else 30)
    height = max(0.3, table.hi - table.lo)
    lo, hi = table.lo - height * 0.25, table.lo + height * 1.25

    def X(t: float) -> float:
        return x + (t - t0) / (t1 - t0) * w

    def Y(v: float) -> float:
        return bot - (v - lo) / (hi - lo) * (bot - top)

    sub = wx.C(c.K / wx.SS, origin=(x, y), size=(w, h), bg=SKY_NIGHT)
    z = M.zone(m.tz)
    first_day = datetime.fromtimestamp(t0, z).date() - timedelta(days=1)
    days = [first_day + timedelta(days=n) for n in range(int(span // 24) + 4)]
    midnights = {d: td.midnight(d, m.tz) for d in days}

    # ---- the sky: twilight first, then the day over it
    bands: list[tuple[float, float, tuple]] = []
    for d in days:
        sun = table.sun_of(d)
        if sun is None:
            continue
        a, b = midnights[d], td.midnight(d + timedelta(days=1), m.tz)
        if sun.first is not None or sun.last is not None:
            bands.append((sun.first if sun.first is not None else a, sun.last if sun.last is not None else b, SKY_TWI))
        elif sun.rise is not None or sun.sset is not None or sun.sky == "twilight":
            bands.append((a, b, SKY_TWI))
    for d in days:
        sun = table.sun_of(d)
        if sun is None:
            continue
        a, b = midnights[d], td.midnight(d + timedelta(days=1), m.tz)
        if sun.rise is not None or sun.sset is not None:
            bands.append((sun.rise if sun.rise is not None else a, sun.sset if sun.sset is not None else b, SKY_DAY))
        elif sun.sky == "day":
            bands.append((a, b, SKY_DAY))
    for a, b, col in bands:
        a, b = max(a, t0), min(b, t1)
        if b > a:
            sub.rect(X(a), y, X(b) - X(a) + 1, h, col)

    # ---- the water
    n = max(2, int(w))
    pts: list[tuple[float, float, float]] = []
    for i in range(n + 1):
        t = t0 + (t1 - t0) * i / n
        v = table.height_at(t)
        if v is not None:
            pts.append((t, X(t), Y(v)))
    xn = X(m.now)
    now_h = table.height_at(m.now)
    past = [(px, py) for t, px, py in pts if t <= m.now]
    future = [(px, py) for t, px, py in pts if t > m.now]
    if now_h is not None:
        past.append((xn, Y(now_h)))
        future.insert(0, (xn, Y(now_h)))
    depth = (bot - top) * 0.34
    for seg, upper, deep in ((past, SEA_PAST, SEA_PAST_DEEP), (future, SEA, SEA_DEEP)):
        if len(seg) < 2:
            continue
        sub.poly([(seg[0][0], y + h)] + seg + [(seg[-1][0], y + h)], upper)
        sub.poly([(seg[0][0], y + h)] + [(px, py + depth) for px, py in seg] + [(seg[-1][0], y + h)], deep)
    if len(past) > 1:
        sub.line(past, wx.mix(TIDE, SEA_PAST, 0.45), width=3 if big else 2.5, round_cap=False)
    if len(future) > 1:
        sub.line(future, TIDE, width=4.5 if big else 3.5, round_cap=False)

    # ---- where words already stand
    pill_size = 20 if big else 16
    pill_y = y + (48 if big else 28)
    half = sub.tw("NOW", pill_size, True) / 2 + 14
    taken = [(xn - half - 4, pill_y - pill_size, xn + half + 4, pill_y + pill_size)]

    # ---- midnight lines, day names, hours
    for d in days:
        tm = midnights[d]
        if t0 < tm < t1:
            sub.line([(X(tm), y + 4), (X(tm), y + h)], wx.mix(SKY_NIGHT, wx.LABEL, 0.30), width=1.5, round_cap=False)
            name, size = f"{d:%A}", 18 if big else 14
            width = sum(sub.tw(ch, size, True) + 0.14 * size for ch in name.upper())
            ny = y + (28 if big else 22)
            box = (X(tm) + 12, ny - size, X(tm) + 12 + width, ny + 4)
            if box[2] < x + w - 8 and not _overlaps(box, taken):
                sub.caps(box[0], ny, name, size, wx.SOFT)
                taken.append(box)
        for hour in (6, 12, 18) if big else (12,):
            th = datetime(d.year, d.month, d.day, hour, tzinfo=z).timestamp()
            if t0 + 2400 < th < t1 - 2400 and abs(X(th) - x - w / 2) < w / 2 - 30:
                label = "NOON" if hour == 12 else M.clock(th, m.tz, m.hour_format).replace(":00", "")
                size = 18 if big else 15
                if abs(X(th) - xn) < sub.tw(label, size) / 2 + 6:       # the "now" line would strike it through
                    continue
                sub.text(X(th), y + h - 12, label, size, wx.mix(wx.TXT, SEA_DEEP, 0.35), anchor="ms")

    # ---- highs and lows: the coming ones first get a place
    labels: list[tuple[float, float, float, float]] = []
    inside = [e for e in table.events if t0 + 1200 < e[0] < t1 - 1200]
    for te, kind, value in inside:
        sub.circle(X(te), Y(value), 7 if big else 5, fill=wx.TXT if te > m.now else wx.LABEL, outline=SEA_DEEP, width=2)
    size1, size2 = (25, 20) if big else (19, 16)
    for te, kind, value in sorted(inside, key=lambda e: (e[0] <= m.now, e[0])):
        px, py = X(te), Y(value)
        if abs(px - xn) <= (150 if big else 95):
            continue
        when = M.clock(te, m.tz, m.hour_format)
        height_s = f"{M.height_text(value, m.unit)} {m.unit}"
        half = max(sub.tw(when, size1, True), sub.tw(height_s, size2)) / 2
        if not x + half + 8 < px < x + w - half - 8:
            continue
        if kind == "H":
            y1, y2 = (py - 42, py - 17) if big else (py - 32, py - 13)
        else:
            y1, y2 = (py + 38, py + 62) if big else (py + 29, py + 48)
        box = (px - half - 6, y1 - size1 * 0.8, px + half + 6, y2 + 4)
        if _overlaps(box, taken):
            continue
        col = wx.TXT if te > m.now else wx.LABEL
        sub.text(px, y1, when, size1, col, anchor="ms", bold=True)
        sub.text(px, y2, height_s, size2, wx.mix(col, SKY_DAY if kind == "H" else SEA, 0.27), anchor="ms")
        taken.append(box)
        labels.append(box)

    # ---- the sky rail: the sun at solar noon, the moon in the middle of its time above the horizon
    rail = y + (64 if big else 46)
    pad = 52 if big else 40
    r_moon = 17 if big else 11
    size_sun = 60 if big else 44

    def place(px: float, r: float) -> bool:
        box = (px - r, rail - r, px + r, rail + r)
        if not x + pad < px < x + w - pad or _overlaps(box, taken):
            return False
        taken.append(box)
        return True

    rises = []
    for d in days:
        sun = table.sun_of(d)
        if sun is None:
            continue
        noon = None
        if sun.rise is not None and sun.sset is not None:
            noon = (sun.rise + sun.sset) / 2
        elif sun.sky == "day":
            noon = midnights[d] + 43200
        if noon is not None and place(X(noon), size_sun * 0.43):
            wx.icon_sun(sub, X(noon), rail, size_sun)
        rises += [(v, k) for v, k in ((sun.moonrise, 1), (sun.moonset, 0)) if v is not None]
    rises.sort()
    for (a, up), (b, down) in zip(rises, rises[1:]):
        if up and not down:
            tm = (a + b) / 2
            if not any(col is SKY_DAY and s <= tm <= e for s, e, col in bands) and place(X(tm), r_moon + 3):
                lit, waxing, _ = astro.moon_phase(tm)
                wx.moon(sub, X(tm), rail, r_moon, lit, waxing)

    # ---- now
    sub.line([(xn, y + (64 if big else 40)), (xn, y + h)], wx.TXT, width=2.5, round_cap=False)
    if now_h is not None:
        sub.circle(xn, Y(now_h), 10 if big else 8, fill=wx.TXT, outline=SEA_DEEP, width=3)
    wx.pill(sub, xn, pill_y, "NOW", pill_size, P.INK, wx.TXT, anchor="m", pad=14)

    mw, mh = sub.img.size
    mask = Image.new("L", (mw, mh), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, mw - 1, mh - 1], radius=round(14 * c.K), fill=255)
    c.img.paste(sub.img, c.pt(x, y), mask)
    c.rect(x, y, w, h, None, r=14, outline=wx.CARD_EDGE, width=1)
    return labels


# ---------------------------------------------------------------- cards
def hero_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    P.card(c, x, y, w, h, level="ok" if m.hero else "unknown")
    note = "model estimate" if m.estimate else ""
    used = c.caps(x + w - 20, y + 32, note, 14, wx.SOFT, anchor="r") + 16 if note else 0
    label = f"Tide  ·  {m.name}" if m.name else "Tide"
    while label and _caps_width(c, label, 15) > w - 44 - used:
        label = label[:-2].rstrip() + "…" if len(label) > 2 else ""
    c.caps(x + 22, y + 32, label, 15)
    hero = m.hero
    if hero is None:
        P.sev_glyph(c, x + 48, y + 112, 40, "unknown")
        c.text(x + 82, y + 126, "No tide data", 44, wx.TXT, bold=True)
        for i, line in enumerate(_wrap(c, m.reason, 24, w - 52, 4)):
            c.text(x + 26, y + 186 + i * 36, line, 24, wx.SOFT)
        return
    big_arrow(c, x + 62, y + 104, 78, hero.arrow, TIDE)
    _text(c, x + 118, y + 124, hero.word, 60, w - 118 - 22, wx.TXT, bold=True)
    used = 0.0
    if hero.height_now != "-":
        used = c.value(x + w - 26, y + 188, hero.height_now, f"{m.unit} now", 32, wx.SOFT, wx.LABEL, usize=22,
                       anchor="r")
    if 26 + _caps_width(c, hero.next_word, 22) < w - 40 - used:
        c.caps(x + 26, y + 186, hero.next_word, 22, wx.LABEL)
    _text(c, x + 22, y + 312, hero.countdown, 132, w - 44, wx.TXT)
    used = c.value(x + w - 26, y + 372, hero.height, m.unit, 46, TIDE, wx.LABEL, usize=26, anchor="r")
    _text(c, x + 26, y + 372, hero.at, 46, w - 68 - used, wx.TXT, bold=True)
    c.line([(x + 26, y + 396), (x + w - 26, y + 396)], wx.CARD_EDGE, width=1.5, round_cap=False)
    if hero.then:
        c.text(x + w - 26, y + 428, hero.then_height, 28, wx.LABEL, anchor="rs")
        _text(c, x + 26, y + 428, hero.then, 28, w - 68 - c.tw(hero.then_height, 28), wx.SOFT)


def _caps_width(c: wx.C, s: str, size: float, bold: bool = True) -> float:
    s = s.upper()
    return sum(c.tw(ch, size, bold) for ch in s) + 0.14 * size * max(0, len(s) - 1)


def curve_part(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    if m.hero is not None:
        seascape(c, m, x, y, w, h, span=m.hours)
        return
    P.card(c, x, y, w, h, "Tide curve", level="unknown")
    P.sev_glyph(c, x + w / 2 - 190, y + h / 2, 34, "unknown")
    _text(c, x + w / 2 - 160, y + h / 2 + 9, m.reason, 26, w / 2 + 140, wx.SOFT)


def beach(c: wx.C, cx: float, cy: float, r: float, s: M.Surf) -> None:
    """The beach from above, north up: sea, sand, the swell's wave fronts and arrow, the wind's arrow. Without the
    beach's direction a plain compass."""
    c.circle(cx, cy, r, fill=SEA_DEEP)
    if s.facing is not None:
        half = math.degrees(math.acos(-0.22))
        land = [wx.pol(cx, cy, r, s.facing + half + (360 - 2 * half) * i / 40) for i in range(41)]
        c.poly(land, SAND)
        c.line([land[0], land[-1]], SHORE_LINE, width=3, round_cap=False)
    swell = s.swell_from
    swell_col = wx.UNKNOWN if s.stale else TIDE
    if swell is not None:
        for k in (0.34, 0.56, 0.78):
            mx, my = wx.pol(cx, cy, r * k, swell)
            half = math.sqrt(max(0.0, 1 - k * k)) * r * 0.72
            c.line([wx.pol(mx, my, half, swell + 90), wx.pol(mx, my, half, swell - 90)],
                   wx.mix(swell_col, SEA_DEEP, 0.45), width=3)
    c.circle(cx, cy, r, outline=wx.mix(wx.LABEL, wx.CARD, 0.3), width=2)
    c.text(cx, cy - r - 10, "N", 18, wx.LABEL, anchor="ms", bold=True)
    c.line([(cx, cy - r - 6), (cx, cy - r + 8)], wx.LABEL, width=2, round_cap=False)
    if swell is not None:
        tip = wx.pol(cx, cy, r * 0.12, swell)
        c.line([wx.pol(cx, cy, r * 1.08, swell), wx.pol(cx, cy, r * 0.3, swell)], swell_col, width=9, round_cap=False)
        P.arrow_head(c, tip[0], tip[1], swell + 180, 34, swell_col)
    wind = s.wind_from
    if wind is not None:
        col = wx.UNKNOWN if s.wind_stale else wx.TXT
        off, side = 0.0, wind + 90
        if swell is not None and abs((wind - swell + 180) % 360 - 180) <= 50:       # keep the two arrows apart
            off = 38.0
            side = wind - 90 if (swell - wind) % 360 < 180 else wind + 90

        def at(k: float) -> tuple[float, float]:
            return wx.pol(*wx.pol(cx, cy, r * k, wind), off, side)

        c.line([at(1.0), at(0.42)], col, width=5, round_cap=False)
        tip = at(0.22)
        P.arrow_head(c, tip[0], tip[1], wind + 180, 26, col)


def surf_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    s = m.surf
    assert s is not None
    label = "Swell and wind at the beach" if s.has_marine and s.has_weather else \
        "Swell at the beach" if s.has_marine else "Wind at the beach"
    level = s.level if s.level != "ok" else "unknown" if s.stale or s.wind_stale else "ok"
    P.card(c, x, y, w, h, label, level=level)
    if s.badge:
        room = w - 60 - _caps_width(c, label, 15)
        text = s.badge
        while len(text) > 4 and P.badge_width(c, text, 21) > room:
            text = text[:-2].rstrip() + "…"
        P.badge(c, x + w - 18, y + 34, s.level, text, 21, anchor="r")
    elif s.source and not s.stale:
        c.caps(x + w - 20, y + 32, s.source, 13, wx.DIM, anchor="r", bold=False)
    cx, cy = x + w / 2, y + h / 2 + 26
    beach(c, cx, cy, 92, s)
    side = w / 2 - 92 - 40                                             # the room of a column of figures
    if s.has_marine:
        col = wx.mix(wx.TXT, wx.UNKNOWN, 0.55) if s.stale else wx.TXT
        c.caps(x + 26, y + 84, "Swell", 20, TIDE)
        c.value(x + 22, y + 196, s.swell if not s.reason else "–", m.unit if not s.reason else "", 112,
                col if not s.reason else wx.DIM, wx.LABEL, usize=40)
        if s.reason:
            for i, line in enumerate(_wrap(c, s.reason, 20, side, 3)):
                c.text(x + 26, y + 232 + i * 24, line, 20, wx.LABEL)
        else:
            c.text(x + 26, y + 244, s.period, 36, col, bold=True)
            after = x + 26 + c.tw(s.period, 36, True) + 16
            _text(c, after, y + 244, s.from_word, 30, x + 26 + side - after, wx.SOFT)
            if s.stale:
                P.sev_glyph(c, x + 36, y + 266, 20, "unknown")
                c.text(x + 54, y + 273, f"as of {s.stale}", 20, wx.SOFT)
    right = x + w - 26
    if s.has_weather:
        col = wx.mix(wx.TXT, wx.UNKNOWN, 0.55) if s.wind_stale else wx.TXT
        c.caps(right, y + 84, "Wind", 20, wx.SOFT, anchor="r")
        c.value(x + w - 22, y + 196, "–" if s.wind_reason else s.wind, "" if s.wind_reason else s.wind_unit, 112,
                wx.DIM if s.wind_reason else col, wx.LABEL, usize=40, anchor="r")
        if s.wind_reason:
            for i, line in enumerate(_wrap(c, s.wind_reason, 20, side, 3)):
                c.text(right, y + 232 + i * 24, line, 20, wx.LABEL, anchor="rs")
            return
        point = "" if s.wind_from is None else f"from {M.compass(s.wind_from)}"
        gusts = f"gusts {s.gust}" if s.gust else ""
        if s.word:
            c.text(right, y + 244, s.word, 34 if len(s.word) > 10 else 38,
                   col if s.wind_stale else SHORE_COL[s.word], anchor="rs", bold=True)
            below = "  ·  ".join(v for v in (point, gusts) if v)
        else:
            c.text(right, y + 244, point, 36, col, anchor="rs", bold=True)
            below = gusts
        if s.wind_stale:
            below = f"as of {s.wind_stale}"
            P.sev_glyph(c, right - c.tw(below, 20) - 16, y + 266, 18, "unknown")
        c.text(right, y + 272, below, 20, wx.LABEL, anchor="rs")
    elif s.second:
        c.caps(right, y + 84, "2nd swell", 20, wx.SOFT, anchor="r")
        _text(c, right, y + 196, s.second, 36, side, wx.SOFT, anchor="rs")


def _waves(c: wx.C, x: float, y: float, w: float, col: tuple) -> None:
    c.line([(x + w * i / 40, y + math.sin(i / 40 * 4 * math.pi) * w * 0.07) for i in range(41)], col, width=4)


def water_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    s = m.water
    assert s is not None
    P.card(c, x, y, w, h, "Water", level=s.level)
    col = wx.UNKNOWN if s.stale or s.temp == "-" else TIDE
    _waves(c, x + 26, y + 86, 64, col)
    _waves(c, x + 26, y + 102, 64, wx.mix(col, wx.CARD, 0.5))
    if s.temp == "-":
        c.text(x + 22, y + 206, "–", 104, wx.DIM)
        for i, line in enumerate(_wrap(c, s.note, 18, w - 44, 3)):
            c.text(x + 26, y + 236 + i * 22, line, 18, wx.LABEL)
    else:
        c.value(x + 22, y + 206, s.temp, s.unit, 104, wx.mix(wx.TXT, wx.UNKNOWN, 0.55) if s.stale else wx.TXT,
                wx.LABEL, usize=38)
        if s.stale:
            P.sev_glyph(c, x + 36, y + 240, 22, "unknown")
            _text(c, x + 54, y + 248, f"as of {s.stale}", 22, w - 70, wx.SOFT)
            _text(c, x + 26, y + 272, s.note, 17, w - 40, wx.LABEL)
        else:
            _text(c, x + 26, y + 246, s.line, 20, w - 40, wx.LABEL)
    if s.air and not s.stale and s.temp != "-":
        _text(c, x + 26, y + 272, s.air, 17, w - 40, wx.LABEL)


def day_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    s = m.day
    P.card(c, x, y, w, h, "Daylight")
    wx.icon_sun(c, x + 46, y + 104, 78)
    for dy, word, value in ((92, "Sunrise", s.rise), (142, "Sunset", s.sset)):
        c.text(x + 88, y + dy, word, 20, wx.LABEL)
        c.text(x + w - 24, y + dy, "–" if value == "-" else value, 34, wx.TXT, anchor="rs", bold=True)
    bx, bw, by = x + 26, w - 52, y + 172
    c.rect(bx, by, bw, 16, SKY_NIGHT, r=8, outline=wx.CARD_EDGE)
    for span, col in ((s.twilight, wx.mix(wx.SUN, wx.CARD, 0.68)), (s.day, wx.SUN)):
        if span:
            c.rect(bx + span[0] * bw, by, (span[1] - span[0]) * bw, 16, col, r=8)
    if s.day or s.twilight or s.first != "-":
        c.rect(bx + s.now * bw - 2.5, by - 7, 5, 30, wx.TXT, r=2)
    if s.reason:
        _text(c, x + 26, y + 222, s.reason, 20, w - 52, wx.SOFT)
        dy = 30
    else:
        dy = 0
    for tx, anchor, word, value in ((x + 26, "ls", "First light", s.first), (x + w - 26, "rs", "Last light", s.last)):
        if s.reason and value == "-":
            continue
        c.text(tx, y + 232 + dy * 0.9, word, 20 if not dy else 17, wx.LABEL, anchor=anchor)
        c.text(tx, y + 262 + dy * 0.6, "–" if value == "-" else value, 26 if not dy else 22, wx.SOFT, anchor=anchor)


def _moon_text(c: wx.C, s: M.Moon, tx: float, y: float, room: float) -> None:
    c.value(tx, y + 116, str(s.lit), "% lit", 66, wx.TXT, wx.LABEL, usize=24)
    words = s.name.split()
    if len(words) == 2:
        _text(c, tx, y + 158, words[0], 28, room, wx.TXT, bold=True)
        _text(c, tx, y + 192, words[1], 28, room, wx.TXT, bold=True)
    else:
        _text(c, tx, y + 170, s.name, 28, room, wx.TXT, bold=True)


def moon_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    s = m.moon
    P.card(c, x, y, w, h, "Moon")
    r = 78
    cx, cy = x + 28 + r, y + 58 + r
    wx.moon(c, cx, cy, r, s.lit / 100, s.waxing)
    tx = cx + r + 26
    _moon_text(c, s, tx, y, x + w - 18 - tx)
    c.text(x + w - 24, y + 246, s.rises, 20, wx.LABEL, anchor="rs")
    c.text(x + w - 24, y + 274, s.sets, 20, wx.LABEL, anchor="rs")
    room = w - 62 - max(c.tw(s.rises, 20), c.tw(s.sets, 20))
    _text(c, x + 28, y + 246, s.next_line, 22, room, wx.SOFT)
    c.caps(x + 28, y + 274, s.tides, 18, wx.HUMID if s.strong else wx.LABEL)


def week_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    P.card(c, x, y, w, h)
    table = m.table
    if table is None or not m.week:
        c.text(x + w / 2, y + h / 2 + 8, "No week ahead without tide data", 22, wx.SOFT, anchor="ms")
        return
    height = max(0.3, table.hi - table.lo)
    cw = w / 7
    gh = h - 72
    low = h < 130                       # a licence notice took room: a flatter strip
    if low:
        gh = h - 44
    for i, d in enumerate(m.week):
        x0 = x + i * cw
        if d.today:
            c.rect(x0 + 6, y + 6, cw - 12, h - 12, TODAY_BG, r=10)
        elif i:
            c.line([(x0, y + 18), (x0, y + h - 18)], wx.CARD_EDGE, width=1.5, round_cap=False)
        c.caps(x0 + 22, y + (24 if low else 38), d.label, 18 if low else 20, wx.TXT if d.today else wx.SOFT)
        wx.moon(c, x0 + cw - (28 if low else 34), y + (18 if low else 32), 9 if low else 13, d.lit, d.waxing)
        gx, gy, gw = x0 + 22, y + h - (10 if low else 14) - gh, 100
        c.rect(gx, gy, gw, gh, SKY_NIGHT, r=6)
        if d.daylight:
            c.rect(gx + d.daylight[0] * gw, gy, (d.daylight[1] - d.daylight[0]) * gw, gh, SKY_DAY)
        pts = [(gx + gw * k / (len(d.curve) - 1), gy + gh - 8 - (v - table.lo) / height * (gh - 16))
               for k, v in enumerate(d.curve) if v is not None]
        if len(pts) > 1:
            c.poly([(pts[0][0], gy + gh)] + pts + [(pts[-1][0], gy + gh)], SEA)
            c.line(pts, TIDE, width=2.5, round_cap=False)
        c.rect(gx, gy, gw, gh, None, r=6, outline=wx.CARD_EDGE)
        size, base = (30, y + h - 30) if low else (44, y + h - 48)
        if d.value == "-":
            c.text(x0 + cw - 20, base, "–", size, wx.DIM, anchor="rs")
        else:
            c.value(x0 + cw - 20, base, d.value, d.unit, size, wx.TXT, wx.LABEL, usize=18 if low else 22, anchor="r")
        _text(c, x0 + cw - 20, y + h - (10 if low else 16), d.note, 16 if low else 20, cw - 140, wx.LABEL, anchor="rs")


def header_part(c: wx.C, m: M.Model) -> None:
    d = datetime.fromtimestamp(m.now, M.zone(m.tz))
    P.header(c, m.title, P.clock_label(d, m.hour_format), f"{d:%A}", f"{d.day} {d:%B %Y}", live=m.live, info=m.info,
             strip=m.strip, alarms=m.pills, quiet="")


# ---------------------------------------------------------------- the footer
def footer_lines(c: wx.C, m: M.Model) -> list[tuple[str, float]]:
    """The credits of the sources in use and the disclaimer, which is never cut; a CHS table adds its licence notice."""
    size, room = 14.0, 1856.0
    pieces = [*m.credits, M.DISCLAIMER]
    lines = [pieces[0]]
    for piece in pieces[1:]:
        trial = f"{lines[-1]}  ·  {piece}"
        if c.tw(trial, size) <= room:
            lines[-1] = trial
        else:
            lines.append(piece)
    out = [(P.fit(c, line, size, room), size) for line in lines]
    if m.notice:
        out += [(line, 13.0) for line in _wrap(c, m.notice, 13, room, 3)]
    return out


def footer_height(m: M.Model) -> int:
    """How much the footer takes from the week strip."""
    return (len(footer_lines(wx.C(size=(1, 1)), m)) - 1) * 16


class TidesScene(P.PartsScene):
    """The full-screen tide and surf page. ``marine`` and ``weather`` name optional companion sources, whose views come
    with ``set_companions``."""

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", alerts: bool = True, tc: Sequence = (),
                 **options: Any) -> None:
        super().__init__(w, h, fmt=fmt, alerts=alerts, tc=tc)
        self.options = {**options, "alerts": bool(alerts)}
        self._companions: dict[str, Any] = {}

    def set_companions(self, views: Mapping[str, Any]) -> None:
        self._companions = dict(views)
        self._model_key = None

    def credit(self, view: Any) -> None:
        return None                                  # the page words its own footer: it has several sources

    def model(self, view: Any, t: float) -> M.Model:
        return M.build(view, t, self.options, self._companions)

    def parts(self, m: M.Model) -> list[Part]:
        extra = footer_height(m)
        week_h = 148 - extra
        cards: list[tuple[str, Any, Any]] = []
        widths: list[int] = []
        sun_w, moon_w = 358, 400
        rest = 1856 - (820 + 16 if m.surf else 0) - (230 + 16 if m.water else 0) - sun_w - moon_w - 16
        if m.surf:                                   # daylight and moon take the room of a card that is left out
            cards.append(("surf", surf_card, m.surf))
            widths.append(820)
            sun_w += rest // 2
            moon_w += rest - rest // 2
        else:
            left = 1856 - (230 + 16 if m.water else 0) - 16
            sun_w, moon_w = left // 2, left - left // 2
        if m.water:
            cards.append(("water", water_card, m.water))
            widths.append(230)
        cards += [("day", day_card, m.day), ("moon", moon_card, m.moon)]
        widths += [sun_w, moon_w]

        d = datetime.fromtimestamp(m.now, M.zone(m.tz))
        out: list[Part] = [
            ("header", (0, 0, 1920, 116), (P.clock_label(d, m.hour_format), d.date(), m.title, m.info, m.live,
                                           m.strip, m.pills), lambda c: header_part(c, m)),
            ("hero", (32, 124, 540, 450), (m.hero, m.reason, m.name, m.estimate, m.unit),
             lambda c: hero_card(c, m, 32, 124, 540, 450)),
            ("curve", (588, 124, 1300, 450), (m.table, m.now // 300, m.hours, m.hero is None, m.reason, m.unit, m.tz,
                                             m.hour_format),
             lambda c: curve_part(c, _quantised(m), 588, 124, 1300, 450)),
        ]
        x = 32
        for (name, draw, key), width in zip(cards, widths):
            def paint(c: wx.C, draw: Any = draw, x: int = x, width: int = width) -> None:
                draw(c, m, x, ROW2_Y, width, ROW2_H)

            out.append((name, (x, ROW2_Y, width, ROW2_H), (key, m.unit, m.week[0].label if m.week else ""), paint))
            x += width + 16
        lo_hi = None if m.table is None else (m.table.lo, m.table.hi)
        out.append(("week", (32, WEEK_Y, 1856, week_h), (m.week, lo_hi),
                    lambda c: week_card(c, m, 32, WEEK_Y, 1856, week_h)))
        top = WEEK_Y + week_h + 4

        def foot(c: wx.C) -> None:
            lines = footer_lines(c, m)
            for i, (text, size) in enumerate(lines):
                c.text(32, 1064 - (len(lines) - 1 - i) * 16, text, size, wx.DIM)

        out.append(("footer", (0, top, 1920, 1080 - top), (m.credits, m.notice), foot))
        return out


def _quantised(m: M.Model) -> M.Model:
    """The model as the curve shows it: the "now" line moves every 5 minutes."""
    return replace(m, now=m.now // 300 * 300)


# ---------------------------------------------------------------- the box
def box_picture(m: M.Model, w: int, h: int) -> Image.Image:
    """The picture of a ``tides.board`` box: tide now and next, the moon and 27 hours of the tide. Designed at 960 x
    540 and scaled into the box."""
    w, h = max(1, w), max(1, h)
    s = min(w / 960, h / 540)
    pw, ph = max(1, round(960 * s)), max(1, round(540 * s))
    c = P.canvas(pw, ph, s)
    P.card(c, 4, 4, 952, 532, level="ok" if m.hero else "unknown")
    label = f"Tide  ·  {m.name}" if m.name else "Tide"
    note = "model estimate" if m.estimate else "not for navigation"
    used = c.caps(934, 36, note, 14, wx.SOFT if m.estimate else wx.DIM, anchor="r", bold=m.estimate)
    while label and _caps_width(c, label, 17) > 880 - used:
        label = label[:-2].rstrip() + "…" if len(label) > 2 else ""
    c.caps(26, 37, label, 17, wx.SOFT)
    hero = m.hero
    if hero is None:
        P.sev_glyph(c, 58, 130, 48, "unknown")
        c.text(98, 148, "No tide data", 50, wx.TXT, bold=True)
        for i, line in enumerate(_wrap(c, m.reason, 28, 880, 4)):
            c.text(30, 230 + i * 42, line, 28, wx.SOFT)
    else:
        big_arrow(c, 52, 112, 62, hero.arrow, TIDE)
        _text(c, 96, 128, hero.word, 46, 420, wx.TXT, bold=True)
        c.caps(26, 172, hero.next_word, 17, wx.LABEL)
        _text(c, 22, 262, hero.countdown, 92, 320, wx.TXT)
        _text(c, 360, 222, hero.at, 34, 260, wx.TXT, bold=True)
        c.value(360, 262, hero.height, m.unit, 34, TIDE, wx.LABEL, usize=20)
        moon = m.moon
        r = 58
        wx.moon(c, 932 - r, 150, r, moon.lit / 100, moon.waxing)
        right = 932 - 2 * r - 20
        c.text(right, 136, f"{moon.lit} % lit", 24, wx.TXT, anchor="rs", bold=True)
        c.text(right, 166, moon.name, 19, wx.LABEL, anchor="rs")
        c.caps(right, 194, moon.tides, 14, wx.HUMID if moon.strong else wx.LABEL, anchor="r")
        if hero.then:
            c.text(932, 262, f"{hero.then}  {hero.then_height}", 20, wx.SOFT, anchor="rs")
        seascape(c, _quantised(m), 20, 286, 920, 236, before=3, span=27, big=False)
    out = Image.new("RGB", (w, h), wx.BG)
    out.paste(c.done(pw, ph), ((w - pw) // 2, (h - ph) // 2))
    return out
