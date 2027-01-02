"""Weather pictures, set 2 (#565): wind rose, wind direction trace, lightning distance rings, sun arc with the moon and
the forecast strip. Same conventions as ``wx.py`` (``Art`` in reference units, flat fills, structure colours from the
display's ``Pal``, fixed scales) and the same look as the full-screen scene: the icons, the moon and the rain drop are
the scene's own (``wxcanvas``: drawn through the duck-typed ``Art``), the Beaufort and temperature colours are the
ones of ``wx.py``. Pure functions of their arguments; no I/O. ``d`` holds what the widget read (None = no value)."""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from PIL import Image

from ttywall.render.gfx import wxcanvas as SC
from ttywall.render.gfx.wx import BFT_COL, Art, Pal, mix, num_text, pol, temp_colour

RGB = tuple[int, int, int]
BOLT = SC.BOLT
BAND_FORCE = (2, 4, 6, 8)      # the Beaufort colour of the four speed bands of the rose (0-2, 3-4, 5-6, 7 and more)
BAND_NAMES = ("Bft 0-2", "Bft 3-4", "Bft 5-6", "Bft 7+")
RAIN_COL = SC.RAIN


def band_colours() -> list[RGB]:
    return [BFT_COL[i] for i in BAND_FORCE]


def bft_of(speed: float | None, edges: Sequence[float]) -> int:
    """Beaufort force of ``speed`` given the upper edges of the forces 0..11 in the speed's own unit."""
    if speed is None or not edges:
        return 0
    return sum(1 for e in edges if speed >= e)


def _wedge(a: Art, cx: float, cy: float, r0: float, r1: float, b0: float, b1: float, fill: RGB) -> None:
    n = max(2, int(abs(b1 - b0) / 3) + 2)
    pts = [pol(cx, cy, r1, b0 + (b1 - b0) * i / n) for i in range(n + 1)]
    pts += [pol(cx, cy, r0, b1 - (b1 - b0) * i / n) for i in range(n + 1)]
    a.poly(pts, fill)


def _nice_share(v: float) -> float:
    for s in (0.05, 0.1, 0.2, 0.25, 0.4, 0.5, 0.75, 1.0):
        if v <= s:
            return s
    return 1.0


# ---- wind rose ---------------------------------------------------------------------------------------------------


def wind_rose(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Petals (8 or 16) at the directions the wind came from, as long as their share of the samples, stacked by speed
    band in the Beaufort colours; the dominant direction in the middle, an arrow on the rim at the wind now.
    ``d``: ``petals`` (a tuple of four counts per petal), ``n`` (samples), ``dir`` (now, or None), ``banded`` (False:
    one colour, the source has no speed bands), ``window`` (text), ``dom`` (name of the dominant direction), ``share``."""
    a = Art(w, h, pal.bg, (600, 600))
    cx = cy = 300.0
    R, r_in = 214.0, 40.0
    petals = d.get("petals") or ()
    m = len(petals)
    n = d.get("n") or 0
    cols = band_colours() if d.get("banded") else [BFT_COL[3]] * 4
    totals = [sum(p) for p in petals]
    top = _nice_share(max(totals) / n) if totals and n else 0.25
    for i in range(1, 5):                                           # share rings
        r = r_in + (R - r_in) * i / 4
        a.circle(cx, cy, r, outline=pal.track, width=2)
        a.text(cx + 4, cy - r + 17, f"{top * i / 4 * 100:g}%", 20, pal.dim)
    spokes = 8 if m == 8 else 16
    for j in range(spokes):
        b = j * 360.0 / spokes
        a.line([pol(cx, cy, r_in, b), pol(cx, cy, R, b)], pal.track, 1.5, cap=False)
    if m and n:
        step = 360.0 / m
        for i, bands in enumerate(petals):
            r0, c = r_in, 0
            for j, cnt in enumerate(bands):
                if not cnt:
                    continue
                c += cnt
                r1 = r_in + (R - r_in) * min(1.0, c / n / top)
                _wedge(a, cx, cy, r0, r1, i * step - step * 0.38, i * step + step * 0.38, cols[j])
                r0 = r1
    a.circle(cx, cy, r_in - 2, fill=pal.face, outline=pal.dim, width=2)
    bearing = d.get("dir")
    for lab, b in (("N", 0), ("E", 90), ("S", 180), ("W", 270)):
        if bearing is not None and abs((b - bearing + 180) % 360 - 180) < 14:
            continue
        x, y = pol(cx, cy, R + 38, b)
        a.text(x, y, lab, 42, pal.fg if lab == "N" else pal.label, "mm", True)
    if bearing is not None:
        a.poly([pol(cx, cy, R - 14, bearing), pol(cx, cy, R + 44, bearing - 7), pol(cx, cy, R + 44, bearing + 7)],
               pal.fg, outline=pal.bg, width=2)
    dom = d.get("dom")
    if dom:
        a.text(cx, cy + 2, dom, a.fit(dom, 30, 56), pal.fg, "mm", True)
    else:
        a.text(cx, cy + 2, "---", 26, pal.dim, "mm")
    if d.get("window"):
        a.text(cx, 594, str(d["window"]), 24, pal.label, "ms")
    return a.done()


# ---- wind trace --------------------------------------------------------------------------------------------------


def wind_trace(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Direction dots over time (north at both ends of the axis, so a swing through north does not jump) in the
    Beaufort colour of the speed, with the speed under it. ``d``: ``dirs`` (list of degrees or None, oldest first),
    ``speeds`` (list, ends now, may be shorter), ``unit``, ``bft_edges``, ``hours`` (window or None)."""
    a = Art(w, h, pal.bg, (800, 420))
    x0, x1 = 84.0, 790.0
    y0, y1 = 24.0, 244.0
    s0, s1 = 296.0, 372.0
    dirs = list(d.get("dirs") or ())
    speeds = list(d.get("speeds") or ())
    edges = d.get("bft_edges") or ()
    n = len(dirs)
    for deg, lab in ((0, "N"), (90, "E"), (180, "S"), (270, "W"), (360, "N")):
        y = y0 + (y1 - y0) * deg / 360
        a.line([(x0, y), (x1, y)], pal.track, 1.5, cap=False)
        a.text(x0 - 16, y + 9, lab, 28, pal.label, "rs", True)
    a.rect(x0, y0, x1 - x0, y1 - y0, None, outline=pal.dim, width=2)
    off = n - len(speeds)

    def px(i: int) -> float:
        return x0 + 12 + (x1 - x0 - 24) * (i / max(1, n - 1))

    def py(deg: float) -> float:
        return y0 + (y1 - y0) * deg / 360

    def colour(i: int) -> RGB:
        k = i - off
        return BFT_COL[bft_of(speeds[k], edges)] if 0 <= k < len(speeds) and speeds[k] is not None else pal.dim

    prev: tuple[float, float] | None = None
    for i, deg in enumerate(dirs):
        if deg is None:
            prev = None
            continue
        p = (px(i), py(deg % 360))
        if prev is not None and abs(deg - dirs[i - 1]) < 180:
            a.line([prev, p], mix(colour(i), pal.bg, 0.55), 3, cap=False)
        prev = p
    r = max(3.0, min(8.0, (x1 - x0) / max(1, n) * 0.5))
    for i, deg in enumerate(dirs):
        if deg is not None:
            a.circle(px(i), py(deg % 360), r, fill=colour(i))
    if not any(v is not None for v in dirs):
        a.text((x0 + x1) / 2, (y0 + y1) / 2 + 12, "no direction history", 32, pal.dim, "ms")
    # the speed under it
    a.line([(x0, s1), (x1, s1)], pal.dim, 2, cap=False)
    vals = [v for v in speeds if v is not None]
    if vals:
        top = max(vals)
        top = max(top, 1e-9)
        a.text(x0 - 16, s0 + 22, num_text(top, 0 if top >= 10 else 1), 24, pal.label, "rs")
        a.text(x0 - 16, s1, "0", 24, pal.label, "rs")
        m = len(speeds)
        for k, v in enumerate(speeds):
            if v is None:
                continue
            i = k + off
            bw = max(1.5, (x1 - x0 - 24) / max(1, n) * 0.8)
            hh = max(2.0, (s1 - s0) * v / top)
            a.rect(px(i) - bw / 2, s1 - hh, bw, hh, mix(colour(i), pal.bg, 0.25))
        if m:
            a.text(x1, s0 - 6, str(d.get("unit") or ""), 24, pal.label, "rs")
    hrs = d.get("hours")
    if hrs:
        a.text(x0, 410, f"-{hrs:g} h", 24, pal.label, "ls")
    a.text(x1, 410, "now", 24, pal.label, "rs")
    return a.done()


# ---- lightning rings ---------------------------------------------------------------------------------------------


def lightning(w: int, h: int, d: Mapping[str, Any], pal: Pal, pulse: int | None = None) -> Image.Image:
    """Distance rings around the station. A ring zone is shaded by the strikes that fell in it (no bearing is known, so
    nothing is placed on a side); the zone of the newest strike is outlined, in a colour that follows its distance.
    ``d``: ``n`` (strikes in the last hour), ``n3``, ``edges`` (ring distances in ``unit``), ``bands`` (counts, one more
    than the edges, or None), ``last`` (distance), ``ago`` (minutes), ``unit``, ``sev`` (0 quiet, 1 far, 2 near, 3 close),
    ``zone`` (index of the newest strike's zone or None). ``pulse``: None, or 0/1 the frame of the pulse of a strike
    that just fell (the outline of its zone is drawn wide and bright on frame 1, and a bolt shows by the number)."""
    a = Art(w, h, pal.bg, (600, 640))
    cx, cy, R = 300.0, 262.0, 244.0
    edges = list(d.get("edges") or ())
    k = len(edges) + 1
    bands = d.get("bands")
    peak = max(bands) if bands else 0
    sev = int(d.get("sev") or 0)
    scol = (pal.dim, BOLT, (255, 176, 60), (255, 84, 72))[sev]
    inner = 26.0
    ring_r = [inner + (R - inner) * (i + 1) / k for i in range(k)]
    for i in reversed(range(k)):                              # outer zones first
        r1 = ring_r[i]
        r0 = ring_r[i - 1] if i else 0.0
        strength = 0.0 if not bands or not peak else 0.25 + 0.5 * bands[i] / peak if bands[i] else 0.0
        a.circle(cx, cy, r1, fill=mix(BOLT, pal.bg, 1 - strength) if strength else (pal.face if i % 2 == 0 else pal.bg))
        if strength == 0.0 and i % 2:
            a.circle(cx, cy, r1, fill=pal.bg)
    for i in range(k):
        a.circle(cx, cy, ring_r[i], outline=pal.dim, width=2)
    zi = d.get("zone")
    if zi is not None and d.get("n3") is not None and d.get("n3") != 0:
        a.circle(cx, cy, ring_r[zi], outline=scol if pulse != 1 else BOLT, width=7 if pulse != 1 else 16)
        if zi:
            a.circle(cx, cy, ring_r[zi - 1], outline=scol, width=3)
    a.circle(cx, cy, 9, fill=pal.fg)
    unit = str(d.get("unit") or "")
    for i, e in enumerate(edges):
        lab = f"{e:g}" + (f" {unit}" if i == len(edges) - 1 else "")
        a.text(cx, cy - ring_r[i] + 24, lab, 22, pal.label, "mm", False)
    if bands:
        for i in range(k):                                    # strikes in the zone, in the lower half of the picture
            if bands[i]:
                r0 = ring_r[i - 1] if i else 0.0
                a.text(cx, cy + (r0 + ring_r[i]) / 2 + 8, str(bands[i]), 24, pal.fg, "mm", True)
    n = d.get("n")
    big = "---" if n is None else f"{n:g}"
    a.text(24, 586, big, a.fit(big, 84, 190), pal.fg if n else pal.dim, "ls")
    a.text(24 + min(190.0, a.tw(big, a.fit(big, 84, 190))) + 14, 560, "strikes", 26, pal.label, "ls")
    a.text(24 + min(190.0, a.tw(big, a.fit(big, 84, 190))) + 14, 590, "last hour", 26, pal.label, "ls")
    last, ago = d.get("last"), d.get("ago")
    if d.get("n3") == 0 and n in (0, None):
        a.text(576, 586, "none in 3 h", 30, pal.dim, "rs")
    elif last is not None:
        a.text(576, 566, f"last {num_text(last, 0)} {unit}", 34, scol if sev else pal.fg, "rs", True)
        if ago is not None:
            a.text(576, 600, _ago(ago), 26, pal.label, "rs")
    return a.done()


def _ago(m: float) -> str:
    return "just now" if m < 1 else f"{m:.0f} min ago" if m < 90 else f"{m / 60:.0f} h ago"


# ---- sun arc -----------------------------------------------------------------------------------------------------


def _hm(minutes: float) -> str:
    m = int(minutes) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def _hours(minutes: float) -> str:
    m = int(round(minutes))
    return f"{m // 60} h {m % 60:02d} min"


def sun_arc(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """A horizon, the path of the day from sunrise to sunset, the sun disc at its time (on the horizon and dim at
    night), the times, the length of the day with its change, and the moon with its phase. ``d``: ``rise``, ``set``,
    ``now`` (minutes after local midnight; None without a sun), ``change`` (minutes against yesterday or None),
    ``moon`` (lit fraction), ``waxing``, ``moon_name``."""
    a = Art(w, h, pal.bg, (720, 400))
    ax, ay, rx, ry = 330.0, 286.0, 246.0, 208.0
    rise, sset, now = d.get("rise"), d.get("set"), d.get("now")
    a.line([(ax - rx - 40, ay), (ax + rx + 40, ay)], pal.dim, 3, cap=False)
    pts = [(ax - rx * math.cos(math.pi * i / 80), ay - ry * math.sin(math.pi * i / 80)) for i in range(81)]
    day = rise is not None and sset is not None and sset > rise
    if day:
        for i in range(0, 80, 3):
            a.line(pts[i:i + 2], pal.dim, 2.5, cap=False)
        frac = (now - rise) / (sset - rise) if now is not None else -1.0
        up = 0.0 <= frac <= 1.0
        if up:
            k = round(frac * 80)
            a.line(pts[:k + 1], SC.SUN, 5)
            sx, sy = pts[k]
        else:
            sx, sy = (pts[0] if frac < 0 else pts[-1])
        col = SC.SUN if up else mix(SC.SUN, pal.bg, 0.65)
        a.circle(sx, sy, 34, fill=mix(col, pal.bg, 0.8))
        a.circle(sx, sy, 24, fill=mix(col, pal.bg, 0.5))
        a.circle(sx, sy, 16, fill=col)
        a.text(ax - rx, ay + 40, _hm(rise), 36, pal.fg, "ms")
        a.text(ax + rx, ay + 40, _hm(sset), 36, pal.fg, "ms")
        a.text(ax - rx, ay + 66, "sunrise", 22, pal.label, "ms")
        a.text(ax + rx, ay + 66, "sunset", 22, pal.label, "ms")
        length = sset - rise
        a.text(ax, ay - 70, _hours(length), 46, pal.fg, "ms")
        sub = "daylight"
        if d.get("change") is not None:
            sub += f"  {d['change']:+.0f} min vs yesterday"
        a.text(ax, ay - 36, sub, 24, pal.label, "ms")
        if now is not None:
            if up:
                a.text(ax, 388, f"{_hours(sset - now)} of daylight left", 28, SC.SUN, "ms", True)
            else:
                a.text(ax, 388, "sunrise in " + _hours((rise - now) % 1440) if frac < 0 else "after sunset", 28, pal.label, "ms")
    else:
        a.text(ax, ay - 60, "no sun times", 34, pal.dim, "ms")
    mx, my, mr = 628.0, 110.0, 44.0
    lit = d.get("moon")
    if lit is not None:
        SC.moon(a, mx, my, mr, lit, bool(d.get("waxing")))
        a.text(mx, my + mr + 38, f"{lit * 100:.0f}%", 30, SC.MOON, "ms")
        a.text(mx, my + mr + 62, str(d.get("moon_name") or ""), a.fit(str(d.get("moon_name") or ""), 20, 150), pal.label, "ms")
        for k, (key, lab) in enumerate((("moonrise", "rise"), ("moonset", "set"))):
            if d.get(key) is not None:
                a.text(714, my + mr + 92 + 24 * k, f"{lab} {_hm(d[key])}", 21, SC.MOON, "rs")   # clear of the arc
    return a.done()


# ---- forecast strip ----------------------------------------------------------------------------------------------

COL_W = 150.0


def forecast_columns(w: int, h: int, cols: int) -> int:
    """How many forecast columns fit a ``w`` x ``h`` box at the natural width of a column."""
    return max(1, min(cols, int(w / max(1, h) * 340 / COL_W)))


def forecast_strip(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Columns of label, icon, high (low), chance of rain. ``d``: ``cols`` (tuples ``label icon hi lo pop temp``), ``fahr``
    (temperatures are Fahrenheit: the colour scale is in Celsius), ``unit``, ``count`` (columns wanted or None)."""
    cols = list(d.get("cols") or ())
    n = forecast_columns(w, h, min(len(cols), int(d.get("count") or len(cols) or 1)))
    cols = cols[:n]
    a = Art(w, h, pal.bg, (COL_W * max(1, n), 340))
    if not cols:
        a.text(COL_W * max(1, n) / 2, 180, "no forecast", 44, pal.dim, "ms")
        return a.done()
    fahr = bool(d.get("fahr"))
    for i, (label, kind, hi, lo, pop, temp) in enumerate(cols):
        x = i * COL_W
        if i:
            a.line([(x, 30), (x, 310)], pal.track, 2, cap=False)
        cx = x + COL_W / 2
        a.text(cx, 56, str(label), a.fit(str(label), 32, COL_W - 20), pal.fg, "ms", True)
        if kind:
            SC.icon(a, kind, cx, 138, 96, bg=pal.bg)
        else:
            a.text(cx, 150, "---", 36, pal.dim, "ms")
        main = hi if hi is not None else temp
        if main is not None:
            c = (main - 32) * 5 / 9 if fahr else main
            a.text(cx, 232, f"{main:.0f}°", 48, temp_colour(c), "ms", True)
        if lo is not None:
            c = (lo - 32) * 5 / 9 if fahr else lo
            a.text(cx, 270, f"{lo:.0f}°", 32, mix(temp_colour(c), pal.fg, 0.35), "ms")
        if pop is not None:
            pc = RAIN_COL if pop >= 40 else mix(RAIN_COL, pal.label, 0.5)
            txt = f"{pop:.0f}%"
            tw = a.tw(txt, 28)
            SC.drop(a, cx - tw / 2 - 10, 314, 24, pc)
            a.text(cx + 8, 322, txt, 28, pc, "ms")
    return a.done()


# ---- set 3 (#565): light gauge, sky strip, precipitation, today tile -------------------------------------------------

LIGHT_TICKS = ((1, "1"), (10, "10"), (100, "100"), (1000, "1k"), (10000, "10k"), (100000, "100k"))
SOLAR_MAX = 1200.0
CLOUD_COL = (150, 162, 184)


def light_frac(lux: float | None) -> float:
    """Position on the log scale of the light bar (1 lux .. 100 000 lux = 0..1)."""
    if lux is None or lux <= 1:
        return 0.0
    return min(1.0, math.log10(lux) / 5.0)


def light_gauge(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Daylight as a log bar (night to full sun) with the word, the lux value and, under it, solar radiation on a
    linear bar. ``d``: ``lux`` (None = no value), ``est`` (lux worked out from the radiation), ``word``, ``solar``."""
    a = Art(w, h, pal.bg, (480, 260))
    lux, solar = d.get("lux"), d.get("solar")
    word = str(d.get("word") or "")
    col = SC.SUN if lux is not None and lux >= 400 else (150, 170, 220) if lux is not None else pal.dim
    a.text(16, 70, word or "---", a.fit(word or "---", 52, 240, True), pal.fg if word else pal.dim, "ls", True)
    if lux is not None:
        txt = f"{'~' if d.get('est') else ''}{lux:,.0f} lux"
        a.text(464, 66, txt, a.fit(txt, 30, 190), col, "rs", True)
    x0, x1, y0, y1 = 16.0, 464.0, 100.0, 134.0
    steps = 60
    for i in range(steps):
        t = i / steps
        c = mix((40, 52, 96), SC.SUN, min(1.0, t * 1.25) ** 1.4)
        a.rect(x0 + (x1 - x0) * t, y0, (x1 - x0) / steps + 1, y1 - y0, c if t <= light_frac(lux) else mix(c, pal.bg, 0.8))
    if lux is not None:
        mx = x0 + (x1 - x0) * light_frac(lux)
        a.poly([(mx, y1 + 4), (mx - 9, y1 + 20), (mx + 9, y1 + 20)], pal.fg)
    for v, lab in LIGHT_TICKS:
        tx = x0 + (x1 - x0) * light_frac(v)
        a.line([(tx, y1), (tx, y1 + 6)], pal.dim, 2, cap=False)
        a.text(min(max(tx, 30), 450), y1 + 44, lab, 20, pal.label, "ms")
    a.text(16, 214, "solar", 24, pal.label, "ls")
    sx0, sx1, sy0, sy1 = 100.0, 310.0, 196.0, 216.0
    a.rect(sx0, sy0, sx1 - sx0, sy1 - sy0, pal.track, r=6)
    if solar is not None:
        fw = (sx1 - sx0) * min(1.0, solar / SOLAR_MAX)
        if fw > 1:
            a.rect(sx0, sy0, fw, sy1 - sy0, SC.SUN, r=6)
        a.text(464, 216, f"{solar:.0f} W/m²", 26, pal.fg, "rs", True)
    else:
        a.text(464, 216, "---", 30, pal.dim, "rs")
    return a.done()


def sky_strip(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Cloud cover as eight segments (oktas, each filled by the share of cover) and visibility on a log bar, each with
    its word. ``d``: ``cloud`` (percent), ``cword``, ``vis`` (km), ``vword``, ``vtext`` (number with the source's unit)."""
    a = Art(w, h, pal.bg, (480, 260))
    cloud = d.get("cloud")
    a.text(16, 40, "cloud", 24, pal.label, "ls")
    a.text(464, 40, f"{cloud:.0f}%" if cloud is not None else "---", 30, pal.fg if cloud is not None else pal.dim, "rs", True)
    a.text(16, 96, str(d.get("cword") or "---"), 44, pal.fg if cloud is not None else pal.dim, "ls", True)
    seg = 8
    sw = 448.0 / seg
    for i in range(seg):
        fill = 0.0 if cloud is None else max(0.0, min(1.0, cloud / 100.0 * seg - i))
        a.rect(16 + i * sw + 2, 112, sw - 4, 34, mix(pal.track, CLOUD_COL, fill) if fill else pal.track, r=5)
    a.text(16, 190, "visibility", 24, pal.label, "ls")
    vis = d.get("vis")
    a.text(464, 190, str(d.get("vtext") or "---"), 30, pal.fg if vis is not None else pal.dim, "rs", True)
    vf = 0.0 if vis is None else max(0.0, min(1.0, (math.log10(max(vis, 0.1)) + 1) / 2.7))   # 0.1 km .. 50 km
    col = (255, 84, 72) if vis is not None and vis < 1 else (255, 176, 60) if vis is not None and vis < 5 else (96, 214, 128)
    a.rect(16, 204, 448, 18, pal.track, r=6)
    if vis is not None:
        a.rect(16, 204, max(6.0, 448 * vf), 18, col, r=6)
    a.text(16, 252, str(d.get("vword") or "---"), 28, col if vis is not None else pal.dim, "ls", True)
    return a.done()


def _particles(a: Art, kind: str, cx: float, y: float, s: float, col: RGB, pal: Pal) -> None:
    pts = [(-0.24, 0.0), (0.0, 0.07), (0.24, 0.0), (-0.12, 0.2), (0.12, 0.27)]
    for i, (dx, dy) in enumerate(pts):
        x, yy = cx + dx * s, y + dy * s
        k = ("snow" if i % 2 else "rain") if kind == "sleet" else ("hail" if i % 2 else "rain") if kind == "rain+hail" else kind
        if k == "snow":
            a.circle(x, yy, s * 0.035, fill=pal.fg)
        elif k == "hail":
            a.circle(x, yy, s * 0.04, fill=(214, 226, 244))
        elif kind == "drizzle":
            a.line([(x, yy), (x - s * 0.02, yy + s * 0.07)], col, max(2.0, s * 0.03))
        else:
            a.line([(x, yy), (x - s * 0.05, yy + s * 0.16)], col, max(2.0, s * 0.05))


def precip_gauge(w: int, h: int, d: Mapping[str, Any], pal: Pal, pulse: int | None = None) -> Image.Image:
    """The kind of precipitation (rain, drizzle, snow, sleet, hail, rain+hail, none) as a cloud with its particles, the word, the
    rate with its band and, when it is dry, the next rain of the forecast. ``d``: ``kind``, ``word``, ``rate``,
    ``unit``, ``band``, ``bcol`` (a tuple), ``next`` (text or None). ``pulse``: None, or 0/1 the frame of the flash of
    rain that just started (a bright border and a label on frame 1)."""
    a = Art(w, h, pal.bg, (480, 260))
    kind = str(d.get("kind") or "none")
    wet = kind != "none"
    col = tuple(d.get("bcol") or SC.RAIN) if wet else pal.dim
    SC.icon_cloud(a, 110, 100, 170, col=CLOUD_COL if wet else mix(CLOUD_COL, pal.bg, 0.6), bg=pal.bg)
    if wet:
        _particles(a, kind, 110, 150, 170, col, pal)
    word = str(d.get("word") or "---")
    a.text(224, 80, word, a.fit(word, 50, 244, True), pal.fg if d.get("word") else pal.dim, "ls", True)
    rate = d.get("rate")
    if rate is not None:
        txt = f"{num_text(rate, 1)} {d.get('unit') or ''}/h"
        a.text(224, 130, txt, a.fit(txt, 34, 244), col if wet else pal.label, "ls", True)
        if d.get("band"):
            a.text(224, 166, str(d["band"]), 26, col, "ls")
    if d.get("next"):
        a.text(16, 246, str(d["next"]), a.fit(str(d["next"]), 26, 448), SC.RAIN, "ls")
    if pulse is not None:
        a.rect(3, 3, 474, 254, None, outline=SC.RAIN if pulse else mix(SC.RAIN, pal.bg, 0.6), width=10 if pulse else 4, r=14)
        if pulse:
            a.text(464, 236, "RAIN STARTING", 30, SC.RAIN, "rs", True)
    return a.done()


def today_tile(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Today at a glance: the condition icon, temperature now, high and low, rain (chance and amount so far) and
    sunrise/sunset. ``d``: ``icon``, ``cond``, ``temp``, ``hi``, ``lo``, ``fahr``, ``unit``, ``pop``, ``rain``,
    ``rain_unit``, ``rise``, ``set`` (minutes after midnight)."""
    a = Art(w, h, pal.bg, (480, 260))
    a.text(16, 34, "TODAY", 24, pal.label, "ls", True)
    if d.get("cond"):
        a.text(464, 34, str(d["cond"]), a.fit(str(d["cond"]), 24, 300), pal.label, "rs")
    if d.get("icon"):
        SC.icon(a, str(d["icon"]), 80, 96, 90, bg=pal.bg)
    fahr = bool(d.get("fahr"))

    def tc(v: float) -> RGB:
        return temp_colour((v - 32) * 5 / 9 if fahr else v)

    t = d.get("temp")
    big = "---" if t is None else f"{t:.0f}°"
    a.text(170, 116, big, a.fit(big, 76, 170, True), tc(t) if t is not None else pal.dim, "ls", True)
    for k, (key, lab) in enumerate((("hi", "high"), ("lo", "low"))):
        v = d.get(key)
        a.text(400, 74 + k * 40, lab, 22, pal.label, "rs")
        a.text(464, 74 + k * 40, "---" if v is None else f"{v:.0f}°", 32, tc(v) if v is not None else pal.dim, "rs", True)
    a.line([(16, 150), (464, 150)], pal.track, 2, cap=False)
    pop, rain = d.get("pop"), d.get("rain")
    SC.drop(a, 30, 168, 26, SC.RAIN)
    parts = []
    if pop is not None:
        parts.append(f"{pop:.0f}%")
    if rain is not None:
        fine = 2 if str(d.get("rain_unit") or "").lower().startswith("in") else 1
        parts.append(f"{num_text(rain, fine)} {d.get('rain_unit') or ''}".strip())
    a.text(52, 196, "  ".join(parts) or "---", 32, SC.RAIN if parts else pal.dim, "ls", True)
    if d.get("rise") is not None and d.get("set") is not None:
        a.text(16, 246, f"sunrise {_hm(d['rise'])}", 26, SC.SUN, "ls")
        a.text(464, 246, f"sunset {_hm(d['set'])}", 26, SC.SUN, "rs")
    return a.done()


# ---- set 4 (#565): comfort chart, air quality and pollen ---------------------------------------------------------------

COMFORT_T = (-10.0, 40.0)      # the chart's temperature axis (Celsius, the labels follow the source's unit)
COMFORT_ZONE = ((18.0, 26.0), (30.0, 60.0))      # temperature and humidity of the comfortable box
DEW_LINES = ((10.0, "10"), (16.0, "16"), (21.0, "21"))    # dew point curves (Celsius)
AQ_COLS = ((96, 214, 128), (232, 208, 72), (255, 154, 60), (255, 84, 72), (186, 84, 200), (150, 40, 80))
POLLEN_COL = (232, 208, 72)


def dew_rh(dew_c: float, t_c: float) -> float:
    """Relative humidity (percent) at air temperature ``t_c`` for the dew point ``dew_c`` (Magnus formula)."""
    f = lambda t: math.exp(17.62 * t / (243.12 + t))
    return 100.0 * f(dew_c) / f(t_c)


def comfort_chart(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Temperature against humidity with the comfortable box, dew point curves and a dot for now. ``d``: ``temp`` and
    ``rh`` (None = no value), ``fahr``, ``unit``, ``dew``, ``word``, ``wcol`` (a tuple), ``feels``."""
    a = Art(w, h, pal.bg, (480, 260))
    x0, x1, y0, y1 = 46.0, 330.0, 12.0, 206.0
    t0, t1 = COMFORT_T
    fahr = bool(d.get("fahr"))

    def px(c: float) -> float:
        return x0 + (x1 - x0) * (min(t1, max(t0, c)) - t0) / (t1 - t0)

    def py(rh: float) -> float:
        return y1 - (y1 - y0) * min(100.0, max(0.0, rh)) / 100.0

    a.rect(x0, y0, x1 - x0, y1 - y0, pal.face, outline=pal.track, width=2)
    (zt0, zt1), (zh0, zh1) = COMFORT_ZONE
    a.rect(px(zt0), py(zh1), px(zt1) - px(zt0), py(zh0) - py(zh1), mix((96, 214, 128), pal.bg, 0.78), r=4)
    for rh in (25, 50, 75):
        a.line([(x0, py(rh)), (x1, py(rh))], pal.track, 1.5, cap=False)
        a.text(x0 - 6, py(rh) + 7, str(rh), 20, pal.dim, "rs")
    for c in (0, 10, 20, 30):
        lab = f"{c * 9 / 5 + 32:.0f}" if fahr else str(c)
        a.line([(px(c), y1), (px(c), y1 + 6)], pal.dim, 2, cap=False)
        a.text(px(c), y1 + 24, lab, 20, pal.dim, "ms")
    for dc, lab in DEW_LINES:
        pts = [(px(c), py(dew_rh(dc, c))) for c in [dc + i * 0.5 for i in range(0, int((t1 - dc) * 2) + 1)] if dew_rh(dc, c) <= 100.0]
        if len(pts) > 1:
            a.line(pts, mix(pal.dim, pal.bg, 0.3), 1.5, cap=False)
            a.text(pts[-1][0] - 4, max(y0 + 16, pts[-1][1] - 4), lab, 18, pal.dim, "rs")
    t, rh = d.get("temp"), d.get("rh")
    col = tuple(d.get("wcol") or pal.fg) if t is not None and rh is not None else pal.dim
    if t is not None and rh is not None:
        c = (t - 32) * 5 / 9 if fahr else t
        a.line([(px(c), y0), (px(c), y1)], mix(col, pal.bg, 0.55), 1.5, cap=False)
        a.line([(x0, py(rh)), (x1, py(rh))], mix(col, pal.bg, 0.55), 1.5, cap=False)
        a.circle(px(c), py(rh), 9, fill=col, outline=pal.bg, width=3)
    else:
        a.text((x0 + x1) / 2, (y0 + y1) / 2 + 10, "no data", 30, pal.dim, "ms")
    a.text(x0, 252, f"°{d.get('unit') or 'C'} across, % humidity up", 20, pal.label, "ls")
    word = str(d.get("word") or "---")
    a.text(348, 52, word, a.fit(word, 36, 124, True), col if d.get("word") else pal.dim, "ls", True)
    tt = "---" if t is None else f"{t:.0f}°"
    a.text(348, 112, tt, a.fit(tt, 56, 124, True), pal.fg if t is not None else pal.dim, "ls", True)
    a.text(348, 146, "---" if rh is None else f"{rh:.0f} %", 32, pal.fg if rh is not None else pal.dim, "ls", True)
    if d.get("dew") is not None:
        a.text(344, 184, f"dew {d['dew']:.0f}°", 24, pal.label, "ls")
    if d.get("feels") is not None:
        a.text(344, 216, f"feels {d['feels']:.0f}°", 24, pal.label, "ls")
    return a.done()


def aq_colour(level: int) -> RGB:
    return AQ_COLS[max(0, min(len(AQ_COLS) - 1, level))]


def air_quality(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """The air quality index on a banded bar with its word, the pollutants (``pm2_5``, ``pm10``, ``ozone``, ``no2``,
    ``so2``) as small bars against their guideline and, when the source has them, the three pollen groups. ``d``:
    ``aqi``, ``level`` (0-5), ``word``, ``scale`` (``us``/``eu``), ``edges`` (upper edge of each band, last = scale end),
    ``gases`` (list of ``(label, value, limit)``), ``pollen`` (list of ``(label, grains, level 0-4)``)."""
    a = Art(w, h, pal.bg, (480, 260))
    aqi = d.get("aqi")
    col = aq_colour(int(d.get("level") or 0)) if aqi is not None else pal.dim
    a.text(16, 40, "AIR QUALITY", 22, pal.label, "ls", True)
    a.text(464, 40, str(d.get("scale") or "").upper() + " AQI" if aqi is not None else "", 22, pal.label, "rs")
    big = "---" if aqi is None else f"{aqi:.0f}"
    a.text(16, 104, big, 64, col, "ls", True)
    word = str(d.get("word") or "")
    a.text(464, 100, word, a.fit(word or "-", 36, 280, True), col, "rs", True)
    edges = list(d.get("edges") or ())
    bx0, bx1, by0, by1 = 16.0, 464.0, 118.0, 138.0
    if edges:
        top = edges[-1]
        lo = 0.0
        for i, e in enumerate(edges):
            x_a, x_b = bx0 + (bx1 - bx0) * lo / top, bx0 + (bx1 - bx0) * e / top
            a.rect(x_a + 1, by0, x_b - x_a - 2, by1 - by0, aq_colour(i) if aqi is not None and i == int(d.get("level") or 0) else mix(aq_colour(i), pal.bg, 0.7), r=4)
            lo = e
        if aqi is not None:
            mx = bx0 + (bx1 - bx0) * min(1.0, max(0.0, aqi) / top)
            a.poly([(mx, by1 + 3), (mx - 8, by1 + 18), (mx + 8, by1 + 18)], pal.fg)
    gases = list(d.get("gases") or ())
    pollen = list(d.get("pollen") or ())
    rows = gases[:5]
    y = 176.0
    if rows:
        cw = 448.0 / len(rows)
        for i, (lab, val, lim) in enumerate(rows):
            x = 16 + i * cw
            frac = 0.0 if val is None or not lim else min(1.0, val / (lim * 2))
            over = val is not None and lim and val > lim
            a.text(x, y, lab, 20, pal.label, "ls")
            a.rect(x, y + 8, cw - 12, 10, pal.track, r=4)
            if val is not None and frac > 0:
                a.rect(x, y + 8, max(4.0, (cw - 12) * frac), 10, AQ_COLS[3] if over else AQ_COLS[0], r=4)
            a.text(x, y + 42, "---" if val is None else num_text(val, 0 if val >= 10 else 1), 24, pal.fg if val is not None else pal.dim, "ls", True)
    if pollen:
        cw = 448.0 / len(pollen)
        for i, (lab, val, lev) in enumerate(pollen):
            x = 16 + i * cw
            a.text(x, 254, lab, 20, pal.label, "ls")
            for k in range(4):
                a.circle(x + 90 + k * 20, 248, 6, fill=mix(POLLEN_COL, AQ_COLS[3], k / 3.0) if val is not None and k < lev else pal.track)
    return a.done()
