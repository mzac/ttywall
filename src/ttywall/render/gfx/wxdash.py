"""Style ``dashboard`` of the weather scene (#599): the cards of ``docs/design/weather-mockup.py``, drawn from the values
``weatherdata.dash_data`` made of the weather data contract. A value that is None is missing: a card that cannot show
its main value says so (``empty_card``), the others leave out the part and show ``---``."""
from __future__ import annotations

import math

from ttywall.core import wxunits as U
from ttywall.render.gfx.wxcanvas import REF_H
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as K
from ttywall.render.gfx.wxcanvas import (AMBER, BFT_COL, BFT_KMH, BFT_NAME, BG, BOLT, CARD, CARD_EDGE, COLD, CRIT, DIM, FEELS, GOOD, GRID,
                                         HOT, HUMID, LABEL, LIVE, MOON, POINTS16, PRESS, RAIN, SOFT, SUN, TRACK, TXT, WARN, C, bft, drop,
                                         icon, mix, moon, pill, pol, rain_band, temp_col, tri, uv_band, windsock)

NO = "---"


def make_data(facts, fc_facts, t, o):
    from ttywall.render.gfx.weatherdata import dash_data
    return dash_data(facts, fc_facts, t, o)


def fnum(v, d=1):
    """A number as text, ``---`` when missing; no negative zero."""
    if v is None:
        return NO
    s = f"{v:.{d}f}"
    return s[1:] if s.startswith("-") and float(s) == 0 else s


def empty_card(c, x, y, w, h, label, dot, note=None, msg="not available from this source"):
    c.card(x, y, w, h, label, mix(dot, CARD, 0.55), note=note)
    c.text(x + w / 2, y + h / 2 + 8, msg, 17 if w > 260 else 14, DIM, anchor="mm")


# ---------------------------------------------------------------- page parts
def beside_title(c, title, size, right, centre, choices):
    """The line of a weather header with a 12 h clock, which is wider: title, status words behind it, a condition
    group near ``centre``, all left of ``right`` (the clock block). ``choices``: ``(status width, group width)``, the
    fullest first. Returns the title (cut if it must be), the choice that leaves it room, and the group's left edge."""
    want = min(c.tw(title, size, True), 420)
    for i, (status, group) in enumerate(choices):
        room = right - 32 - status - (group + 24 if group else 0)
        if room >= want:
            break
    title = P.fit(c, title, size, room, True)
    end = 32 + c.tw(title, size, True) + status
    return title, i, max(end + 24, min(centre - group / 2, right - group))


def header(c, d):
    y = 66   # baseline
    place, cond, pop = d["place"], d["condition"], d["pop_fc"]
    u = d["u"].temp
    sub = [(f"{u.f(v, 0)}°", col) for v, col in ((d["hi_fc"], HOT), (d["lo_fc"], COLD)) if v is not None]
    extra = bool(sub) or pop is not None
    mx = 1010 if d.get("alert") else 960
    cx0 = None
    if d["clock"].endswith("M"):          # 12 h: fit the line left of the wider clock block
        right = c.clock_left(d["clock"], d["weekday"], d["date"], 64, 22, 24) - 24
        status = 22 + 26 + c.tw(d["live_word"].upper(), 17, True) + 0.14 * 17 * len(d["live_word"])
        status += 22 + c.tw(d["alert"], 17, True) + 32 if d.get("alert") else 0
        short = P.fit(c, cond, 34, 200) if cond else cond
        opts = [(cond, extra), (cond, False), (short, False)] if cond or d["icon"] else []
        widths = [(c.tw(s, 34) if s else 0) + 76 + (190 if e else 0) for s, e in opts]
        place, i, cx0 = beside_title(c, place, 44, right, mx, [(status, g) for g in (*widths, 0)])
        cond, extra = opts[i] if i < len(opts) else ("", False)
        icon_kind = d["icon"] if i < len(opts) else ""
    else:
        icon_kind = d["icon"]
    c.text(32, y, place, 44, TXT, bold=True)
    x = 32 + c.tw(place, 44, True) + 22
    lc = LIVE if d["live"] else K.UNKNOWN
    c.circle(x + 7, y - 16, 7, fill=lc)
    c.circle(x + 7, y - 16, 12, outline=mix(lc, BG, 0.6), width=2)
    c.caps(x + 26, y - 9, d["live_word"], 17, lc)
    x += 26 + c.tw(d["live_word"].upper(), 17, True) + 0.14 * 17 * len(d["live_word"]) + 22
    if d.get("alert"):
        pill(c, x, y - 15, d["alert"], 17, (30, 8, 8), CRIT, pad=16, h=34)
    if cond or icon_kind:
        tw = (c.tw(cond, 34) if cond else 0) + 76 + (190 if extra else 0)
        x0 = mx - tw / 2 if cx0 is None else cx0
        if icon_kind:
            icon(c, icon_kind, x0 + 30, y - 16, 64, bg=BG)
        sx = x0 + 76
        if cond:
            c.text(sx, y - 4, cond, 34, TXT)
            sx += c.tw(cond, 34) + 22
        if extra:
            for s_, col in sub:
                c.text(sx, y - 4, s_, 24, col)
                sx += c.tw(s_, 24) + (10 if col == HOT else 18)
            if pop is not None:
                drop(c, sx + 6, y - 13, 16, RAIN)
                c.text(sx + 18, y - 4, f"{pop:.0f}%", 24, SOFT)
    # clock right
    c.clock_block(d["clock"], d["weekday"], d["date"], y + 4, y - 26, y + 2, size=64, small=22, gap=24)


def temperature_card(c, x, y, w, h, d):
    t, u = d["temp"], d["u"].temp
    if t is None:
        return empty_card(c, x, y, w, h, "Outdoor temperature", (150, 170, 200), note=u.label)
    tc = temp_col(t)
    c.card(x, y, w, h, "Outdoor temperature", tc, note=u.label)
    # thermometer: fixed scale -10..40 C, 10..110 F
    tx, top, bot = x + 46, y + 74, y + 316
    scale = U.TEMP_SCALE[u.key]

    def at(s):         # a value of the scale's unit
        return bot - (min(max(s, scale.lo), scale.hi) - scale.lo) / (scale.hi - scale.lo) * (bot - top)

    def ty(v):         # a reading
        return at(u.v(v))

    c.rect(tx - 11, top - 11, 22, bot - top + 30, TRACK, r=11)
    c.circle(tx, bot + 24, 23, fill=TRACK)
    for s in U.TEMP_MARKS[u.key]:               # scale steps in the fixed temperature colours
        c.line([(tx + 17, at(s)), (tx + 23, at(s))], DIM, width=1.5, round_cap=False)
    c.rect(tx - 6, ty(t), 12, bot - ty(t) + 20, tc, r=6)
    c.circle(tx, bot + 24, 16, fill=tc)
    for v, col in ((d["hi"], HOT), (d["lo"], COLD)):
        if v is None:
            continue
        yy = ty(v)
        c.poly([(tx - 13, yy), (tx - 22, yy - 6), (tx - 22, yy + 6)], col)
    # hero
    hx = x + 104
    num = fnum(u.v(t))
    size = 150 if u.native else c.fit(num, 150, w - (hx - x) - 80)    # three digits of F must fit
    nw = c.text(hx, y + 214, num, size, TXT)
    c.text(hx + nw + 4, y + 214, "°", 110, tc)
    # feels like + trend per hour
    fl_w = c.caps(hx + 4, y + 266, "Feels like", 16)
    c.text(hx + 4 + fl_w + 14, y + 270, f"{fnum(u.v(d['feels']))}°" if d["feels"] is not None else NO, 36, FEELS)
    tr = d["temp_trend"]
    if tr is not None:
        up = tr >= 0
        tcol = HOT if up else COLD
        s_tr = f"{abs(u.diff(tr)):.1f}°/h"
        trw = c.tw(s_tr, 22)
        c.text(x + w - 26, y + 268, s_tr, 22, SOFT, anchor="rs")
        tri(c, x + w - 26 - trw - 14, y + 260, 16, up, tcol)
    # hi / lo
    for i, (lab, v, tm, col) in enumerate((("High", d["hi"], d["hi_t"], HOT), ("Low", d["lo"], d["lo_t"], COLD))):
        cx = hx + 4 + i * 186
        lw = c.caps(cx, y + 316, lab, 15, LABEL)
        if tm:
            c.text(cx + lw + 10, y + 316, tm, 16, DIM)
        if v is not None:
            tri(c, cx + 9, y + 346, 16, i == 0, col)
        c.text(cx + 26, y + 360, f"{u.f(v)}°" if v is not None else NO, 38, col if v is not None else DIM)
    # 24 h change
    ch = d["temp_24h"]
    if ch is not None:
        word = "warmer" if ch >= 0 else "colder"
        s_ch = f"{'+' if ch >= 0 else '−'}{abs(u.diff(ch)):.1f}°"
        c.text(hx + 4, y + 400, s_ch, 20, HOT if ch >= 0 else COLD)
        c.text(hx + 4 + c.tw("+0.0°" if u.native else s_ch, 20) + 10, y + 400, f"{word} than 24 h ago", 20, LABEL)


def sock_geometry(x, y):
    """Where the windsock stands in the wind card at (x, y): pole x, ground y, top y."""
    rx = x + 470
    return rx + 104, y + 214, y + 76


def wind_card(c, x, y, w, h, d):
    v, g, l, u = d["wind"], d["gust"], d["lull"], d["u"].wind
    if v is None:
        return empty_card(c, x, y, w, h, "Wind", (150, 170, 200), note=u.label)
    f = bft(v)
    col = BFT_COL[f]
    gale = g is not None and g >= 62                    # Beaufort 8: gale gusts
    c.card(x, y, w, h, "Wind", col, note=u.label, edge=mix(CRIT, CARD, 0.45) if gale else None)
    cx, cy, R = x + 240, y + 228, 184
    # --- speed ring (Beaufort colours), 300 degrees with the opening at the bottom
    ring = U.WIND_RING[u.key]
    vmax, b0, span = u.design(ring.hi), 210.0, 300.0

    def sb(kmh):
        return b0 + min(u.v(kmh), ring.hi) / ring.hi * span

    edges = [0] + BFT_KMH + [999]
    for i in range(len(edges) - 1):
        lo, hi = edges[i], min(edges[i + 1], vmax)
        if lo >= vmax:
            break
        c.arc(cx, cy, R, sb(lo) + 0.6, sb(hi) - 0.6, 12, mix(BFT_COL[i], CARD, 0.82))
    if g is not None:
        for i in range(len(edges) - 1):     # gust range (lighter), then the speed fill
            lo, hi = edges[i], min(edges[i + 1], g)
            if lo < hi:
                c.arc(cx, cy, R, sb(lo) + 0.6, sb(hi) - 0.6, 12, mix(BFT_COL[i], CARD, 0.55))
    for i in range(len(edges) - 1):
        lo, hi = edges[i], min(edges[i + 1], v)
        if lo < hi:
            c.arc(cx, cy, R, sb(lo) + 0.6, sb(hi) - 0.6, 12, BFT_COL[i])
    for kmh, tcol, wd in ((g, TXT, 4), (l, LABEL, 3)):
        if kmh is not None:
            c.line([pol(cx, cy, R - 12, sb(kmh)), pol(cx, cy, R + 12, sb(kmh))], tcol, width=wd)
    for i, s in enumerate(ring.ticks):
        px, py = pol(cx, cy, R + 24, b0 + s / ring.hi * span + (-4 if i == 0 else 4 if s == ring.hi else 0))
        c.text(px, py, f"{s:g}", 14, DIM, anchor="mm")
    if g is not None:
        gx, gy = pol(cx, cy, R + 26, sb(g))
        c.caps(gx, gy + 5, "G", 13, TXT, anchor="m", track=0)
    # --- compass face
    rim = 156
    b = d["dir"]
    c.circle(cx, cy, rim + 1, fill=mix(CARD, BG, 0.45))
    # 10-minute spread band inside the rim
    lo, hi = d["dir_min"], d["dir_max"]
    if lo is not None and hi is not None and b is not None:
        if hi < lo:
            hi += 360
        c.arc(cx, cy, rim - 9, lo, hi, 18, mix(col, CARD, 0.62))
    c.circle(cx, cy, rim, outline=(58, 67, 86), width=2)
    for bb in range(0, 360, 10):
        major = bb % 90 == 0
        inter = bb % 45 == 0
        ln = 16 if major else 11 if inter else 6
        c.line([pol(cx, cy, rim, bb), pol(cx, cy, rim - ln, bb)], SOFT if major else (92, 102, 122) if inter else (60, 69, 88),
               width=2.5 if inter else 1.5, round_cap=False)
    for i, lab in enumerate(("N", "NE", "E", "SE", "S", "SW", "W", "NW")):
        bb = i * 45
        if b is not None and abs((bb - b + 180) % 360 - 180) < 14:
            continue   # the arrow sits there
        px, py = pol(cx, cy, rim - 36, bb)
        if i % 2 == 0:
            c.text(px, py, lab, 26, TXT if lab == "N" else SOFT, anchor="mm", bold=True)
    if b is not None:
        # arrowhead on the rim at the FROM bearing, pointing inward
        tip = pol(cx, cy, rim - 40, b)
        bl = pol(cx, cy, rim + 14, b - 9)
        br = pol(cx, cy, rim + 14, b + 9)
        notch = pol(cx, cy, rim + 2, b)
        c.poly([tip, bl, notch, br], col, outline=mix(col, (0, 0, 0), 0.35), width=1.5)
        pt = POINTS16[round(b / 22.5) % 16]
        c.text(cx, cy - 62, f"{pt}  {round(b) % 360:03d}°", 24, col, anchor="ms", bold=True)
    big = u.f(v)        # "14.4" m/s is wider than three digits of km/h: it must stay between the compass letters
    c.text(cx, cy + 40, big, 124 if u.native else c.fit(big, 124, 200), TXT, anchor="ms")
    c.text(cx, cy + 72, u.label, 20, LABEL, anchor="ms")
    # --- right column: (windsock: drawn by the scene), Beaufort, stats
    rx = x + 470
    by = y + 278
    c.circle(rx + 22, by, 20, fill=col)
    c.text(rx + 22, by + 1, str(f), 24, (16, 20, 28), anchor="mm", bold=True)
    c.text(rx + 54, by + 11, BFT_NAME[f], 30, TXT)
    tail = "" if g is None else f"  ·  {'gusty' if g - v >= 18 else 'steady'}"
    c.caps(rx + 56, by + 38, f"Beaufort {f}{tail}", 14, LABEL)
    sy = y + 352
    cols = [("Gust", g, True), ("Lull", l, False)]
    if d["avg"] is not None:
        cols.append((d["avg_label"], d["avg"], False))
    for i, (lab, val, first) in enumerate(cols):
        sx = rx + i * 106
        c.caps(sx, sy, lab, 15)
        if val is None:
            c.value(sx, sy + 44, NO, None, 40, fill=DIM)
        else:
            c.value(sx, sy + 44, u.f(val), None, 40, fill=BFT_COL[bft(val)] if first else SOFT)


def pressure_card(c, x, y, w, h, d):
    p, p3, u = d["press"], d["press_3h"], d["u"].press
    if p is None:
        return empty_card(c, x, y, w, h, "Barometer", PRESS, note=u.label)
    dp = None if p3 is None else p - p3
    trend_col = SOFT if dp is None else GOOD if dp > 0.1 else CRIT if dp < -3.5 else WARN if dp < -0.1 else SOFT
    c.card(x, y, w, h, "Barometer", PRESS, note=u.label)
    cx, cy, R = x + w / 2, y + 222, 142
    scale = U.PRESS_SCALE[u.key]
    b0, span = 225.0, 270.0

    def at(s):         # a value of the scale's unit
        return b0 + (min(max(s, scale.lo), scale.hi) - scale.lo) / (scale.hi - scale.lo) * span

    def pb(v):         # a reading
        return at(u.v(v))

    c.arc(cx, cy, R, at(scale.lo), at(scale.hi), 14, TRACK, caps=True)
    # zone words along the outside, dim
    for v, word in ((962, "Stormy"), (985, "Rain"), (1005, "Change"), (1025, "Fair"), (1044, "Dry")):
        px, py = pol(cx, cy, R + 32, pb(v))
        c.caps(px, py + 5, word, 12, DIM, anchor="m", track=0.1, bold=False)
    for s in scale.ticks:
        c.line([pol(cx, cy, R - 12, at(s)), pol(cx, cy, R - (20 if s in U.PRESS_MAJOR[u.key] else 16), at(s))],
               (78, 88, 108), width=1.5, round_cap=False)
    if p3 is not None:   # change over 3 h: the arc between the ghost hand and now
        a, b = sorted((pb(p3), pb(p)))
        c.arc(cx, cy, R, a, b, 14, trend_col, caps=True)
        gb = pb(p3)
        c.poly([pol(cx, cy, R - 12, gb), pol(cx, cy, R - 30, gb - 4.5), pol(cx, cy, R - 30, gb + 4.5)],
               mix(CARD, LABEL, 0.25), outline=LABEL, width=1.5)
    nb = pb(p)
    c.poly([pol(cx, cy, R - 4, nb), pol(cx, cy, R + 24, nb - 6), pol(cx, cy, R + 24, nb + 6)], TXT)
    for s in (scale.lo, scale.hi):
        px, py = pol(cx, cy, R, at(s))
        c.text(px, py + 30, f"{s:g}", 14, DIM, anchor="ms")
    c.text(cx, cy + 14, u.f(p), 66, TXT, anchor="ms")
    c.text(cx, cy + 44, u.label, 18, LABEL, anchor="ms")
    if dp is not None:
        # trend word in shipping-forecast terms
        ad = abs(dp)
        word = ("Steady" if ad < 0.1 else ("Rising" if dp > 0 else "Falling") + (
            " slowly" if ad <= 1.5 else "" if ad <= 3.5 else " quickly" if ad <= 6 else " very rapidly"))
        tw = c.tw(word, 21, True)
        if ad >= 0.1:
            tri(c, cx - tw / 2 - 2, cy + 83, 14, dp > 0, trend_col)
        c.text(cx + 10, cy + 90, word, 21, trend_col, anchor="ms", bold=True)
        c.text(cx, cy + 118, f"{'+' if dp >= 0 else '−'}{u.diff(ad):.{u.digits}f} {u.label} in 3 h", 18, LABEL, anchor="ms")
    if d["outlook"]:
        c.caps(x + 26, y + h - 28, "Outlook", 15, LABEL)
        c.text(x + 26 + c.tw("OUTLOOK", 15, True) + 34, y + h - 26, d["outlook"], 24, TXT)


def humidity_card(c, x, y, w, h, d):
    rh, dew = d["rh"], d["dew"]
    if rh is None:
        return empty_card(c, x, y, w, h, "Humidity", HUMID, note="%")
    word = wcol = None
    if dew is not None:
        word, wcol = (("Dry", WARN) if dew < 5 else ("Comfortable", GOOD) if dew < 16 else ("Humid", WARN) if dew < 20
                      else ("Oppressive", CRIT))
    if rh >= 90:
        word = "Damp"
        wcol = COLD
    c.card(x, y, w, h, "Humidity", HUMID, note="%")
    c.value(x + 26, y + 150, f"{rh:.0f}", "%", 100, fill=TXT, usize=36, ufill=HUMID)
    # 0..100 bar with comfort band 30..60
    bx, bw, by = x + 26, w - 52, y + 178
    rhc = min(max(rh, 0.0), 100.0)
    c.rect(bx, by, bw, 10, TRACK, r=5)
    c.rect(bx + bw * 0.3, by, bw * 0.3, 10, mix(GOOD, CARD, 0.55), r=0)
    c.rect(bx, by, max(10, bw * rhc / 100), 10, HUMID, r=5)
    mxp = bx + bw * rhc / 100
    c.circle(mxp, by + 5, 9, fill=TXT)
    c.text(bx, by + 30, "0", 13, DIM, anchor="ls")
    c.text(bx + bw * 0.45, by + 30, "comfort", 13, mix(GOOD, LABEL, 0.4), anchor="ms")
    c.text(bx + bw, by + 30, "100", 13, DIM, anchor="rs")
    c.caps(x + 26, y + 238, "Dew point", 15)
    c.text(x + 26, y + 274, f"{d['u'].temp.f(dew)}°" if dew is not None else NO, 36, temp_col(dew) if dew is not None else DIM)
    if word:
        pill(c, x + w - 24, y + 262, word, 18, (14, 18, 26), wcol, anchor="r", pad=12, h=32)


def rain_card(c, x, y, w, h, d):
    today, rate, u = d["rain_today"], d["rain_rate"], d["u"].rain
    if today is None:
        return empty_card(c, x, y, w, h, "Rainfall", RAIN, note=u.label)
    heavy = rate is not None and rate > 7.6
    bcol = rain_band(rate)[2] if rate is not None else DIM
    c.card(x, y, w, h, "Rainfall", RAIN, note=u.label, edge=mix(bcol, CARD, 0.5) if heavy else None)
    # gauge tube
    tx, ttop, tbot, tw = x + 28, y + 62, y + 226, 50
    steps = U.RAIN_STEPS[u.key]
    full = next((s for s in steps if u.v(today) <= s), steps[-1])
    c.rect(tx, ttop, tw, tbot - ttop, mix(CARD, BG, 0.5), r=10, outline=(70, 80, 100), width=2)
    fill_h = (tbot - ttop - 6) * min(u.v(today), full) / full
    if fill_h > 0.5:
        c.rect(tx + 4, tbot - 3 - fill_h, tw - 8, fill_h, RAIN, r=6)
        c.rect(tx + 4, tbot - 3 - fill_h, tw - 8, min(4, fill_h), mix(RAIN, (255, 255, 255), 0.35), r=2)
    for i in range(1, 5):
        yy = tbot - 3 - (tbot - ttop - 6) * i / 5
        c.line([(tx + tw - 12, yy), (tx + tw - 3, yy)], (90, 100, 122), width=1.5, round_cap=False)
    c.text(tx + tw + 6, ttop + 12, f"{full}", 13, DIM)
    if rate is not None and rate > 0:   # falling drops while it rains (one still frame)
        n = 3 if rate < 2.6 else 6 if rate < 7.7 else 10
        for i in range(n):
            ddx = tx + 8 + (i * 37) % (tw - 14)
            ddy = ttop - 4 + (i * 53) % max(1, (tbot - ttop - fill_h - 26))
            c.line([(ddx + 3, ddy), (ddx, ddy + 12)], mix(RAIN, (255, 255, 255), 0.4), width=2)
    # numbers
    nx = x + 108
    c.value(nx, y + 128, fnum(u.v(today), u.digits), f"{u.label} today", 76, usize=22)
    c.caps(nx, y + 170, "Rate", 15)
    if rate is not None:
        rw = c.value(nx + 62, y + 176, u.f(rate), f"{u.label}/h", 36, usize=18)
        pill(c, nx + 62 + rw + 14, y + 164, rain_band(rate)[1], 16, (14, 18, 26), bcol, pad=11, h=28)
    else:
        c.value(nx + 62, y + 176, NO, f"{u.label}/h", 36, fill=DIM, usize=18)
    for i, (lab, val) in enumerate((("Yesterday", d["rain_yday"]), ("Month", d["rain_month"]), ("Year", d["rain_year"]))):
        sx = nx + (0, 138, 250)[i]
        c.caps(sx, y + 208, lab, 14)
        shown = u.v(val)
        c.text(sx, y + 244, NO if shown is None else f"{shown:.{u.digits}f}" if shown < 100 else f"{shown:.0f}", 32, SOFT if val is not None else DIM)
    # hourly bars
    vals = [v for v in (d["rain_hourly"] or []) if v is not None]
    if vals:
        bx, bw, base, bh = x + 28, w - 56, y + h - 18, 22
        mx_ = max(max(vals), 1.0)
        step = bw / len(vals)
        for i, v in enumerate(vals):
            hh = max(2, bh * v / mx_) if v > 0 else 2
            col = rain_band(v)[2] if v > 0 else TRACK
            c.rect(bx + i * step + 1.5, base - hh, max(1, step - 3), hh, col, r=1.5)


def uv_card(c, x, y, w, h, d):
    u = d["uv"]
    if u is None:
        return empty_card(c, x, y, w, h, "UV index", (150, 170, 200))
    u = max(0.0, u)
    col, word = uv_band(u)
    c.card(x, y, w, h, "UV index", col)
    c.text(x + 26, y + 160, f"{u:.0f}", 112, col)
    nw = c.tw(f"{u:.0f}", 112)
    pill(c, x + 26 + nw + 18, y + 104, word.upper(), 18, (14, 18, 26), col, pad=13, h=34)
    if d["uv_peak"]:
        c.text(x + 26 + nw + 20, y + 152, f"peak {d['uv_peak']}", 18, LABEL)
    # 12 segments 0..11+ in WHO colours
    sx, sw, sy = x + 26, w - 52, y + 186
    seg = sw / 12
    for i in range(12):
        sc = uv_band(i)[0]
        on = i <= u
        c.rect(sx + i * seg + 1.5, sy, seg - 3, 14 if on else 10, sc if on else mix(sc, CARD, 0.78), r=3)
    c.poly([(sx + (min(u, 11) + 0.5) * seg, sy + 18), (sx + (min(u, 11) + 0.5) * seg - 7, sy + 28),
            (sx + (min(u, 11) + 0.5) * seg + 7, sy + 28)], TXT)
    c.caps(x + 26, y + 250, "Solar", 15)
    sol = d["solar"]
    if sol is None:
        c.value(x + 26, y + 280, NO, "W/m²", 34, fill=DIM, usize=17, gap=6)
        return
    c.value(x + 26, y + 280, f"{sol:.0f}", "W/m²", 34, fill=SUN, usize=17, gap=6)
    # share of clear-sky maximum
    frac = min(1.0, max(0.0, sol / 1000))
    c.rect(x + w - 92, y + 266, 66, 8, TRACK, r=4)
    if frac > 0:
        c.rect(x + w - 92, y + 266, max(8, 66 * frac), 8, SUN, r=4)
    c.text(x + w - 26, y + 254, f"{frac * 100:.0f}% clear-sky", 12, DIM, anchor="rs")


def sun_countdown(rise: float, sset: float, now: float) -> tuple[int, str] | None:
    """(minutes, words) of the sun card's last line: to sunrise before it, the daylight left until sunset, then nothing.
    All in minutes after local midnight."""
    if now < rise:
        return max(1, int(rise - now)), "to sunrise"
    left = int(sset - now)
    return (left, "of daylight left") if left > 0 else None


def sun_moon_card(c, x, y, w, h, d):
    c.card(x, y, w, h, "Sun & moon", SUN)
    mx, my, mr = x + w - 72, y + 118, 38
    if d["sunrise"] is None:
        # no place given: the moon alone (it needs only the date), and the way to get the sun
        mx = x + w / 2
        moon(c, mx, y + 120, 44, d["moon_lit"], d["moon_waxing"])
        c.text(mx, y + 120 + 44 + 40, f"{d['moon_lit'] * 100:.0f}%", 28, MOON, anchor="ms")
        c.text(mx, y + 120 + 44 + 64, d["moon_name"], 15, LABEL, anchor="ms")
        c.text(x + w / 2, y + h - 22, "sun: set latitude and longitude", 12, DIM, anchor="ms")
        return
    # daylight arc
    rise, sset, now = d["sunrise"], d["sunset"], d["now_min"]
    ax, ay, rx_, ry_ = x + 26 + 104, y + 182, 102, 100
    c.line([(x + 18, ay), (ax + rx_ + 12, ay)], (58, 67, 86), width=2)
    frac = (now - rise) / (sset - rise) if sset > rise else -1
    pts = []
    for i in range(0, 101):
        t = i / 100
        a = math.pi * (1 - t)
        pts.append((ax + rx_ * math.cos(a), ay - ry_ * math.sin(a)))
    for i in range(0, 100, 3):      # dashed path for the whole day
        c.line(pts[i:i + 2], (70, 78, 98), width=2)
    if 0 <= frac <= 1:
        k = round(frac * 100)
        c.line(pts[:k + 1], SUN, width=3)
        sxp, syp = pts[k]
        c.circle(sxp, syp, 22, fill=mix(SUN, CARD, 0.82))
        c.circle(sxp, syp, 15, fill=mix(SUN, CARD, 0.6))
        c.circle(sxp, syp, 10, fill=SUN)
    c.text(x + 26, ay + 30, _hm(rise), 22, SOFT)
    c.text(ax + rx_, ay + 30, _hm(sset), 22, SOFT, anchor="rs")
    c.caps(x + 26, ay + 52, "rise", 12, DIM)
    c.caps(ax + rx_, ay + 52, "set", 12, DIM, anchor="r")
    count = sun_countdown(rise, sset, now)
    if count:
        left, words = count
        c.value(x + 26, y + h - 22, f"{left // 60} h {left % 60:02d} min", words, 28, fill=SUN if now >= rise else SOFT,
                usize=16, gap=10)
    moon(c, mx, my, mr, d["moon_lit"], d["moon_waxing"])
    c.text(mx, my + mr + 38, f"{d['moon_lit'] * 100:.0f}%", 26, MOON, anchor="ms")
    c.text(mx, my + mr + 60, d["moon_name"], 14, LABEL, anchor="ms")


def _hm(m):
    m = int(m) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def lightning_card(c, x, y, w, h, d):
    n = d["strikes"]                    # strikes in the last hour (or 3 h); None = the source has no lightning sensor
    if n is None:
        return empty_card(c, x, y, w, h, "Lightning", DIM, note="3 h")
    near, u = d["last_km"], d["u"].dist
    ago = d["last_ago_min"]
    lcol = DIM if not n else SOFT if near is None else CRIT if near < 10 else WARN if near < 20 else BOLT
    recent = n and near is not None and ago is not None and ago <= 5 and near < 10
    c.card(x, y, w, h, "Lightning", BOLT if n else DIM, note=d["strike_window"],
           edge=mix(CRIT, CARD, 0.45) if recent else None)
    # quarter rings: radius = distance, angle = age (now at the right, 3 h ago at the top)
    ox, oy = x + 30, y + h - 32
    rings, rmax = U.DIST_RINGS[u.key], 190.0
    kmax = u.design(rings[-1])                  # the outer ring: 40 km or 25 mi; the colour zones stay at 10 and 20 km
    bands = ((10, mix(CRIT, CARD, 0.84)), (20, mix(WARN, CARD, 0.88)), (kmax, mix(CARD, BG, 0.4)))
    for km, bc in reversed(bands):
        r = km / kmax * rmax
        c.pieslice(ox, oy, r, 270, 360, bc)
    for s in rings:
        r = s / rings[-1] * rmax
        c.arc(ox, oy, r, 0, 90, 1.5, (62, 72, 92))
        c.text(ox + r, oy + 18, f"{s}" + (f" {u.label}" if s == rings[-1] else ""), 13, DIM, anchor="ms")
    c.text(ox + 4, oy - rmax - 8, f"{d['strike_window'].replace(' ', ' ')} ago", 12, DIM, anchor="ls")
    c.circle(ox, oy, 6, fill=TXT)
    if n and near is not None and ago is not None:    # the last strike (the contract has no list of strikes)
        a = math.radians(90 * min(ago, 180) / 180)
        r = min(near, kmax) / kmax * rmax
        px, py = ox + r * math.cos(a), oy - r * math.sin(a)
        c.circle(px, py, 6, fill=BOLT)
        c.circle(px, py, 12, outline=TXT, width=2)
    # stats
    sx = x + w - 26
    c.text(sx, y + 120, str(int(n)), 72, lcol if n else SOFT, anchor="rs")
    c.caps(sx, y + 144, "strikes", 14, LABEL, anchor="r")
    if near is not None:
        c.caps(sx, y + 180, "Last", 14, LABEL, anchor="r")
        c.value(sx, y + 216, u.f(near), u.label, 34, fill=lcol if n else SOFT, anchor="r", usize=16)
        if d["last_ago_s"]:
            c.text(sx, y + 240, d["last_ago_s"], 16, LABEL, anchor="rs")


def forecast_card(c, x, y, w, h, d):
    cols = d["fc"]
    if not cols:
        return empty_card(c, x, y, w, h, "Next 5 days", (150, 170, 200), note=d["fc_note"],
                          msg="no forecast: set the forecast source")
    c.card(x, y, w, h, f"Next {len(cols)} days" if len(cols) != 1 else "Next day", (150, 170, 200), note=d["fc_note"])
    cw = (w - 40) / max(5, len(cols))
    for i, (day, kind, hi, lo, pp) in enumerate(cols):
        cx0 = x + 20 + i * cw
        if i:
            c.line([(cx0, y + 64), (cx0, y + h - 20)], GRID, width=1, round_cap=False)
        c.caps(cx0 + 18, y + 80, day, 16, SOFT)
        if pp is not None:
            pc = RAIN if pp >= 40 else mix(RAIN, LABEL, 0.55)
            pw_ = c.tw(f"{pp:.0f}%", 16)
            c.text(cx0 + cw - 16, y + 80, f"{pp:.0f}%", 16, pc, anchor="rs")
            drop(c, cx0 + cw - 16 - pw_ - 9, y + 74, 13, pc)
        if kind:
            icon(c, kind, cx0 + 50, y + 128, 66)
        tx = cx0 + 98
        if hi is not None:
            s_hi, ut = f"{d['u'].temp.f(hi, 0)}°", d["u"].temp      # "104°" must stay left of the next day
            c.text(tx, y + 128, s_hi, 34 if ut.native else c.fit(s_hi, 34, cw - 98 - 6), temp_col(hi))
        if lo is not None:
            c.text(tx, y + 158, f"{d['u'].temp.f(lo, 0)}°", 24, mix(temp_col(lo), LABEL, 0.45))


def _axis(c, x0, pw, bot, hours):
    c.line([(x0, bot), (x0 + pw, bot)], (52, 60, 78), width=1.5, round_cap=False)
    for i, lab in enumerate((f"−{hours:g} h", f"−{hours / 2:g} h", "now")):
        c.text(x0 + pw * i / 2, bot + 18, lab, 12, DIM, anchor=("ls", "ms", "rs")[i])


def history_card(c, x, y, w, h, d):
    tv, pv, mv, gv = d["hist_temp"], d["hist_press"], d["hist_wind"], d["hist_gust"]
    hours = d["hist_hours"]
    ut, up_, uw = d["u"].temp, d["u"].press, d["u"].wind
    title = f"Last {hours:g} hours" + (" (all kept)" if d["span_short"] else "")
    if not any((tv, pv, mv)):
        return empty_card(c, x, y, w, h, title, (150, 170, 200),
                          msg="no history from this source")
    c.card(x, y, w, h, title, (150, 170, 200))
    pw = (w - 52 - 2 * 36) / 3
    px0 = [x + 26 + i * (pw + 36) for i in range(3)]
    top, bot = y + 86, y + h - 34
    # temperature
    x0 = px0[0]
    c.caps(x0, y + 70, "Temperature", 14, LABEL)
    if tv:
        lo_i, hi_i = tv.index(min(tv)), tv.index(max(tv))
        vmin, vmax = min(tv) - 2, max(tv) + 2

        def ty(v):
            return bot - (v - vmin) / (vmax - vmin) * (bot - top)

        n = len(tv)
        xs = [x0 + pw * i / (n - 1) for i in range(n)]
        for i in range(n - 1):
            c.line([(xs[i], ty(tv[i])), (xs[i + 1], ty(tv[i + 1]))], temp_col((tv[i] + tv[i + 1]) / 2), width=3)
        for idx, col, up in ((hi_i, HOT, True), (lo_i, COLD, False)):
            c.circle(xs[idx], ty(tv[idx]), 5, fill=col)
            lx = min(max(xs[idx], x0 + 18), x0 + pw - 30)
            c.text(lx, ty(tv[idx]) + (-12 if up else 24), f"{ut.f(tv[idx])}°", 15, col, anchor="ms")
        _axis(c, x0, pw, bot, hours)
    else:
        c.text(x0 + pw / 2, (top + bot) / 2, NO, 17, DIM, anchor="mm")
    # pressure
    x0 = px0[1]
    c.caps(x0, y + 70, "Pressure", 14, LABEL)
    if pv:
        dig = 2 if up_.key == "inhg" else 0
        c.text(x0 + pw, y + 70, f"{up_.f(pv[0], dig)} → {up_.f(pv[-1], dig)}", 14, PRESS, anchor="rs")
        pmin, pmax = min(pv) - 1.5, max(pv) + 1.5
        xs = [x0 + pw * i / (len(pv) - 1) for i in range(len(pv))]
        pts = [(xs[i], bot - (v - pmin) / (pmax - pmin) * (bot - top)) for i, v in enumerate(pv)]
        c.poly(pts + [(xs[-1], bot), (xs[0], bot)], mix(PRESS, CARD, 0.85))
        c.line(pts, PRESS, width=3)
        c.circle(*pts[-1], 5, fill=TXT)
        _axis(c, x0, pw, bot, hours)
    else:
        c.text(x0 + pw / 2, (top + bot) / 2, NO, 17, DIM, anchor="mm")
    # wind: bars (gusts when the source has them, else the mean) + mean line
    x0 = px0[2]
    c.caps(x0, y + 70, "Wind & gusts" if gv else "Wind", 14, LABEL)
    bars = gv or mv
    if bars:
        c.text(x0 + pw, y + 70, f"max {uw.f(max(bars))} {uw.label}", 14, BFT_COL[bft(max(bars))], anchor="rs")
        gmax = max(max(bars) * 1.1, 30)
        step = pw / len(bars)
        for i, v in enumerate(bars):
            hh = (bot - top) * v / gmax
            c.rect(x0 + i * step + 1.5, bot - hh, max(1, step - 3), hh, mix(BFT_COL[bft(v)], CARD, 0.25), r=1.5)
        if gv and mv:
            m2 = mv[-len(gv):] if len(mv) >= len(gv) else mv
            st2 = pw / len(m2)
            c.line([(x0 + (i + 0.5) * st2, bot - (bot - top) * v / gmax) for i, v in enumerate(m2)], TXT, width=2)
        _axis(c, x0, pw, bot, hours)
    else:
        c.text(x0 + pw / 2, (top + bot) / 2, NO, 17, DIM, anchor="mm")


# ---------------------------------------------------------------- page
def layout():
    """Rectangles of the cards in the reference frame."""
    m, g = 32, 24
    ya, ha = 112, 428
    r = {"temp": (m, ya, 500, ha), "wind": (m + 500 + g, ya, 820, ha),
         "press": (m + 500 + g + 820 + g, ya, 1856 - 500 - 820 - 2 * g, ha)}
    yb, hb = ya + ha + g, 292
    widths = [300, 470, 280, 380]
    widths.append(1856 - sum(widths) - 4 * g)
    xx = m
    for name, wd in zip(("humid", "rain", "uv", "sun", "lightning"), widths):
        r[name] = (xx, yb, wd, hb)
        xx += wd + g
    yc = yb + hb + g
    hc = REF_H - 20 - yc
    r["forecast"] = (m, yc, 860, hc)
    r["history"] = (m + 860 + g, yc, 1856 - 860 - g, hc)
    return r


CARDS = (("temp", temperature_card, "Outdoor temperature"), ("wind", wind_card, "Wind"), ("press", pressure_card, "Barometer"),
         ("humid", humidity_card, "Humidity"), ("rain", rain_card, "Rainfall"), ("uv", uv_card, "UV index"),
         ("sun", sun_moon_card, "Sun & moon"), ("lightning", lightning_card, "Lightning"),
         ("forecast", forecast_card, "Next 5 days"), ("history", history_card, "Last hours"))


def sock_spec(d):
    """The windsock of the wind card: (pole x, ground y, top y) in the frame, or None without a wind speed."""
    if d["wind"] is None:
        return None
    x, y, _, _ = layout()["wind"]
    return sock_geometry(x, y)


def draw_static(c, d, log=None):
    """Header and all cards (without the windsock)."""
    header(c, d)
    for key, fn, label in CARDS:
        x, y, w, h = layout()[key]
        try:
            fn(c, x, y, w, h, d)
        except Exception:   # noqa: BLE001 odd values must never take the picture down: the card says ---
            if log is not None:
                log.exception("weather card %s failed", key)
            c.rect(x, y, w, h, CARD, r=18, outline=CARD_EDGE)
            c.text(x + w / 2, y + h / 2, NO, 28, DIM, anchor="mm")
