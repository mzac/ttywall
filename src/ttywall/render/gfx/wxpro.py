"""Style ``pro`` of the weather scene (#599): the professional page of ``docs/design/weather-mockup-pro.py`` (air temperature,
wind instrument, station plot, pressure, a meteogram of the history, observation table, forecast, rain, sun/UV/moon,
lightning, a METAR-style line and one quality line), drawn from the values of ``weatherdata.pro_data``.

The rules of the design hold: the unit and the statistic next to every number, colour only for a threshold state
(amber warn, red alarm, grey unknown), derived values marked, fixed scales. A value that is None is ``---``; a panel
with no data at all says so."""
from __future__ import annotations

import math
from datetime import datetime

from ttywall.core import wxunits as U
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as K
from ttywall.render.gfx.wxcanvas import (AMBER, BFT_NAME, BG, CARD, CARD_EDGE, DIM, GRID, LABEL, MOON, P_LINE, POINTS16, RAIN, RED, SOFT,
                                         T_LINE, TD_LINE, TRACK, TXT, UNKNOWN, bft, barb, icon, mix, moon, pill, pol, rain_band,
                                         state_col, tendency_glyph, tendency_word, temp_col, ts_symbol, uv_band, windsock, REF_H)
from ttywall.render.gfx.weatherdata import STALE_S  # noqa: F401  (documented limit)
from ttywall.render.gfx.wxdash import NO, beside_title, fnum, sun_countdown

WARN_KMH, ALARM_KMH = 50.0, 75.0      # defaults of the wind limits (10-min max gust), page options or the source override


def make_data(facts, fc_facts, t, o):
    from ttywall.render.gfx.weatherdata import pro_data
    return pro_data(facts, fc_facts, t, o)


def gust_level(g, d):
    if g is None:
        return 0
    return 2 if g >= d["alarm"] else 1 if g >= d["warn"] else 0


def empty_card(c, x, y, w, h, label, note=None, msg="not available from this source"):
    card(c, x, y, w, h, label, note)
    c.text(x + w / 2, y + h / 2 + 6, msg, 15, DIM, anchor="mm")


# ---------------------------------------------------------------- header
def header(c, d):
    y = 54
    place, cond, icon_kind, obs = d["place"], d["condition"], d["icon"], d["obs"]
    cx0 = None
    if d["clock"].endswith("M"):          # 12 h: fit the line left of the wider clock block
        right = c.clock_left(d["clock"], d["weekday"], d["date"]) - 24
        live = 20 + 22 + c.tw(d["live_word"].upper(), 16, True) + 0.14 * 16 * len(d["live_word"])
        seen = live + 28 + c.tw(obs, 18) if obs else live
        short = P.fit(c, cond, 30, 180) if cond else cond
        opts = [(obs, cond), ("", cond), ("", short)] if cond or icon_kind else [(obs, "")]
        choices = [(seen if o else live, (c.tw(s, 30) if s else 0) + 60 if cond or icon_kind else 0) for o, s in opts]
        place, i, cx0 = beside_title(c, place, 40, right, 1060, [*choices, (live, 0)])
        obs, cond = opts[i] if i < len(opts) else ("", "")
        icon_kind = icon_kind if i < len(opts) else ""
    c.text(32, y, place, 40, TXT, bold=True)
    x = 32 + c.tw(place, 40, True) + 20
    lc = K.LIVE if d["live"] else UNKNOWN
    c.circle(x + 7, y - 14, 7, fill=lc)
    c.caps(x + 22, y - 7, d["live_word"], 16, lc)
    if obs:
        c.text(x + 36 + c.tw(d["live_word"].upper(), 16, True) + 0.14 * 16 * len(d["live_word"]) + 14, y - 6, obs, 18, LABEL)
    if cond or icon_kind:
        cw = (c.tw(cond, 30) if cond else 0) + 60
        x0 = 1060 - cw / 2 if cx0 is None else cx0
        if icon_kind:
            icon(c, icon_kind, x0 + 22, y - 14, 52, bg=BG)
        if cond:
            c.text(x0 + 60, y - 4, cond, 30, TXT)
    c.clock_block(d["clock"], d["weekday"], d["date"], y + 2, y - 22, y + 2)
    # METAR-style line + alarms
    y2 = 96
    c.rect(32, y2 - 24, 1856, 34, (15, 19, 27), r=8)
    c.mono(46, y2, d["metar"], 18, SOFT)
    if d["alarms"]:
        xx = 1876
        for lvl, txt in reversed(d["alarms"]):
            col = RED if lvl == 2 else AMBER
            w = c.tw(txt, 14, True) + 24
            c.rect(xx - w, y2 - 20, w, 26, col, r=13)
            c.text(xx - w + 12, y2 - 7, txt, 14, (24, 8, 6), anchor="lm", bold=True)
            xx -= w + 10
    else:
        c.caps(1874, y2 - 1, "no alarms", 13, DIM, anchor="r", bold=False)


# ---------------------------------------------------------------- row A
def card(c, x, y, w, h, label, note=None, level=0):
    edge = {1: mix(AMBER, CARD, 0.45), 2: mix(RED, CARD, 0.35)}.get(level)
    c.rect(x, y, w, h, CARD, r=14, outline=edge or CARD_EDGE, width=1.5 if edge else 1)
    c.caps(x + 22, y + 32, label, 15)
    if note:
        c.caps(x + w - 20, y + 32, note, 13, DIM, anchor="r", bold=False)


def temp_card(c, x, y, w, h, d):
    t, u = d["temp"], d["u"].temp
    if t is None:
        return empty_card(c, x, y, w, h, "Air temperature", f"{u.label} · 2 m")
    card(c, x, y, w, h, "Air temperature", f"{u.label} · 2 m")
    tx, top, bot = x + 40, y + 62, y + 296
    scale = U.TEMP_SCALE[u.key]

    def at(s):         # a value of the scale's unit
        return bot - (min(max(s, scale.lo), scale.hi) - scale.lo) / (scale.hi - scale.lo) * (bot - top)

    def ty(v):         # a reading
        return at(u.v(v))

    c.rect(tx - 9, top - 9, 18, bot - top + 24, TRACK, r=9)
    c.circle(tx, bot + 20, 19, fill=TRACK)
    for s in scale.ticks:
        c.line([(tx + 14, at(s)), (tx + 20, at(s))], DIM, width=1.5, round_cap=False)
        c.text(tx + 24, at(s) + 5, f"{s:g}", 12, DIM)
    col = temp_col(t)
    c.rect(tx - 5, ty(t), 10, bot - ty(t) + 16, col, r=5)
    c.circle(tx, bot + 20, 13, fill=col)
    for v in (d["hi"], d["lo"]):
        if v is not None:
            c.line([(tx - 14, ty(v)), (tx - 6, ty(v))], SOFT, width=2, round_cap=False)
    hx = x + 96
    num = fnum(u.v(t))
    c.text(hx, y + 172, num, 122 if u.native else c.fit(num, 122, w - (hx - x) - 20), TXT)
    ch = d["temp_24h"]
    rows = (("max", fnum(u.v(d["hi"])), f"@{d['hi_t']}" if d["hi_t"] else ""), ("min", fnum(u.v(d["lo"])), f"@{d['lo_t']}" if d["lo_t"] else ""),
            ("Td", fnum(u.v(d["dew"])), f"RH {d['rh']:.0f} %" if d["rh"] is not None else ""),
            ("feels", fnum(u.v(d["feels"])), "" if ch is None else f"Δ24h {'+' if ch >= 0 else '−'}{abs(u.diff(ch)):.1f}"))
    for i, (lab, val, extra) in enumerate(rows):
        yy = y + 222 + i * 38
        c.caps(hx + 2, yy, lab, 13, LABEL)
        c.value(hx + 64, yy + 2, val, None, 30, fill=TXT if i < 3 else SOFT)
        c.text(hx + 160, yy, extra, 17, LABEL)
    if d["feels"] is not None:
        c.caps(x + w - 20, y + h - 14, "feels: " + ("derived" if d["feels_derived"] else "from the source"), 11, DIM, anchor="r", bold=False)


def sock_geometry(x, y):
    return x + 410 + 86, y + 170, y + 58


def wind_card(c, x, y, w, h, d):
    v, g, l, r3, u = d["wind"], d["gust"], d["lull"], d["wind_now"], d["u"].wind
    if v is None:
        return empty_card(c, x, y, w, h, "Wind", f"{u.label} · true")
    lvl = gust_level(g, d)
    wl, al = d["warn"], d["alarm"]
    card(c, x, y, w, h, "Wind", f"{u.label} · true · limits on gust {u.limit(wl)} / {u.limit(al)}", level=lvl)
    calm = v / 1.852 < 1
    cx, cy, R = x + 196, y + 206, 156
    ring = U.WIND_PRO[u.key]
    vmax, b0, span = u.design(ring.hi), 210.0, 300.0

    def sb(k):
        return b0 + min(u.v(k), ring.hi) / ring.hi * span

    # limit band on the speed scale (statistic: 10-min max gust)
    c.arc(cx, cy, R, sb(0), sb(wl) - 0.6, 9, TRACK)
    c.arc(cx, cy, R, sb(wl) + 0.6, sb(al) - 0.6, 9, mix(AMBER, CARD, 0.72))
    c.arc(cx, cy, R, sb(al) + 0.6, sb(vmax), 9, mix(RED, CARD, 0.68))
    fill = state_col(gust_level(v, d)) if gust_level(v, d) else SOFT
    c.arc(cx, cy, R, sb(0), sb(v), 9, fill)
    for k, col, wd, ln in ((g, state_col(lvl) if lvl else TXT, 3.5, 13), (l, LABEL, 2.5, 10), (r3, (130, 200, 255), 2, 8)):
        if k is not None:
            c.line([pol(cx, cy, R - ln, sb(k)), pol(cx, cy, R + ln, sb(k))], col, width=wd)
    for s in ring.ticks:
        px, py = pol(cx, cy, R + 22, b0 + s / ring.hi * span)
        kc = mix(AMBER, LABEL, 0.3) if s == u.v(wl) else mix(RED, LABEL, 0.3) if s == u.v(al) else DIM
        c.text(px, py + 4, f"{s:g}", 12, kc, anchor="ms")
    # compass face
    rim = 128
    b = d["dir"]
    lo, hi = d["dir_min"], d["dir_max"]
    c.circle(cx, cy, rim + 1, fill=mix(CARD, BG, 0.45))
    if lo is not None and hi is not None and not calm:
        if hi < lo:
            hi += 360
        c.arc(cx, cy, rim - 7, lo, hi, 14, (52, 64, 86))
        for bb in (lo, hi):     # 10-min min / max direction markers
            c.line([pol(cx, cy, rim + 2, bb), pol(cx, cy, rim - 16, bb)], SOFT, width=2)
    c.circle(cx, cy, rim, outline=(66, 75, 94), width=1.5)
    for bb in range(0, 360, 10):
        major = bb % 90 == 0
        ln = 13 if major else 8 if bb % 30 == 0 else 5
        c.line([pol(cx, cy, rim, bb), pol(cx, cy, rim - ln, bb)], SOFT if major else (78, 88, 108), width=2 if major else 1.2,
               round_cap=False)
    for bb in range(0, 360, 30):
        if bb % 90:
            px, py = pol(cx, cy, rim - 22, bb)
            c.text(px, py + 4, f"{bb // 10:02d}", 11, DIM, anchor="ms")
    for i, lab in enumerate("NESW"):
        bb = i * 90
        if b is not None and abs((bb - b + 180) % 360 - 180) < 12 and not calm:
            continue
        px, py = pol(cx, cy, rim - 26, bb)
        c.text(px, py, lab, 20, TXT if lab == "N" else SOFT, anchor="mm", bold=True)
    if not calm:
        if b is not None:
            tip = pol(cx, cy, rim - 34, b)
            c.poly([tip, pol(cx, cy, rim + 12, b - 9), pol(cx, cy, rim + 1, b), pol(cx, cy, rim + 12, b + 9)], TXT)
            c.text(cx, cy - 50, f"{round(b) % 360:03d}°  {POINTS16[round(b / 22.5) % 16]}", 20, SOFT, anchor="ms", bold=True)
        b3 = d["dir_now"]
        if b3 is not None:
            c.poly([pol(cx, cy, rim - 4, b3), pol(cx, cy, rim - 16, b3 - 3), pol(cx, cy, rim - 16, b3 + 3)], (130, 200, 255))
        big = u.f(v)
        c.text(cx, cy + 34, big, 104 if u.native else c.fit(big, 104, 172), state_col(gust_level(v, d)), anchor="ms")
    else:
        c.text(cx, cy + 14, "CALM", 44, SOFT, anchor="ms", bold=True)
    c.caps(cx, cy + 62, d["wind_words"], 12, LABEL, anchor="m")
    # (windsock: drawn by the scene)
    rx = x + 410
    # stripe scale: each stripe ~3 kt, fully out at 15 kt (28 km/h)
    sx0, sy0, sw = rx + 8, y + 210, 286
    k = v / 1.852
    out = min(5, int(k / 3 + 1e-9))
    for i in range(5):
        cx0 = sx0 + i * sw / 5
        on = i < out
        base = (255, 106, 0) if i % 2 == 0 else (236, 238, 242)
        c.rect(cx0 + 1.5, sy0, sw / 5 - 3, 12, base if on else mix(base, CARD, 0.8), r=2)
        c.text(cx0 + sw / 5, sy0 + 30, u.f((i + 1) * 3 * 1.852), 12, DIM, anchor="rs")
    c.text(sx0, sy0 + 30, "0", 12, DIM)
    # readout grid: every value with its statistic
    if d["dir_min"] is not None and d["dir_max"] is not None:
        vrb = (d["dir_max"] - d["dir_min"]) % 360 >= 60 and k > 3
        dr = f"{round(d['dir_min']) % 360:03d}V{round(d['dir_max']) % 360:03d}" if vrb else \
            f"{round(d['dir_min']) % 360:03d}–{round(d['dir_max']) % 360:03d}"
    else:
        dr = NO
    r3s = NO if r3 is None else u.f(r3) + ("" if d["dir_now"] is None else f" / {round(d['dir_now']) % 360:03d}°")
    cells = ((d["wind_words"], u.f(v), None), ("10-min gust", NO if g is None else u.f(g), state_col(lvl) if lvl else None),
             ("10-min lull", NO if l is None else u.f(l), None), ("3-s", r3s, None), ("10-min dir", dr, None),
             ("max gust today", d["gust_max_s"] or NO, None))
    for i, (lab, val, col) in enumerate(cells):
        gx = rx + 8 + (i % 3) * 98
        gy = y + 266 + (i // 3) * 54
        c.text(gx, gy, lab if len(lab) < 14 else lab[:14], 12, LABEL)
        size = 30 if i < 3 else 17
        c.text(gx, gy + 30 if i < 3 else gy + 25, val, size if u.native else c.fit(val, size, 94), col or (TXT if i < 3 else SOFT))
    f_ = bft(v)
    c.text(sx0 + sw, sy0 - 8, f"Beaufort {f_} {BFT_NAME[f_].lower()}  ·  stripes {out}/5", 12, SOFT, anchor="rs")


def sock_spec(d):
    if d["wind"] is None:
        return None
    return sock_geometry(*PL["wind"][:2])


def plot_card(c, x, y, w, h, d):
    p = d["plot"]
    if not p or p["wind_kn"] is None and p["t"] == NO:
        return empty_card(c, x, y, w, h, "Station plot", "auto")
    card(c, x, y, w, h, "Station plot", "auto")
    cx, cy = x + w / 2 + 10, y + 192
    col = TXT
    if p["wind_kn"] is not None:
        if p["wind_kn"] < 2.5 or p["dir"] is None:
            barb(c, cx, cy, 0, 0, 118, col, width=2.6, calm_r=12)
        else:
            barb(c, cx, cy, p["dir"], p["wind_kn"], 118, col, width=2.6, calm_r=12)
    s = 14
    c.poly([(cx, cy - s), (cx - s * 0.9, cy + s * 0.6), (cx + s * 0.9, cy + s * 0.6)], CARD, outline=col, width=2.5)
    c.halo_text(cx - 30, cy - 40, p["t"], 40, col, CARD, anchor="rs")
    c.halo_text(cx - 30, cy + 72, p["td"], 40, col, CARD, anchor="rs")
    c.halo_text(cx + 30, cy - 40, p["slp"], 40, col, CARD, anchor="ls")
    tw_ = c.halo_text(cx + 30, cy + 20, p["chg"].replace("-", "−"), 30, col, CARD, anchor="ls")
    if p["code"] is not None:
        tendency_glyph(c, cx + 36 + tw_, cy + 2, p["code"], 22, 16, col, width=2.2)
    if p["ww"] == "ts":
        ts_symbol(c, cx - 104, cy + 22, 30, col)
    ky = y + h - 46
    c.text(x + 22, ky, p["key"][0], 13, DIM)
    c.text(x + 22, ky + 20, p["key"][1], 13, DIM)


def baro_card(c, x, y, w, h, d):
    p, p3, u = d["press"], d["press_3h"], d["u"].press
    if p is None:
        return empty_card(c, x, y, w, h, "Pressure", f"{u.label} · MSL")
    dp = None if p3 is None else p - p3
    lvl = 1 if dp is not None and dp <= -3.6 else 0
    card(c, x, y, w, h, "Pressure", f"{u.label} · MSL", level=lvl)
    cx, cy, R = x + w / 2, y + 170, 104
    scale = U.PRESS_SCALE[u.key]
    b0, span = 225.0, 270.0

    def at(s):         # a value of the scale's unit
        return b0 + (min(max(s, scale.lo), scale.hi) - scale.lo) / (scale.hi - scale.lo) * span

    def pb(v):         # a reading
        return at(u.v(v))

    c.arc(cx, cy, R, at(scale.lo), at(scale.hi), 10, TRACK, caps=True)
    for s in scale.ticks:
        big = s in U.PRESS_MAJOR[u.key]
        c.line([pol(cx, cy, R + 8, at(s)), pol(cx, cy, R + (18 if big else 13), at(s))], (90, 100, 120), width=1.5,
               round_cap=False)
        if s in (scale.lo, scale.hi):
            px, py = pol(cx, cy, R + 26, at(s))
            c.text(px, py + 4, f"{s:g}", 12, DIM, anchor="ms")
    if p3 is not None:
        a, b = sorted((pb(p3), pb(p)))
        c.arc(cx, cy, R, a, b, 10, state_col(lvl) if lvl else SOFT, caps=True)
        gb = pb(p3)
        c.poly([pol(cx, cy, R - 8, gb), pol(cx, cy, R - 24, gb - 5), pol(cx, cy, R - 24, gb + 5)], CARD, outline=LABEL,
               width=1.5)
    nb = pb(p)
    c.poly([pol(cx, cy, R - 4, nb), pol(cx, cy, R + 20, nb - 6), pol(cx, cy, R + 20, nb + 6)], TXT)
    c.text(cx, cy + 6, u.f(p), 54, TXT, anchor="ms")
    code = d["code"]
    tc = state_col(lvl) if lvl else SOFT
    if dp is not None:
        s = f"{'+' if dp >= 0 else '−'}{abs(u.diff(dp)):.{u.digits}f}/3h"
        sw_ = c.tw(s, 20)
        if code is not None:
            tendency_glyph(c, cx - (sw_ + 34) / 2, cy + 22, code, 22, 14, tc)
        c.text(cx - (sw_ + 34) / 2 + 32, cy + 38, s, 20, tc)
        c.text(cx, cy + 62, (f"a={code}  " if code is not None else "") + tendency_word(dp), 14, LABEL, anchor="ms")
    yy = y + 294
    c.caps(x + 22, yy, "max", 12)
    c.text(x + 66, yy, NO if d["p_max"] is None else u.f(d["p_max"]) + (f" @{d['p_max_t']}" if d["p_max_t"] else ""), 16, SOFT)
    c.caps(x + 22, yy + 22, "min", 12)
    c.text(x + 66, yy + 22, NO if d["p_min"] is None else u.f(d["p_min"]) + (f" @{d['p_min_t']}" if d["p_min_t"] else ""), 16, SOFT)
    if d["outlook"]:
        c.caps(x + 22, yy + 48, "outlook", 12)
        c.text(x + 22, yy + 68, d["outlook"], 17, SOFT)


# ---------------------------------------------------------------- meteogram
def _hm(ts, tz):
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def _plabel(c, x, y, name, unit, *swatches):
    w = c.text(x + 22, y + 14, name, 14, SOFT, bold=True)
    c.text(x + 22 + w + 6, y + 14, unit, 11, DIM)
    for i, col in enumerate(swatches):
        c.line([(x + 22 + i * 26, y + 30), (x + 40 + i * 26, y + 30)], col, width=3 - i)


def _psum(c, x1, y, vals, sub, room=None):
    """The current values beside a panel and a line under them (made smaller to stay within ``room``)."""
    sx = x1 + 24
    for s, col in vals:
        sx += c.text(sx, y + 22, s, 24, col) + 14
    if sub:
        c.text(x1 + 24, y + 42, sub, 13 if room is None else c.fit(sub, 13, room), LABEL)
    return sx


def _nice(lo, hi, step):
    a = step * math.floor(lo / step)
    b = step * math.ceil(hi / step)
    return (a, b if b > a else a + step)


def meteogram(c, x, y, w, h, d):
    hours = d["hours"]
    ut, up, uw, ur = d["u"].temp, d["u"].press, d["u"].wind, d["u"].rain
    short = " (all kept)" if d["span_short"] else ""
    if not (d["hist_temp"] or d["hist_press"] or d["rows"]):
        return empty_card(c, x, y, w, h, f"Meteogram  ·  last {hours:g} h{short}", msg="no history from this source")
    card(c, x, y, w, h, f"Meteogram  ·  last {hours:g} h{short}", "time local · now at the right")
    x0, x1 = x + 186, x + w - 300
    now = d["now"]
    tz = d["tzinfo"]
    span = hours * 3600.0
    t0 = now - span

    def tx(ts):
        return x0 + (ts - t0) / span * (x1 - x0)

    panels = {"T": (y + 50, y + 126), "P": (y + 136, y + 180), "B": (y + 186, y + 226), "W": (y + 228, y + 266),
              "R": (y + 274, y + 298)}
    every = 6 if hours >= 36 else 3 if hours >= 18 else 2 if hours >= 10 else 1
    dt = datetime.fromtimestamp(t0, tz)
    first = datetime(dt.year, dt.month, dt.day, dt.hour, tzinfo=tz).timestamp() + 3600
    ts_ = first
    while ts_ <= now:
        hh = datetime.fromtimestamp(ts_, tz).hour
        if hh % every == 0:
            X = tx(ts_)
            c.line([(X, y + 50), (X, y + 302)], GRID, width=1, round_cap=False)
            c.text(X, y + h - 6, f"{hh:02d}", 13, DIM, anchor="ms")
        ts_ += 3600
    c.line([(x1, y + 48), (x1, y + 304)], SOFT, width=1.5, round_cap=False)
    c.text(x1, y + h - 6, "now", 13, SOFT, anchor="ms", bold=True)
    for key, (a, b) in panels.items():
        c.line([(x0, b), (x1, b)], (44, 52, 68), width=1, round_cap=False)

    def xs_of(n):
        return [tx(t0 + span * i / (n - 1)) for i in range(n)]

    rows = d["rows"]                  # hourly, newest first: {ts, dew, wind, gust, dir, rain}
    # panel T/Td: axis snapped to 5 degrees
    a, b = panels["T"]
    T = d["hist_temp"]
    tdp = [(r["ts"] + 1800, r["dew"]) for r in rows if r["dew"] is not None]
    if T:
        allv = [ut.v(v) for v in T + [v for _, v in tdp]]
        step_t = U.TEMP_SCALE[ut.key].step
        lo, hi = _nice(min(allv), max(allv), step_t)

        def at_t(s):
            return b - (s - lo) / (hi - lo) * (b - a)

        def yT(v):
            return at_t(ut.v(v))

        for s in (lo, hi):
            c.text(x0 - 8, at_t(s), f"{s:g}", 12, DIM, anchor="ra" if s == hi else "rd")
        s = lo + step_t
        while s < hi:
            c.line([(x0, at_t(s)), (x1, at_t(s))], (30, 37, 50), width=1, round_cap=False)
            s += step_t
        xs = xs_of(len(T))
        if len(tdp) >= 2:
            tdp = sorted(tdp)
            td_pts = [(tx(ts), yT(v)) for ts, v in tdp]
            for i in range(0, len(td_pts) - 1, 2):
                c.line(td_pts[i:i + 2], TD_LINE, width=2)
        c.line([(xs[i], yT(v)) for i, v in enumerate(T)], T_LINE, width=3)
        for idx in {T.index(max(T)), T.index(min(T))}:
            c.circle(xs[idx], yT(T[idx]), 4.5, fill=TXT)
        _psum(c, x1, a, [(fnum(ut.v(d["temp"])), T_LINE)] + ([(fnum(ut.v(d["dew"])), TD_LINE)] if d["dew"] is not None else []),
              f"max {fnum(ut.v(d['hi']))}" + (f" @{d['hi_t']}" if d["hi_t"] else "") + f"   min {fnum(ut.v(d['lo']))}" + (f" @{d['lo_t']}" if d["lo_t"] else ""))
    else:
        c.text((x0 + x1) / 2, (a + b) / 2, NO, 15, DIM, anchor="mm")
    _plabel(c, x, a, "T / Td", ut.label, T_LINE, TD_LINE)
    # panel P: axis snapped to 5 hPa
    a, b = panels["P"]
    P = d["hist_press"]
    if P:
        step_p = U.PRESS_SCALE[up.key].step
        lo = step_p * math.floor(min(up.v(v) for v in P) / step_p)
        hi = max(lo + 2 * step_p, step_p * math.ceil(max(up.v(v) for v in P) / step_p))

        def at_p(s):
            return b - (s - lo) / (hi - lo) * (b - a)

        def yP(v):
            return at_p(up.v(v))

        for s in (lo, hi):
            c.text(x0 - 8, at_p(s), f"{round(s, 2):g}", 12, DIM, anchor="ra" if s == hi else "rd")
        xs = xs_of(len(P))
        c.line([(xs[i], yP(v)) for i, v in enumerate(P)], P_LINE, width=3)
        dp = None if d["press"] is None or d["press_3h"] is None else d["press"] - d["press_3h"]
        sx = _psum(c, x1, a, [(up.f(P[-1]), P_LINE)], None)
        if d["code"] is not None:
            tendency_glyph(c, sx + 12, a + 4, d["code"], 18, 12, SOFT)
        if dp is not None:
            c.text(sx + 38, a + 16, (f"a={d['code']}  " if d["code"] is not None else "") + f"{'+' if dp >= 0 else '−'}{abs(up.diff(dp)):.{up.digits}f}/3h", 16,
                   AMBER if dp <= -3.6 else SOFT)
            c.text(x1 + 24, a + 38, tendency_word(dp), 14, LABEL)
    else:
        c.text((x0 + x1) / 2, (a + b) / 2, NO, 15, DIM, anchor="mm")
    _plabel(c, x, a, "Pressure", "hPa MSL" if up.native else up.label, P_LINE)   # no room for both beside the axis
    # barbs, hourly (kt)
    a, b = panels["B"]
    for r in rows:
        if r["wind"] is None or r["dir"] is None or (hours > 24 and (r["ts"] // 3600) % 2):   # a barb is 23 wide: every other hour on 48 h
            continue
        X = tx(r["ts"] + 1800)
        if X < x0 or X > x1:
            continue
        barb(c, X, (a + b) / 2, r["dir"], r["wind"] / 1.852, 23, SOFT, width=1.7, calm_r=4)
    _plabel(c, x, a + 6, "Barbs", "kt, hourly" if hours <= 24 else "kt, 2-hourly")
    # wind speed / gust (fixed 0..100 km/h axis with the limit lines)
    a, b = panels["W"]
    wr = [r for r in rows if r["wind"] is not None and x0 <= tx(r["ts"] + 1800) <= x1]
    if wr:
        gmax = max([r["gust"] for r in wr if r["gust"] is not None] + [r["wind"] for r in wr])
        axis = U.WIND_PRO[uw.key]
        top = axis.hi if uw.v(gmax) > axis.step else axis.step

        def yW(v):
            return b - min(uw.v(v), top) / top * (b - a)

        step = (x1 - x0) / max(1, hours)
        for r in wr:
            X = tx(r["ts"])
            if r["gust"] is not None:
                lv = gust_level(r["gust"], d)
                c.rect(X + 2, yW(r["gust"]), max(1, step - 4), b - yW(r["gust"]),
                       mix(state_col(lv) if lv else (120, 132, 156), CARD, 0.55), r=1.5)
        c.line([(tx(r["ts"] + 1800), yW(r["wind"])) for r in sorted(wr, key=lambda r: r["ts"])], TXT, width=2.5)
        for lim, col in ((d["warn"], AMBER), (d["alarm"], RED)):
            if uw.v(lim) <= top:
                for xx in range(int(x0), int(x1), 14):
                    c.line([(xx, yW(lim)), (xx + 7, yW(lim))], mix(col, CARD, 0.3), width=1.2, round_cap=False)
        c.text(x0 - 8, yW(uw.design(top)), f"{top:g}", 12, DIM, anchor="ra")
        c.text(x0 - 8, b, "0", 12, DIM, anchor="rd")
        _psum(c, x1, a - 6, [(uw.f(d["wind"]), TXT)] + ([(f"G{uw.f(d['gust'])}", state_col(gust_level(d['gust'], d)))] if d["gust"] is not None else []),
              d["gust_max_line"], None if uw.native else x + w - 14 - (x1 + 24))
    else:
        c.text((x0 + x1) / 2, (a + b) / 2, NO, 15, DIM, anchor="mm")
    _plabel(c, x, a, "Wind", uw.label)
    # rain bars + lightning ticks
    a, b = panels["R"]
    rr = [(r["ts"], r["rain"]) for r in rows if r["rain"] is not None]
    if rr:
        tops = U.RAIN_TOPS[ur.key]
        most = ur.v(max(v for _, v in rr))
        rmax = next((t for t in tops if most <= t), tops[-1])
        step = (x1 - x0) / max(1, hours)
        for ts, v in rr:
            X = tx(ts)
            if v <= 0 or X < x0 - 1:
                continue
            hh = max(2, (b - a) * min(ur.v(v), rmax) / rmax)
            c.rect(X + 2, b - hh, max(1, step - 4), hh, AMBER if v >= 7.7 else RAIN, r=1.5)
        c.text(x0 - 8, a, f"{rmax:g}", 12, DIM, anchor="ra")
    if d["strike_ts"] is not None and t0 <= d["strike_ts"] <= now:
        X = tx(d["strike_ts"])
        km = d["last_km"]
        c.line([(X, a - 2), (X, a + 6)], RED if km is not None and km < 10 else AMBER if km is not None and km < 20 else K.BOLT, width=1.5,
               round_cap=False)
    _plabel(c, x, a, "Rain", f"{ur.label}/h · LTG ticks")
    tot = d["rain_total"]
    ns = d["strikes"]
    over = f"mm in {hours:g} h" if ur.native else f"{ur.label}, last {hours:g} h"
    _psum(c, x1, a - 6, [(fnum(ur.v(tot), ur.digits), RAIN)], f"{over}  ·  " + ("no strikes" if not ns else f"{ns} strikes" if ns is not None else "no lightning sensor"))


# ---------------------------------------------------------------- bottom row
def obs_table(c, x, y, w, h, d):
    rows = d["obs_rows"]
    if not rows:
        return empty_card(c, x, y, w, h, "Observations  ·  hourly, newest first", msg="no hourly observations from this source")
    st = d["obs_stride"]
    card(c, x, y, w, h, "Observations  ·  " + ("hourly, newest first" if st == 1 else f"every {st} h, rain summed"))
    cols = (("TIME", 0, "l"), ("WIND", 66, "l"), ("T", 236, "r"), ("Td", 300, "r"), ("RH", 352, "r"), ("QNH", 436, "r"),
            ("3h", 504, "r"), ("RAIN", 572, "r"))
    x0 = x + 24
    for name, off, al in cols:
        c.mono(x0 + off, y + 62, name, 14, DIM, anchor="ls" if al == "l" else "rs")
    c.line([(x0, y + 70), (x + w - 24, y + 70)], GRID, width=1, round_cap=False)
    for r, row in enumerate(rows[:5]):
        yy = y + 94 + r * 22
        for (name, off, al), cell in zip(cols, row):
            val, lvl = cell
            col = state_col(lvl) if lvl and lvl > 0 else UNKNOWN if lvl == -1 else (SOFT if r else TXT)
            c.mono(x0 + off, yy, val, 17, col, anchor="ls" if al == "l" else "rs", bold=(r == 0))


def forecast_card(c, x, y, w, h, d):
    cols = d["fc"]
    if not cols:
        return empty_card(c, x, y, w, h, "Forecast", d["fc_note"] or None, msg="no forecast source")
    card(c, x, y, w, h, "Forecast", d["fc_note"] or None)
    cw = (w - 28) / max(5, len(cols))
    for i, (day, kind, hi, lo, pp) in enumerate(cols):
        cx = x + 14 + cw * (i + 0.5)
        c.caps(cx, y + 62, day, 13, SOFT, anchor="m")
        if kind:
            icon(c, kind, cx, y + 98, 46)
        if hi is not None:
            c.text(cx, y + 150, f"{d['u'].temp.f(hi, 0)}°", 24, TXT, anchor="ms")
        if lo is not None:
            c.text(cx, y + 172, f"{d['u'].temp.f(lo, 0)}°", 17, LABEL, anchor="ms")
        if pp is not None:
            c.text(cx, y + h - 6, f"{pp:.0f}%", 13, RAIN if pp >= 50 else LABEL, anchor="ms")


def rain_card(c, x, y, w, h, d):
    today, rate, u = d["rain_today"], d["rain_rate"], d["u"].rain
    if today is None:
        return empty_card(c, x, y, w, h, "Rain", u.label)
    lvl = 0 if rate is None else 2 if rate >= 50 else 1 if rate >= 7.7 else 0
    card(c, x, y, w, h, "Rain", u.label, level=lvl)
    c.value(x + 22, y + 104, fnum(u.v(today), u.digits), "today", 54, usize=15)
    c.caps(x + 22, y + 134, "rate", 11)
    c.text(x + 62, y + 136, NO if rate is None else f"{u.f(rate)} {u.label}/h  {rain_band(rate)[1].lower()}", 17, state_col(lvl) if lvl else SOFT)
    for i, (lab, v) in enumerate((("yday", d["rain_yday"]), ("month", d["rain_month"]), ("year", d["rain_year"]))):
        xx = x + 22 + i * 64
        c.caps(xx, y + 162, lab, 10)
        shown = u.v(v)
        c.text(xx, y + 182, NO if shown is None else f"{shown:.{u.digits}f}" if shown < 100 else f"{shown:.0f}", 16, SOFT)


def sky_card(c, x, y, w, h, d):
    card(c, x, y, w, h, "Sun · UV · moon")
    u = d["uv"]
    if u is not None:
        u = max(0.0, u)
        col, word = uv_band(u)
        c.text(x + 22, y + 98, f"{u:.0f}", 50, TXT)
        pill(c, x + 22 + c.tw(f"{u:.0f}", 50) + 10, y + 82, f"UV {word.upper()}", 12, (14, 18, 26), col, pad=9, h=22)
    else:
        c.text(x + 22, y + 98, NO, 50, DIM)
    c.text(x + 22, y + 128, NO + " W/m²  solar" if d["solar"] is None else f"{d['solar']:.0f} W/m²  solar", 16, SOFT)
    if d["sunrise"] is not None:
        c.text(x + 22, y + 156, f"↑ {_mm(d['sunrise'])}   ↓ {_mm(d['sunset'])}", 16, SOFT)
        count = sun_countdown(d["sunrise"], d["sunset"], d["now_min"])
        if count:
            left, words = count
            word = "sunrise in" if words == "to sunrise" else "day left"
            c.text(x + 22, y + 180, f"{word} {left // 60} h {left % 60:02d}", 13, LABEL)
    moon(c, x + w - 38, y + 82, 18, d["moon_lit"], d["moon_waxing"])
    c.text(x + w - 38, y + 122, f"{d['moon_lit'] * 100:.0f}%", 14, MOON, anchor="ms")


def _mm(m):
    m = int(m) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def lightning_card(c, x, y, w, h, d):
    n = d["strikes"]
    if n is None:
        return empty_card(c, x, y, w, h, "Lightning", d["strike_window"])
    near, ago, u = d["last_km"], d["last_ago_min"], d["u"].dist
    lvl = 2 if n and near is not None and near < 10 and (ago is None or ago <= 15) else 1 if n and near is not None and near < 20 else 0
    card(c, x, y, w, h, "Lightning", d["strike_window"], level=lvl)
    c.text(x + 22, y + 104, f"{n}", 54, state_col(lvl) if lvl else SOFT)
    c.text(x + 22 + c.tw(f"{n}", 54) + 8, y + 104, "strikes", 15, LABEL)
    if near is not None:
        c.caps(x + 22, y + 134, "last", 11)
        c.text(x + 62, y + 136, f"{u.f(near)} {u.label}", 17, state_col(lvl) if lvl else SOFT)
        c.text(x + w - 20, y + 136, d["last_ago_s"], 13, LABEL, anchor="rs")
    # distance strip: the last strike by distance only (no bearing)
    bx, bw, by = x + 22, w - 44, y + 168
    c.rect(bx, by, bw, 8, TRACK, r=4)
    c.rect(bx, by, bw * 10 / 40, 8, mix(RED, CARD, 0.6), r=4)
    c.rect(bx + bw * 10 / 40, by, bw * 10 / 40, 8, mix(AMBER, CARD, 0.7), r=0)
    if n and near is not None:
        c.circle(bx + bw * min(near, 40) / 40, by + 4, 3.2, fill=K.BOLT)
    for km in (0, 10, 20, 40):
        c.text(bx + bw * km / 40, by + 24, u.f(km), 10, DIM, anchor="ms")


def quality_line(c, d):
    c.text(32, 1066, d["quality"], 14, DIM)


# ---------------------------------------------------------------- page
def layout():
    m, g = 32, 20
    ya, ha = 124, 368
    r = {}
    xs = m
    for name, wd in (("temp", 392), ("wind", 720), ("plot", 330), ("baro", 1856 - 392 - 720 - 330 - 3 * g)):
        r[name] = (xs, ya, wd, ha)
        xs += wd + g
    yb = ya + ha + g
    r["meteo"] = (m, yb, 1856, 322)
    yc = yb + 322 + g
    hc = 1044 - yc
    xs = m
    for name, wd in (("obs", 724), ("forecast", 380), ("rain", 226), ("sky", 226),
                     ("lightning", 1856 - 724 - 380 - 226 - 226 - 4 * g)):
        r[name] = (xs, yc, wd, hc)
        xs += wd + g
    return r


PL = layout()
CARDS = (("temp", temp_card), ("wind", wind_card), ("plot", plot_card), ("baro", baro_card), ("meteo", meteogram),
         ("obs", obs_table), ("forecast", forecast_card), ("rain", rain_card), ("sky", sky_card), ("lightning", lightning_card))


def draw_static(c, d, log=None):
    header(c, d)
    for key, fn in CARDS:
        x, y, w, h = PL[key]
        try:
            fn(c, x, y, w, h, d)
        except Exception:   # noqa: BLE001 odd values must never take the picture down
            if log is not None:
                log.exception("weather card %s failed", key)
            c.rect(x, y, w, h, CARD, r=14, outline=CARD_EDGE)
            c.text(x + w / 2, y + h / 2, NO, 24, DIM, anchor="mm")
    quality_line(c, d)
