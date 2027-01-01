"""The Grid now page (#809, scene ``gridmix``) and the picture of the ``gridmix.mix`` box: the renewable share as one
number, the stacked day with the forecast to tomorrow midnight, the mix, the greenest hours and tomorrow. The values
come from ``render/gridmixmodel.py``. Every colour says which source it is, never how it is. Pillow only, no I/O."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Hashable, Sequence

from PIL import Image

from ttywall.render import gridmixmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

# identity colours of the sources (the approved mockup); no amber, red or state green
COLOURS = {"solar": wx.SUN, "wind": wx.COLD, "hydro": (58, 124, 214), "biomass": (140, 168, 104),
           "geothermal": (178, 132, 108), "other_renewable": (104, 178, 160), "nuclear": (150, 116, 196),
           "storage": (92, 148, 156), "imports": (108, 134, 168), "waste": (122, 128, 100), "other": (100, 110, 130),
           "gas": (126, 118, 132), "coal": (84, 82, 96), "oil": (112, 92, 84)}
LANE_LOW = (30, 44, 52)          # the lane from the least green hour ...
LANE_HIGH = wx.HUMID             # ... to the greenest
Part = tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]
ROW_Y, ROW_H = 776, 264


class Ink:
    """The colours of the data: greyed when the data is old."""

    def __init__(self, old: bool) -> None:
        self.old = old

    def __call__(self, col: tuple) -> tuple:
        if not self.old:
            return col
        grey = int(col[0] * 0.3 + col[1] * 0.59 + col[2] * 0.11)
        return wx.mix((grey, grey, grey), wx.CARD, 0.3)

    @property
    def text(self) -> tuple:
        return wx.LABEL if self.old else wx.TXT


def turbine(c: wx.C, cx: float, cy: float, s: float, col: tuple, rot: float = 20) -> None:
    c.line([(cx, cy), (cx, cy + s * 0.62)], col, width=s * 0.07)
    for k in range(3):
        b = rot + 120 * k
        tip = wx.pol(cx, cy, s * 0.5, b)
        c.poly([wx.pol(cx, cy, s * 0.07, b - 90), tip, wx.pol(cx, cy, s * 0.11, b + 60)], col)
    c.circle(cx, cy, s * 0.07, fill=col)


# ---------------------------------------------------------------- the day
def curve_of(m: M.Model, *, small: bool = False, foot: float = 0) -> P.Curve:
    """The stacked day of the model as a curve of the kit; ``small``: every name in the same size (the box)."""
    ink = Ink(m.old)
    hour = 3600.0
    # where the approved picture has the names: the stacked ones left, at night; the big two where they are big
    at = {"solar": 11.2, "wind": 8.0, "hydro": 2.6, "biomass": 2.6, "gas": 2.6, "coal": 2.6}
    ahead_at = {"solar": 36.5, "wind": 40.0}
    size = {"solar": 30, "wind": 24, "hydro": 15, "biomass": 15}

    def named(key: str) -> float:
        when = m.t0 + at.get(key, 2.6) * hour
        # the last 24 hours have midnight anywhere: a name does not stand on its line
        return when + 4 * hour if m.recent is not None and abs(when - m.mid) < 2 * hour else when

    series = []
    for key, past, ahead in m.stack:
        series.append(P.Series(
            past, ink(COLOURS[key]), dict(m.names).get(key, M.NAMES[key]), forecast=ahead,
            name_size=0 if small else size.get(key, 20), name_at=named(key),
            name_ink=wx.TXT if key in ("hydro", "gas") else wx.SOFT if key == "coal" else None,
            forecast_name=f"{M.NAMES[key]} forecast" if key in ahead_at else "",
            forecast_name_at=m.t0 + ahead_at.get(key, 36) * hour))
    if m.load:
        series.append(P.Series(m.load, ink(wx.TXT), "Load", forecast=m.load_ahead, line=True,
                               name_at=m.t0 + 6.7 * hour, forecast_colour=ink(wx.SOFT), dot=True,
                               forecast_name="Load forecast",
                               forecast_name_at=m.t0 + (29 if small else 27.5) * hour))
    two = m.t1 > m.mid
    days = ((m.t0, "Today"), (m.mid, "Tomorrow")) if two else ((m.t0, "Today"),)
    recent = m.recent is not None
    if recent:                               # ``now`` is past ``t1``: no line, but the head room of the days
        tz, hour = M.zone(m.tz), 3600.0
        days = ()
        if m.mid - m.t0 >= 4 * hour:
            days += ((m.t0, M.day_word(m.t0, m.now, tz).title()),)
        if m.mid < m.t1:
            days += ((m.mid, M.day_word(m.mid, m.now, tz).title() if m.t1 - m.mid >= 3 * hour else ""),)
    return P.Curve(tuple(series), m.t0, m.t1, unit=m.unit, tz=m.tz, hour_format=m.hour_format,
                   now=m.now, vmax=100.0 if m.unit == "%" else None,
                   stacked=True, legend=False, days=days, foot=foot, hours_only=True, minor=3, head="NOW",
                   empty="No history yet" if recent else "No history for today yet")


def curve_part(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float, night: bool = False) -> None:
    """The day card with the lane of the hours under the curve."""
    ink = Ink(m.old)
    unit = "shares in %" if m.unit == "%" else "GW"
    if m.recent is not None:                 # no forecast, so no lane of greenest hours either
        P.curve_card(c, x, y, w, h, "Generation  ·  24 hours of data" if m.old else "Generation  ·  last 24 hours",
                     curve_of(m), note=f"{unit}  ·  stacked", night=night)
        return
    curve = curve_of(m, foot=90)
    carbon = m.measure == "carbon"
    what = "carbon intensity" if carbon else "renewable share"
    label = "Generation  ·  today and tomorrow" if m.t1 > m.mid else "Generation  ·  today"
    px0, px1 = P.curve_card(
        c, x, y, w, h, label, curve, note=f"{unit}  ·  stacked  ·  lane: {what} per hour, brighter = greener",
        night=night)
    have = [v for v in m.lane if v is not None]
    if not have:
        return
    ly, lh = y + h - 86, 40
    n = len(m.lane)
    lo, hi = min(have), max(have)
    span = max(hi - lo, 20.0)
    cw = (px1 - px0) / n
    for i, v in enumerate(m.lane):
        x0 = px0 + cw * i
        if v is None:
            c.rect(x0 + 1.5, ly, cw - 3, lh, wx.CARD, r=5, outline=wx.TRACK, width=1)
            continue
        t = max(0.0, min(1.0, (hi - v if carbon else v - lo) / span)) ** 1.3
        col = ink(wx.mix(LANE_LOW, LANE_HIGH, t))
        c.rect(x0 + 1.5, ly, cw - 3, lh, wx.mix(col, wx.CARD, 0.35) if i >= m.ahead_from else col, r=5)
    names: list[list] = []                       # [centre, half width, words]
    for win in m.windows:
        if win is None or m.old:
            continue
        x0, x1 = px0 + cw * win.first, px0 + cw * (win.first + M.GREENEST_HOURS)
        c.rect(x0 - 2, ly - 4, x1 - x0 + 4, lh + 8, None, r=8, outline=wx.TXT, width=2.5)
        value = f"{win.value:.0f} g" if carbon else f"{win.value:.0f} %"
        s = f"greenest {win.hours}  ·  {value}"
        half = c.tw(s, 20, True) / 2
        names.append([max(px0 + half, min(px1 - half, (x0 + x1) / 2)), half, s])
    if len(names) == 2:                          # late today and early tomorrow: side by side, not on each other
        (a, ha, _), (b, hb, _) = names
        over = a + ha + 28 - (b - hb)
        if over > 0:
            names[0][0], names[1][0] = a - over / 2, b + over / 2
    for cx, _, s in names:
        c.text(cx, ly + lh + 30, s, 20, wx.TXT, anchor="ms", bold=True)


# ---------------------------------------------------------------- the cards
def hero_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    ink = Ink(m.old)
    hero = m.hero
    assert hero is not None
    label = {"wind_solar": "Wind and solar now", "carbon": "Carbon intensity now"}.get(hero.mode, "Renewable now")
    if m.old:
        label = label.replace(" now", ", last known")
    P.card(c, x, y, w, h, label, "g CO2 per kWh" if hero.mode == "carbon" else hero.share_of,
           level="unknown" if m.old else "ok")
    unit = "g" if hero.mode == "carbon" else "%"
    size = 196.0
    while size > 100 and c.tw(hero.value, size) + c.tw(unit, 76) + 10 > w - 56:
        size -= 6
    wn = c.text(x + 28, y + 226, hero.value, size, ink.text)
    c.text(x + 28 + wn + 10, y + 226, unit, 76, wx.LABEL)
    bx, by, bw, bh = x + 28, y + 262, w - 56, 34
    c.rect(bx, by, bw, bh, wx.TRACK)
    px = bx
    for key, part in hero.bar:
        c.rect(px, by, bw * part + (1 if px + bw * part < bx + bw else 0), bh, ink(COLOURS[key]))
        px += bw * part
    if hero.bar_end is not None:
        c.line([(px, by - 8), (px, by + bh + 8)], ink.text, width=3)
    c.text(bx, by + bh + 30, hero.left, 20, wx.SOFT)
    c.text(bx + bw, by + bh + 30, P.fit(c, hero.without or hero.right, 20, bw - c.tw(hero.left, 20) - 20), 20,
           wx.SOFT if hero.without else wx.LABEL, anchor="rs")
    for i, (key, word, number) in enumerate((("solar", "Solar", hero.solar), ("wind", "Wind", hero.wind))):
        yy = y + 428 + i * 116
        col = ink(COLOURS[key])
        if key == "solar":
            wx.icon_sun(c, x + 66, yy - 34, 78, col=col)
        else:
            turbine(c, x + 66, yy - 46, 84, col)
        c.caps(x + 124, yy - 72, word, 17, col)
        c.value(x + 120, yy, number, "" if number in ("–", "---") else hero.unit, 80, ink.text)
        if number == "---":
            c.text(x + 120 + c.tw(number, 80) + 20, yy - 6, "not published yet", 22, wx.LABEL)
    c.line([(x + 28, y + 566), (x + w - 28, y + 566)], wx.CARD_EDGE, width=1.5, round_cap=False)
    pairs = hero.bottom[:2]
    big = 40.0                                   # smaller when two long numbers would meet
    gaps = [12 if b == "---" else None for _, b, _ in pairs]       # words after the dashes, not a unit
    while big > 24 and sum(c.tw(a.upper(), 15, True) * 1.2 + 27 + c.tw(b, big) + c.tw(u, 20) + (g or 0)
                           for (a, b, u), g in zip(pairs, gaps)) > w - 76:
        big -= 2
    for i, (word, number, suffix) in enumerate(pairs):
        left = x + 28 if not i else x + 290
        if i:                                    # a wide pair ends at the card's edge
            wide = c.tw(word.upper(), 15, True) * 1.2 + 16 + c.tw(number, big) + (gaps[i] or 8) + c.tw(suffix, 20)
            left = min(left, x + w - 22 - wide)
        used = c.caps(left, y + 604, word, 15)
        c.value(left + used + 16, y + 608, number, suffix, big, ink.text if not i else wx.SOFT, usize=20,
                gap=gaps[i])


def mix_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    ink = Ink(m.old)
    share = "share of what is published" if any(r.late for r in m.mix) else "share of generation"
    P.card(c, x, y, w, h, "Mix last known" if m.old else "Mix now",
           share if m.unit == "%" else f"GW  ·  {share}")
    share_only = m.unit == "%"
    # a name that does not fit even when small (Other renewables) takes room from the bars
    name_w = max([110.0, *(c.tw(r.name, 18, r.key in ("wind", "solar")) + 2 for r in m.mix
                           if c.tw(r.name, 16, r.key in ("wind", "solar")) > 110)])
    bx = x + 28 + name_w
    bw = x + 438 - bx
    for i, r in enumerate(m.mix):
        ry = y + 72 + i * 32
        big = r.key in ("wind", "solar")
        size = 22
        while size > 16 and c.tw(r.name, size, big) > name_w:
            size -= 1
        c.text(x + 22, ry + 7, P.fit(c, r.name, size, name_w, big), size, ink.text, bold=big)
        if r.late:
            c.text(bx, ry + 7, r.value, 22, ink.text, bold=big)
            c.text(bx + c.tw(r.value, 22, big) + 14, ry + 7, "not published yet", 20, wx.LABEL)
            continue
        c.rect(bx, ry - 10, bw, 20, wx.TRACK, r=5)
        if r.frac > 0:
            c.rect(bx, ry - 10, max(6, bw * r.frac), 20, ink(COLOURS[r.key]), r=5)
        if share_only:
            c.text(x + w - 22, ry + 7, r.pct, 22, ink.text, anchor="rs", bold=big)
        else:
            c.text(x + 534, ry + 7, r.value, 22, ink.text, anchor="rs", bold=big)
            c.text(x + w - 22, ry + 7, r.pct, 20, wx.LABEL, anchor="rs")


def greenest_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    ink = Ink(m.old)
    carbon = m.measure == "carbon"
    P.card(c, x, y, w, h, "Greenest hours", "lowest carbon, four hours in a row" if carbon else
           "best four hours in a row")
    for d, (name, win) in enumerate(zip(("Today", "Tomorrow"), m.windows)):
        xx = x + 24 + d * 286
        if d:
            c.line([(xx - 18, y + 62), (xx - 18, y + h - 26)], wx.CARD_EDGE, width=1.5, round_cap=False)
        c.caps(xx, y + 84, "Today so far" if win and win.so_far and not m.old else name, 16, wx.SOFT)
        if win is None or m.old:
            c.text(xx, y + 172, "–", 70, wx.DIM)
            c.text(xx, y + 234, "data is old" if m.old else "no forecast", 22, wx.LABEL)
            continue
        size = 70.0
        while size > 40 and c.tw(win.hours, size) > 250:
            size -= 2
        c.text(xx, y + 172, win.hours, size, ink.text)
        if carbon:
            c.text(xx, y + 234, f"{win.value:.0f} g CO2/kWh", 24, wx.HUMID, bold=True)
        else:
            c.rect(xx, y + 192, 230, 8, wx.TRACK, r=4)
            c.rect(xx, y + 192, 230 * max(0.0, min(100.0, win.value)) / 100, 8, wx.HUMID, r=4)
            c.text(xx, y + 234, f"{win.value:.0f} % renewable", 24, wx.HUMID, bold=True)


def _against(new: float, old: float | None, more: str, less: str) -> str:
    if old is None:
        return ""
    if new > old * 1.1 and new - old > 0.05:
        return more
    if new < old * 0.9 and old - new > 0.05:
        return less
    return "about the same"


def tomorrow_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    ink = Ink(m.old)
    t = m.tomorrow
    P.card(c, x, y, w, h, "Tomorrow", "forecast  ·  whole day")
    if m.old or (t.share is None and t.carbon is None and t.wind is None and t.solar is None):
        P.sev_glyph(c, x + 46, y + 130, 34, "info")
        c.text(x + 78, y + 138, "Data is old" if m.old else "No forecast", 30, wx.SOFT)
        c.text(x + 30, y + 190, "no outlook is shown" if m.old else "the provider has none for tomorrow now", 20,
               wx.LABEL)
        return
    number, suffix = (f"{t.share:.0f}", "%") if t.share is not None else \
        (f"{t.carbon:.0f}", "g") if t.carbon is not None else ("", "")
    if number:
        size = 120.0                             # three digits end before the column at the right
        while c.tw(number, size) + 8 + c.tw(suffix, 46) > 250:
            size -= 4
        wn = c.text(x + 24, y + 176, number, size, ink.text)
        c.text(x + 24 + wn + 8, y + 176, suffix, 46, wx.LABEL)
    else:
        c.text(x + 24, y + 176, "–", 120, wx.DIM)
    c.text(x + 24, y + 218, "CO2 per kWh expected" if t.share is None and t.carbon is not None
           else "renewable expected", 22, wx.SOFT)
    if t.today_share is not None:
        c.text(x + 24, y + 246, f"today about {t.today_share:.0f} %", 20, wx.LABEL)
    unit = "%" if m.unit == "%" else "GW"
    xx = x + 306
    for i, (key, new, before, more, less) in enumerate((("wind", t.wind, t.today_wind, "windier", "calmer"),
                                                        ("solar", t.solar, t.today_solar, "sunnier", "more cloud"))):
        top = y + 112 + i * 94
        col = ink(COLOURS[key])
        if key == "wind":
            turbine(c, xx + 22, top - 20, 50, col)
        else:
            wx.icon_sun(c, xx + 22, top - 18, 48, col=col)
        if new is None:
            c.text(xx + 58, top, f"{key}: no forecast", 20, wx.LABEL)
            continue
        number = f"{new:.0f}" if new >= 10 or unit == "%" else f"{new:.1f}"
        room = w - 306 - 58 - 20                 # to the card's edge, whatever the numbers are
        words, usize = f"{unit} {key} at most", 19
        while usize > 14 and c.tw(number, 46) + 46 * 0.08 + c.tw(words, usize) > room:
            usize -= 1
        c.value(xx + 58, top, number, words, 46, ink.text, usize=usize)
        if before is not None:
            word = _against(new, before, more, less)
            was = f"{before:.0f}" if before >= 10 or unit == "%" else f"{before:.1f}"
            line, size = f"today {was}  ·  {word}", 20
            while size > 14 and c.tw(line, size) > room:
                size -= 1
            c.text(xx + 58, top + 28, line, size, wx.LABEL)


def recent_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    """What is known of the last 24 hours, in the place of the two cards that need a forecast."""
    ink = Ink(m.old)
    r = m.recent
    assert r is not None
    note = "highest and lowest generation, wind peak"
    if 0 < r.hours < 22:
        note = f"only {r.hours} of the 24 hours are known"
    if r.without:
        note += f"  ·  latest hours {r.without.split(',')[0]}"
    P.card(c, x, y, w, h, "24 hours of data" if m.old else "Last 24 hours", note)
    for i, (name, got) in enumerate((("Highest generation", r.high), ("Lowest generation", r.low),
                                     ("Wind peak", r.wind))):
        xx = x + 24 + i * 400
        if i:
            c.line([(xx - 24, y + 62), (xx - 24, y + h - 26)], wx.CARD_EDGE, width=1.5, round_cap=False)
        c.caps(xx, y + 84, name, 16, wx.SOFT)
        if got is None:
            c.text(xx, y + 172, "–", 70, wx.DIM)
            c.text(xx, y + 234, "not known", 22, wx.LABEL)
            continue
        c.value(xx, y + 172, got[0], "%" if m.unit == "%" else "GW", 70, ink.text, usize=28)
        c.text(xx, y + 234, got[1], 24, wx.SOFT)
        if i == 2:
            turbine(c, xx + 300, y + 142, 84, ink(COLOURS["wind"]))


def header_part(c: wx.C, m: M.Model) -> None:
    d = datetime.fromtimestamp(m.now, M.zone(m.tz))
    P.header(c, m.title, P.clock_label(d, m.hour_format), f"{d:%A}", f"{d.day} {d:%B %Y}", live=m.live,
             live_word=m.live_word, info=m.info, strip=m.strip, alarms=m.pills)


class GridMixScene(P.PartsScene):
    """The full-screen Grid now page."""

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

        def foot(c: wx.C) -> None:
            P.footer(c, "  ·  ".join(m.notes) or "Generation by source")

        tail: Part = ("footer", (0, 1044, 1920, 36), (m.notes,), foot)
        if m.hero is None:
            def empty(c: wx.C) -> None:
                P.card(c, 32, 124, 1856, 916, "Generation", level="unknown")
                P.sev_glyph(c, 960, 500, 64, "unknown")
                reason = m.reason[:1].upper() + m.reason[1:]
                c.text(960, 610, P.fit(c, reason, 40, 1700, True), 40, wx.TXT, anchor="ms", bold=True)
                c.text(960, 660, "The mix is shown as soon as the source delivers it.", 22, wx.LABEL, anchor="ms")

            return [head, ("empty", (32, 124, 1856, 916), (m.reason,), empty), tail]
        # "now" moves on the curve every 5 minutes
        day = (m.stack, m.load, m.load_ahead, m.now // 300, m.lane, m.ahead_from, m.windows, m.measure, m.old, m.unit,
               m.t0, m.t1, m.tz, m.hour_format, self.night)
        outlook: list[Part] = [
            ("greenest", (688, ROW_Y, 580, ROW_H), (m.windows, m.old, m.measure),
             lambda c: greenest_card(c, m, 688, ROW_Y, 580, ROW_H)),
            ("tomorrow", (1284, ROW_Y, 604, ROW_H), (m.tomorrow, m.old, m.unit),
             lambda c: tomorrow_card(c, m, 1284, ROW_Y, 604, ROW_H))]
        if m.recent is not None:
            outlook = [("recent", (688, ROW_Y, 1200, ROW_H), (m.recent, m.old, m.unit),
                        lambda c: recent_card(c, m, 688, ROW_Y, 1200, ROW_H))]
        return [
            head,
            ("hero", (32, 124, 520, 636), (m.hero, m.old), lambda c: hero_card(c, m, 32, 124, 520, 636)),
            ("day", (568, 124, 1320, 636), day, lambda c: curve_part(c, m, 568, 124, 1320, 636, self.night)),
            ("mix", (32, ROW_Y, 640, ROW_H), (m.mix, m.old, m.unit), lambda c: mix_card(c, m, 32, ROW_Y, 640, ROW_H)),
            *outlook,
            tail,
        ]


# ---------------------------------------------------------------- the box
def box_picture(m: M.Model, w: int, h: int) -> Image.Image:
    """The picture of a ``gridmix.mix`` box: the share now and the stacked day. Designed at 960 x 540 and scaled into
    the box."""
    w, h = max(1, w), max(1, h)
    s = min(w / 960, h / 540)
    pw, ph = max(1, round(960 * s)), max(1, round(540 * s))
    c = P.canvas(pw, ph, s)
    c.credit = None
    ink = Ink(m.old)
    hero = m.hero
    if hero is None:
        P.card(c, 4, 4, 952, 532, "Grid now", level="unknown")
        P.sev_glyph(c, 480, 230, 56, "unknown")
        c.text(480, 320, P.fit(c, m.reason[:1].upper() + m.reason[1:], 32, 880, True), 32, wx.TXT, anchor="ms",
               bold=True)
    else:
        P.card(c, 4, 4, 952, 532, level="unknown" if m.old else "ok")
        label = "Wind and solar" if hero.mode == "wind_solar" else "Carbon" if hero.mode == "carbon" else "Renewable"
        label += ", last known" if m.old else " now"
        c.caps(28, 44, label, 20, wx.SOFT)
        if hero.without and hero.mode != "carbon":
            c.text(932, 44, hero.without, 20, wx.SOFT, anchor="rs")
        unit = "g" if hero.mode == "carbon" else "%"
        wn = c.text(24, 152, hero.value, 116, ink.text)
        c.text(24 + wn + 8, 152, unit, 52, wx.LABEL)
        for i, (key, word, number) in enumerate((("solar", "Solar", hero.solar), ("wind", "Wind", hero.wind))):
            left = 390 + i * 280
            c.caps(left, 78, word, 20, ink(COLOURS[key]))
            c.value(left, 142, number, "" if number in ("–", "---") else hero.unit, 60, ink.text)
        P.curve_card(c, 16, 170, 928, 358, None, curve_of(m, small=True))
    out = Image.new("RGB", (w, h), wx.BG)
    out.paste(c.done(pw, ph), ((w - pw) // 2, (h - ph) // 2))
    return out
