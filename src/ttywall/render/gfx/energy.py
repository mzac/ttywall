"""The energy page (#743, docs/design/new-graphics.md): the graphics page ``graphics: {scene: energy}``
(``EnergyScene``) and the picture of an ``energy.flow`` pixel box (``box_picture``). Power flow between solar,
battery, grid and house, today's energy and the day's curve. Pillow only, no I/O; all values come from
``render/energymodel.py``."""
from __future__ import annotations

import math
from typing import Any, Sequence

from PIL import Image

from ttywall.render import energymodel as EM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

PV_C, GRID_C, BAT_C, HOUSE_C = wx.SUN, wx.PRESS, wx.HUMID, (226, 231, 240)
GHOST = (112, 104, 78)
SPOKE = (58, 68, 88)
AXIS = (52, 62, 80)
NAMES = {"pv": "solar", "bat": "battery", "grid": "grid"}
COLOURS = {"pv": PV_C, "bat": BAT_C, "grid": GRID_C}


def kw_txt(v: float | None) -> str:
    if v is None:
        return "–"
    a = abs(v)
    return f"{a:.2f}" if a < 100 else f"{a:.1f}" if a < 1000 else f"{a:.0f}"


def signed(v: float | None) -> str:
    if v is None:
        return "–"
    return ("−" if v <= -0.005 else "+" if v >= 0.005 else "") + kw_txt(v)


def kwh_txt(v: float) -> str:
    return f"{v:.1f}" if abs(v) < 1000 else f"{v:.0f}"


# ---------------------------------------------------------------- icons (shapes only)
def icon_house(c: wx.C, cx: float, cy: float, s: float, col: P.RGB) -> None:
    c.poly([(cx, cy - s * 0.5), (cx - s * 0.56, cy - s * 0.02), (cx + s * 0.56, cy - s * 0.02)], col)
    c.rect(cx - s * 0.38, cy - s * 0.06, s * 0.76, s * 0.52, col, r=s * 0.04)
    c.rect(cx - s * 0.1, cy + s * 0.16, s * 0.2, s * 0.3, wx.CARD)


def icon_pylon(c: wx.C, cx: float, cy: float, s: float, col: P.RGB) -> None:
    w = max(1.6, s * 0.065)
    top, bot = cy - s * 0.5, cy + s * 0.5
    c.line([(cx - s * 0.3, bot), (cx - s * 0.07, top), (cx + s * 0.07, top), (cx + s * 0.3, bot)], col, width=w)
    for yy, hw in ((top + s * 0.2, 0.4), (top + s * 0.42, 0.32)):
        c.line([(cx - s * hw, yy), (cx + s * hw, yy)], col, width=w)
    c.line([(cx - s * 0.2, bot - s * 0.38), (cx + s * 0.24, bot - s * 0.14), (cx - s * 0.26, bot - s * 0.14),
            (cx + s * 0.2, bot - s * 0.38)], col, width=w * 0.8)


def icon_battery(c: wx.C, x: float, y: float, w: float, h: float, pct: float | None, col: P.RGB) -> None:
    """Battery lying down: outline, terminal, five cells filled to the charge level."""
    c.rect(x, y, w, h, None, r=h * 0.16, outline=wx.SOFT, width=max(2, h * 0.055))
    c.rect(x + w + 1, y + h * 0.3, h * 0.12, h * 0.4, wx.SOFT, r=2)
    pad = h * 0.14
    iw, ih = w - 2 * pad, h - 2 * pad
    gap = max(2, h * 0.05)
    cw = (iw - gap * 4) / 5
    for i in range(5):
        x0 = x + pad + i * (cw + gap)
        c.rect(x0, y + pad, cw, ih, wx.TRACK, r=h * 0.05)
        if pct is not None and pct > i * 20:
            c.rect(x0, y + pad, max(2, cw * min(1.0, (pct - i * 20) / 20)), ih, col, r=h * 0.05)


# ---------------------------------------------------------------- lines and ribbons
def dashed(c: wx.C, pts: Sequence[tuple[float, float]], col: P.RGB, width: float = 1.5, dash: float = 8,
           gap: float = 6) -> None:
    carry, on = 0.0, True
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg <= 0:
            continue
        pos = 0.0
        while pos < seg:
            want = dash if on else gap
            step = min(want - carry, seg - pos)
            if on:
                a, b = pos / seg, (pos + step) / seg
                c.line([(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a), (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)], col,
                       width=width, round_cap=False)
            pos += step
            carry += step
            if carry >= want - 1e-6:
                carry, on = 0.0, not on


def _bezier(p0: Any, p1: Any, p2: Any, p3: Any, n: int = 56) -> list[tuple[float, float]]:
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def _turn(p0: Any, da: Any, p3: Any, db: Any, width: float) -> list[tuple[float, float]]:
    """One rounded right-angle corner: straight out of the first port, a circular arc, straight into the second
    (``da``, ``db``: the ports' directions towards the junction)."""
    cx, cy = (p0[0], p3[1]) if da[0] == 0 else (p3[0], p0[1])
    r = min(math.hypot(cx - p0[0], cy - p0[1]), math.hypot(p3[0] - cx, p3[1] - cy)) * 0.82
    r = max(r, width / 2 + 6)
    ox, oy = cx - da[0] * r - db[0] * r, cy - da[1] * r - db[1] * r
    pts = [p0]
    for i in range(31):
        th = math.radians(i * 3)
        pts.append((ox + r * (db[0] * math.cos(th) + da[0] * math.sin(th)),
                    oy + r * (db[1] * math.cos(th) + da[1] * math.sin(th))))
    pts.append(p3)
    return pts


def _at(pts: Sequence[tuple[float, float]], acc: Sequence[float], dist: float) -> tuple[Any, Any]:
    """Point and unit tangent at ``dist`` along the polyline."""
    dist = max(0.0, min(acc[-1], dist))
    for i in range(1, len(pts)):
        seg = acc[i] - acc[i - 1]
        if acc[i] >= dist and seg > 1e-9:
            a, b = pts[i - 1], pts[i]
            f = (dist - acc[i - 1]) / seg
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f), ((b[0] - a[0]) / seg, (b[1] - a[1]) / seg)
    return pts[-1], (0.0, 1.0)


def ribbon(c: wx.C, pts: Sequence[tuple[float, float]], width: float, col: P.RGB, s: float) -> None:
    """Band of constant width along ``pts``, flat at its start, pointed at its end. V-shaped gaps cut it into arrow
    segments, so the direction reads without colour."""
    acc = [0.0]
    for a, b in zip(pts, pts[1:]):
        acc.append(acc[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = acc[-1]
    head = min(total * 0.3, width * 0.5 + 10 * s)
    left, right = [], []
    for i in range(73):
        p, t = _at(pts, acc, (total - head) * i / 72)
        left.append((p[0] - t[1] * width / 2, p[1] + t[0] * width / 2))
        right.append((p[0] + t[1] * width / 2, p[1] - t[0] * width / 2))
    c.poly(left + [pts[-1]] + right[::-1], col)
    hw = width / 2 + 1.5
    ln = min(width * 0.3, 13 * s) if width >= 12 * s else 0.0
    step = max(40 * s, width * 0.8)
    pos = step * 0.55
    while pos < total - head - 4 * s:
        pb, tb = _at(pts, acc, pos - ln)            # the V follows the bend: its ends sit on the band's own edges
        tip, _ = _at(pts, acc, pos + ln)
        c.line([(pb[0] - tb[1] * hw, pb[1] + tb[0] * hw), tip, (pb[0] + tb[1] * hw, pb[1] - tb[0] * hw)], wx.CARD,
               width=max(2.5, 3.4 * s), round_cap=False)
        pos += step


# ---------------------------------------------------------------- the flow diagram
def _number(c: wx.C, x: float, y: float, num: str, unit: str, size: float, room: float, col: P.RGB,
            anchor: str = "l", ur: float = 0.36) -> float:
    """``c.value`` made smaller until it fits ``room``."""
    total = c.tw(num, size) + size * 0.08 + c.tw(unit, size * ur)
    if total > room > 0:
        size *= room / total
    return c.value(x, y, num, unit, size, fill=col, usize=size * ur, anchor=anchor)


def _state_message(c: wx.C, x: float, y: float, w: float, h: float, word: str, reason: str, s: float) -> None:
    size = 46 * s
    P.sev_glyph(c, x + w / 2, y + h / 2 - size * 1.5, size * 1.6, "unknown")
    word = P.fit(c, word[:1].upper() + word[1:], size, w - 40, True)
    c.text(x + w / 2, y + h / 2 + size * 0.3, word, size, wx.TXT, anchor="ms", bold=True)
    c.text(x + w / 2, y + h / 2 + size * 1.4, P.fit(c, reason, size * 0.55, w - 40), size * 0.55, wx.SOFT, anchor="ms")


def flow(c: wx.C, x: float, y: float, w: float, h: float, m: EM.Model, k: float, s: float = 1.0) -> float:
    """The diagram in (x, y, w, h); ``k`` = ribbon pixels per kW at size 1. Returns the scale it used."""
    n = m.now
    maxw = 1340 * s
    if w > maxw:                     # a wide card: keep the diagram together
        x, w = x + (w - maxw) / 2, maxw
    if sum((n.has_pv, n.has_bat, n.has_grid, n.has_load)) == 1:     # one node alone: in the middle
        if n.has_grid:
            x += w / 2 - 190 * s            # the grid's figures end at 304 px, about 190 px their middle
        elif n.has_load:
            x -= w / 2 - 200 * s
    lx, rx = x + 330 * s, x + w - 404 * s
    hx, hy = (lx + rx) / 2, y + h * 0.5 + 8 * s
    top_y, bot_y = y + 152 * s, y + h - 150 * s
    port = {"pv": ((hx, top_y), (0, 1), (1, 0)), "bat": ((hx, bot_y), (0, -1), (1, 0)),
            "grid": ((lx, hy), (1, 0), (0, 1)), "house": ((rx, hy), (-1, 0), (0, 1))}
    rank = {"pv": {"grid": -1, "bat": 0, "house": 1}, "bat": {"grid": -1, "pv": 0, "house": 1},
            "grid": {"pv": -1, "house": 0, "bat": 1}, "house": {"pv": -1, "grid": 0, "bat": 1}}
    shown = {"pv": n.has_pv, "bat": n.has_bat, "grid": n.has_grid, "house": n.has_load}
    fl = EM.flows(n)
    # a ribbon bundle never gets wider than the gap between the nodes allows
    totals = [sum(f.kw for f in fl if name in (f.a, f.b)) for name in port]
    top = max(totals, default=0.0)
    if top * k > 130:
        k = 130 / top
    widths = {(f.a, f.b): max(5 * s, f.kw * k * s) for f in fl}
    idle_nodes = [name for name in port if shown[name] and not any(name in (f.a, f.b) for f in fl)]
    if sum(shown.values()) >= 2 and idle_nodes:
        for name in idle_nodes:                         # idle spokes: every node keeps its dotted link
            dead = name == "grid" and n.outage
            dashed(c, [port[name][0], (hx, hy)], wx.mix(wx.RED, wx.CARD, 0.45) if dead else SPOKE, width=3 * s,
                   dash=3 * s, gap=9 * s)
        c.circle(hx, hy, 7 * s, fill=SPOKE)
    offs: dict[tuple[str, str, str], float] = {}
    for name in port:                                   # ribbons side by side at each port
        mine = sorted((f for f in fl if name in (f.a, f.b)), key=lambda f: rank[name][f.b if f.a == name else f.a])
        cur = -sum(widths[(f.a, f.b)] for f in mine) / 2
        for f in mine:
            wd = widths[(f.a, f.b)]
            offs[(name, f.a, f.b)] = cur + wd / 2
            cur += wd
    for f in sorted(fl, key=lambda f: -f.kw):
        a, b = ("house" if v == "house" else v for v in (f.a, f.b))
        (pa, da, na), (pb, db, nb) = port[a], port[b]
        oa, ob = offs[(a, f.a, f.b)], offs[(b, f.a, f.b)]
        p0 = (pa[0] + na[0] * oa, pa[1] + na[1] * oa)
        p3 = (pb[0] + nb[0] * ob, pb[1] + nb[1] * ob)
        if da[0] == -db[0] and da[1] == -db[1]:          # straight through the junction
            d = math.hypot(p3[0] - p0[0], p3[1] - p0[1]) * 0.4
            pts = _bezier(p0, (p0[0] + da[0] * d, p0[1] + da[1] * d), (p3[0] + db[0] * d, p3[1] + db[1] * d), p3)
        else:
            pts = _turn(p0, da, p3, db, widths[(f.a, f.b)])
        ribbon(c, pts, widths[(f.a, f.b)], COLOURS[f.a], s)
    capsz = 16 * s if s >= 0.9 else 14
    ssz = 26 * s if s >= 0.9 else 20

    if n.has_pv:                                        # solar, top
        num, ic = 88 * s, 62 * s
        txt = kw_txt(n.pv)
        room = min(w * 0.45, 420 * s)
        total = min(room, ic + 18 * s + c.tw(txt, num) + num * 0.08 + c.tw("kW", num * 0.36))
        x0 = hx - total / 2
        base = top_y - 26 * s
        idle = n.pv is None or n.pv < EM.IDLE_KW
        wx.icon_sun(c, x0 + ic / 2, base - num * 0.36, ic * 1.3, col=wx.mix(PV_C, wx.CARD, 0.6) if idle else PV_C)
        c.caps(x0 + ic + 20 * s, base - num * 0.86, "Solar", capsz)
        _number(c, x0 + ic + 18 * s, base, txt, "kW", num, room - ic - 18 * s, wx.SOFT if idle else wx.TXT)

    if n.has_bat:                                       # battery, bottom
        bw, bh = 150 * s, 66 * s
        col = {"warn": wx.AMBER, "crit": wx.RED}.get(n.bat_level, BAT_C)
        num = 80 * s
        ptxt, unit = (f"{n.soc:.0f}", "%") if n.soc is not None else (kw_txt(n.bat), "kW")
        ur = 0.42 if unit == "%" else 0.36
        total = bw + 34 * s + c.tw(ptxt, num) + num * 0.08 + c.tw(unit, num * ur)
        x0 = hx - total / 2
        by = bot_y + 30 * s
        icon_battery(c, x0, by, bw, bh, n.soc, col)
        c.value(x0 + bw + 34 * s, by + bh - 4 * s, ptxt, unit, num, fill=wx.TXT, usize=num * ur)
        if n.bat is None:
            sub = "–"
        elif abs(n.bat) < EM.IDLE_KW:
            sub = "idle"
        else:
            sub = f"{signed(n.bat)} kW  {'charging' if n.bat > 0 else 'discharging'}"
        sy = by + bh + 34 * s
        csz = 16 * s if s >= 0.9 else 14
        bsz = 25 * s if s >= 0.9 else 20
        cw = sum(c.tw(ch, csz, True) for ch in "BATTERY") + 0.14 * csz * 6 + 16 * s
        sx = hx - (c.tw(sub, bsz) + cw) / 2
        c.caps(sx, sy - 1, "Battery", csz)
        c.text(sx + cw, sy, sub, bsz, wx.SOFT)
        if n.bat_level in ("warn", "crit"):
            P.badge(c, x0 + total + 26 * s, by + bh / 2, n.bat_level, "Low" if n.bat_level == "warn" else "Critical",
                    17 if s >= 0.9 else 14)

    if n.has_grid:                                      # grid, left
        gx = lx - 26 * s
        num = 84 * s
        room = min(gx - x - 16 * s, 320 * s)
        gw = c.caps(gx, hy - 76 * s, "Grid", capsz, anchor="r")
        icon_pylon(c, gx - gw - 34 * s, hy - 84 * s, 46 * s, wx.mix(wx.RED, wx.CARD, 0.25) if n.outage else GRID_C)
        if n.outage:
            g, osz = 50 * s, 46 * s
            ow = c.tw("OUTAGE", osz, True)
            P.sev_glyph(c, gx - ow - 16 * s - g / 2, hy + 9 * s, g, "crit")
            c.text(gx, hy + 26 * s, "OUTAGE", osz, wx.RED, anchor="rs", bold=True)
            wsz = 24 * s if s >= 0.9 else 19
            c.text(gx, hy + 70 * s, P.fit(c, n.why, wsz, room), wsz, wx.SOFT, anchor="rs")
            if n.since:
                c.text(gx, hy + 104 * s, f"since {n.since}", wsz, wx.LABEL, anchor="rs")
            mx = (lx + hx) / 2                           # the broken link: a gap with a cross on the dotted spoke
            c.rect(mx - 22 * s, hy - 22 * s, 44 * s, 44 * s, wx.CARD)
            kx = 13 * s
            c.line([(mx - kx, hy - kx), (mx + kx, hy + kx)], wx.RED, width=5 * s)
            c.line([(mx - kx, hy + kx), (mx + kx, hy - kx)], wx.RED, width=5 * s)
        else:
            idle = n.grid is None or abs(n.grid) < EM.IDLE_KW
            _number(c, gx, hy + 30 * s, kw_txt(n.grid), "kW", num, room, wx.SOFT if idle else wx.TXT, anchor="r")
            word = "no value" if n.grid is None else "idle" if idle else "exporting" if n.grid < 0 else "importing"
            ww = c.tw(word, ssz)
            c.text(gx, hy + 74 * s, word, ssz, wx.SOFT, anchor="rs")
            if not idle:                                # arrow: away from the house = export
                ax, ay = gx - ww - 40 * s, hy + 65 * s
                dx = -1 if n.grid < 0 else 1
                c.line([(ax - dx * 14 * s, ay), (ax + dx * 14 * s, ay)], wx.SOFT, width=3 * s)
                c.poly([(ax + dx * 20 * s, ay), (ax + dx * 6 * s, ay - 9 * s), (ax + dx * 6 * s, ay + 9 * s)], wx.SOFT)

    if n.has_load:                                      # house, right: the hero number
        x1 = rx + 30 * s
        hero = 124 * s
        icon_house(c, x1 + 24 * s, hy - 92 * s, 46 * s, HOUSE_C)
        c.caps(x1 + 60 * s, hy - 84 * s, "House", capsz)
        _number(c, x1 - 4 * s, hy + 44 * s, kw_txt(n.load), "kW", hero, x + w - x1 - 14 * s, wx.TXT, ur=0.3)
        parts = [(f.kw, COLOURS[f.a], NAMES[f.a]) for f in fl if f.b == "house"]
        total = sum(p[0] for p in parts)
        if n.load and total >= 0.9 * n.load:            # where the house's power comes from, when all of it is known
            cur, bw, by = x1, min(330 * s, x + w - x1 - 14 * s), hy + 72 * s
            for v, col, _ in parts:
                ww = bw * v / total
                c.rect(cur, by, max(3, ww - 3 * s), 10 * s, col, r=3 * s)
                cur += ww
            psz = 23 * s if s >= 0.9 else 18
            words = [f"{v / total * 100:.0f}% {name}" for v, _, name in parts]
            need = sum(18 * s + c.tw(t, psz) + 22 * s for t in words) - 22 * s
            psz *= min(1.0, (x + w - x1 - 8 * s) / max(1.0, need))
            cur = x1
            for (_, col, _), t in zip(parts, words):
                c.circle(cur + 6 * s, by + 36 * s, 5 * s, fill=col)
                cur += 18 * s + c.text(cur + 18 * s, by + 44 * s, t, psz, wx.SOFT) + 22 * s
    return k


# ---------------------------------------------------------------- today's energy
def today_card(c: wx.C, x: float, y: float, w: float, h: float, d: EM.Today) -> None:
    P.card(c, x, y, w, h, "Today", "kWh · since midnight")
    px, pw = x + 24, w - 48
    scale = pw / max(d.pv or 0.0, d.load or 0.0, d.imp or 0.0, d.exp or 0.0, 1.0)
    rows: list[tuple[str, float, list[tuple[float, P.RGB, bool, str]]]] = []
    if d.pv is not None:
        if d.exp is not None:
            out = min(d.exp, d.pv)
            rows.append(("Solar produced", d.pv, [(d.pv - out, PV_C, False, "used or stored"),
                                                  (out, PV_C, True, "exported")]))
        else:
            rows.append(("Solar produced", d.pv, [(d.pv, PV_C, False, "")]))
    if d.load is not None:
        if d.imp is not None:
            got = min(d.imp, d.load)
            rows.append(("House consumed", d.load, [(d.load - got, HOUSE_C, False, "own power"),
                                                    (got, GRID_C, True, "imported")]))
        else:
            rows.append(("House consumed", d.load, [(d.load, HOUSE_C, False, "")]))
    if d.imp is not None and d.load is None:
        rows.append(("Grid imported", d.imp, [(d.imp, GRID_C, True, "")]))
    if d.exp is not None and d.pv is None:
        rows.append(("Grid exported", d.exp, [(d.exp, PV_C, True, "")]))
    rows = rows[:2]
    yy = y + 74
    for label, total, parts in rows:
        c.caps(px, yy, label, 15)
        _number(c, px, yy + 62, kwh_txt(total), "kWh", 58, pw, wx.TXT, ur=24 / 58)
        by = yy + 82
        c.rect(px, by, pw, 22, (26, 32, 43), r=5)
        cur = px
        for v, col, hollow, _ in parts:
            ww = v * scale
            if ww >= 2:
                if hollow:
                    c.rect(cur, by, max(3, ww - 3), 22, wx.mix(col, wx.CARD, 0.72), r=5, outline=col, width=2)
                    for i in range(1, int(ww // 14)):   # hatching: "crossed the meter" reads without colour
                        c.line([(cur + i * 14 - 5, by + 18), (cur + i * 14 + 3, by + 4)], col, width=1.6,
                               round_cap=False)
                else:
                    c.rect(cur, by, max(3, ww - 3), 22, col, r=5)
            cur += ww
        legend = [p for p in parts if p[3]]
        if legend:
            need = sum(26 + c.tw(kwh_txt(v), 24) + 8 + c.tw(name, 20) + 30 for v, _, _, name in legend) - 30
            f = min(1.0, pw / max(1.0, need))
            cur = px
            for v, col, hollow, name in legend:
                if hollow:
                    c.rect(cur, by + 38, 16, 16, wx.mix(col, wx.CARD, 0.72), r=3, outline=col, width=2)
                else:
                    c.rect(cur, by + 38, 16, 16, col, r=3)
                cur += 26 * f
                cur += c.text(cur, by + 53, kwh_txt(v), 24 * f, wx.TXT) + 8 * f
                cur += c.text(cur, by + 53, name, 20 * f, wx.LABEL) + 30 * f
        yy += 170
    shares = [s for s in (("Self-sufficiency", d.sufficiency, "not taken from the grid", HOUSE_C),
                          ("Self-consumption", d.consumption, "of solar used on site", PV_C)) if s[1] is not None]
    if not shares:
        return
    yy = y + 74 + 170 * max(len(rows), 0) + 4 if rows else y + 60
    if rows:
        c.line([(px, yy - 6), (px + pw, yy - 6)], wx.CARD_EDGE, width=1, round_cap=False)
    for i, (label, val, sub, col) in enumerate(shares):
        cx = px + i * (pw / 2 + 8)
        cw = pw / 2 - 8
        c.caps(cx, yy + 26, label, 15)
        c.value(cx, yy + 98, f"{val:.0f}", "%", 72, fill=wx.TXT, usize=30)
        c.rect(cx, yy + 114, cw, 8, wx.TRACK, r=4)
        c.rect(cx, yy + 114, max(8, cw * min(100.0, max(0.0, val)) / 100), 8, col, r=4)
        c.text(cx, yy + 146, P.fit(c, sub, 16, cw), 16, wx.DIM)


# ---------------------------------------------------------------- the day's curve
def _nice(value: float, steps: Sequence[float]) -> float:
    return next((s for s in steps if s >= value), math.ceil(value))


def day_card(c: wx.C, x: float, y: float, w: float, h: float, m: EM.Model, night: bool = False) -> None:
    """``night`` (the red look, #799): solar and house are both red then, so the house line is dashed."""
    P.card(c, x, y, w, h, "Power  ·  today", "5-min means · time local")
    d, n = m.day, m.now
    if d.empty:
        P.sev_glyph(c, x + w / 2 - 190, y + h / 2 + 12, 36, "unknown" if m.state else "info")
        c.text(x + w / 2 - 158, y + h / 2 + 21, "No power history yet", 26, wx.SOFT)
        return
    lower = n.has_grid or n.has_bat or bool(d.grid or d.battery)
    upper = n.has_pv or n.has_load or bool(d.pv or d.load or d.yesterday)     # a meter on the grid only: no such lane
    gx0, gx1 = x + 176, x + w - 486
    top, mid = y + 58, y + (184 if lower else 268)
    l2c, l2h = (y + 240, 28) if upper else (y + 164, 100)
    bottom = l2c + l2h if lower else mid
    vstep = _nice(d.peak / 3 * 0.98, (0.25, 0.5, 1, 2, 3, 4, 5, 10, 20, 50, 100, 200, 500, 1000))
    vmax = vstep * 3
    smax = _nice(d.peak_signed * 0.85, (0.5, 1, 2, 3, 5, 8, 10, 20, 30, 50, 100, 200, 500, 1000))

    def X(f: float) -> float:
        return gx0 + (gx1 - gx0) * f

    def Y1(v: float) -> float:
        return mid - (mid - top) * max(0.0, min(v, vmax)) / vmax

    def Y2(v: float) -> float:
        return l2c - l2h * max(-smax, min(smax, v)) / smax

    xn = X(d.now)
    for f, label in d.hours:
        c.line([(X(f), top - 6), (X(f), bottom + 6)], wx.GRID, width=1, round_cap=False)
        if abs(X(f) - xn) > 34:
            c.text(X(f), y + h - 14, label, 15, wx.DIM, anchor="ms")
    for i in range(4 if upper else 0):
        v = vstep * i
        c.line([(gx0, Y1(v)), (gx1, Y1(v))], wx.GRID if i else AXIS, width=1, round_cap=False)
        c.text(gx0 - 10, Y1(v) + 5, f"{v:g}", 14, wx.DIM, anchor="rs")
    if lower:
        c.line([(gx0, l2c), (gx1, l2c)], AXIS, width=1, round_cap=False)
        for v in (smax, -smax):
            c.text(gx0 - 10, Y2(v) + 5, f"{'+' if v > 0 else '−'}{abs(v):g}", 14, wx.DIM, anchor="rs")
    # lane labels
    c.text(x + 100, top + 22, "kW", 13, wx.DIM)
    ly = top + 22
    if n.has_pv:
        c.text(x + 24, ly, "Solar", 19, wx.TXT, bold=True)
        c.line([(x + 24, ly + 14), (x + 58, ly + 14)], PV_C, width=8, round_cap=False)
    if n.has_load:
        c.text(x + 24, ly + 50, "House", 19, wx.TXT, bold=True)
        if night:
            dashed(c, [(x + 24, ly + 64), (x + 58, ly + 64)], HOUSE_C, width=3, dash=8, gap=5)
        else:
            c.line([(x + 24, ly + 64), (x + 58, ly + 64)], HOUSE_C, width=3)
    if d.yesterday:
        c.text(x + 24, ly + 94, "yesterday", 14, wx.DIM)
        dashed(c, [(x + 100, ly + 89), (x + 140, ly + 89)], GHOST, width=2, dash=6, gap=5)
    if n.has_grid:
        gw = c.text(x + 24, l2c - 8, "Grid", 19, wx.TXT, bold=True)
        c.rect(x + 24 + gw + 12, l2c - 22, 22, 14, wx.mix(GRID_C, wx.CARD, 0.35), r=2)
    if n.has_bat:
        bw = c.text(x + 24, l2c + 22, "Battery", 19, wx.TXT, bold=True)
        c.line([(x + 24 + bw + 12, l2c + 15), (x + 24 + bw + 40, l2c + 15)], BAT_C, width=3)
    for a, b in d.outages:
        c.rect(X(a), top - 6, max(2.0, X(b) - X(a)), bottom + 12 - top, wx.mix(wx.RED, wx.CARD, 0.86))
        c.line([(X(a), top - 6), (X(a), bottom + 6)], wx.RED, width=2, round_cap=False)
    for seg in d.yesterday:         # what to expect for the rest of the day
        dashed(c, [(X(f), Y1(v)) for f, v in seg[::2]], GHOST, width=1.8, dash=7, gap=6)
    for seg in d.pv:
        pts = [(X(f), Y1(v)) for f, v in seg]
        if len(pts) >= 2:
            c.poly([(pts[0][0], mid)] + pts + [(pts[-1][0], mid)], wx.mix(PV_C, wx.CARD, 0.62))
            c.line(pts, PV_C, width=2.5, round_cap=False)
    for seg in d.load:
        if len(seg) >= 2:
            pts = [(X(f), Y1(v)) for f, v in seg]
            if night:
                dashed(c, pts, HOUSE_C, width=2.6, dash=9, gap=5)
            else:
                c.line(pts, HOUSE_C, width=2.2, round_cap=False)
    bw_ = (gx1 - gx0) / 288
    for seg in d.grid:
        for f, v in seg:
            if abs(v) >= EM.IDLE_KW:
                yy = Y2(v)
                c.rect(X(f) - bw_ / 2, min(yy, l2c), bw_ + 0.4, abs(yy - l2c), wx.mix(GRID_C, wx.CARD, 0.35))
    for seg in d.battery:
        if len(seg) >= 2:
            c.line([(X(f), Y2(v)) for f, v in seg], BAT_C, width=2.2, round_cap=False)
    if d.outages:                   # the word on top of the curves
        ax = X(d.outages[-1][0]) + 8
        if ax + c.tw("OUTAGE", 13, True) * 1.3 > gx1:
            c.caps(gx1, top + 10, "outage", 13, wx.RED, anchor="r")
        else:
            c.caps(ax, top + 10, "outage", 13, wx.RED)
    if lower:
        c.text(gx1 + 10, l2c - l2h + 10, "import · charge", 13, wx.DIM)
        c.text(gx1 + 10, l2c + l2h + 2, "export · discharge", 13, wx.DIM)
    c.line([(xn, top - 10), (xn, bottom + 8)], wx.TXT, width=1.5, round_cap=False)
    c.text(xn, y + h - 14, "now", 15, wx.TXT, anchor="ms", bold=True)
    if n.pv is not None:
        c.circle(xn, Y1(n.pv), 5, fill=PV_C)
    if n.load is not None:
        c.circle(xn, Y1(n.load), 5, fill=HOUSE_C)
    # readouts
    lines: list[tuple[str, P.RGB, str, str, P.RGB]] = []
    if n.has_pv:
        lines.append(("Solar", PV_C, kw_txt(n.pv), f"peak {d.peak_pv[0]:.1f} @{d.peak_pv[1]}" if d.peak_pv else "",
                      wx.TXT))
    if n.has_load:
        lines.append(("House", HOUSE_C, kw_txt(n.load),
                      f"peak {d.peak_load[0]:.1f} @{d.peak_load[1]}" if d.peak_load else "", wx.TXT))
    if n.has_grid:
        word = "outage" if n.outage else "" if n.grid is None else \
            "exporting" if n.grid <= -EM.IDLE_KW else "importing" if n.grid >= EM.IDLE_KW else "idle"
        lines.append(("Grid", GRID_C, "0.00" if n.outage else signed(n.grid), word, wx.RED if n.outage else wx.TXT))
    if n.has_bat:
        word = "" if n.bat is None else \
            "charging" if n.bat >= EM.IDLE_KW else "discharging" if n.bat <= -EM.IDLE_KW else "idle"
        if n.soc is not None:
            word = f"{word} · {n.soc:.0f} %" if word else f"{n.soc:.0f} %"
        lines.append(("Battery", BAT_C, signed(n.bat), word, wx.TXT))
    rx = x + w - 330
    for i, (label, col, val, sub, vcol) in enumerate(lines):
        yy = y + 72 + i * 58
        c.circle(rx + 6, yy - 6, 6, fill=col)
        c.text(rx + 22, yy, label, 16, wx.SOFT)
        c.text(x + w - 22, yy, sub, 15, wx.LABEL, anchor="rs")
        _number(c, rx + 22, yy + 32, val, "kW", 30, 280, vcol, ur=0.5)


# ---------------------------------------------------------------- page
def _strip(m: EM.Model) -> str:
    n, d = m.now, m.today
    if m.state:
        return ""
    out = []
    if n.pv is not None:
        out.append(f"PV {kw_txt(n.pv)} kW")
    if n.load is not None:
        out.append(f"LOAD {kw_txt(n.load)} kW")
    if n.outage:
        out.append("GRID OUTAGE")
    elif n.grid is not None:
        way = " EXPORT" if n.grid <= -EM.IDLE_KW else " IMPORT" if n.grid >= EM.IDLE_KW else ""
        out.append(f"GRID {signed(n.grid).replace('−', '-')} kW{way}")
    if n.bat is not None or n.soc is not None:
        bat = f"BAT {signed(n.bat).replace('−', '-')} kW" if n.bat is not None else "BAT"
        out.append(bat + (f" {n.soc:.0f}%" if n.soc is not None else ""))
    today = [f"{name} {kwh_txt(v)}" for name, v in (("PV", d.pv), ("LOAD", d.load)) if v is not None]
    if today:
        out.append(f"TODAY {' '.join(today)} kWh")
    return "   ".join(out)


def _alarms(m: EM.Model) -> list[tuple[str, str]]:
    n = m.now
    out = []
    if n.outage and n.grid_level in ("warn", "crit"):
        out.append((n.grid_level, "Grid outage"))
    if n.bat_level in ("warn", "crit"):
        word = "low" if n.bat_level == "warn" else "critical"
        out.append((n.bat_level, f"Battery {word}" + (f" {n.soc:.0f}%" if n.soc is not None else "")))
    return out


def _flow_level(m: EM.Model) -> str:
    if m.state:
        return "unknown"
    n = m.now
    return P.worst([n.bat_level, n.grid_level] + (["warn"] if n.outage else []))


def _ago(age: int) -> str:
    if age < 10:
        return "updated just now"
    return f"{age} s ago" if age < 120 else f"{age // 60} min ago" if age < 7200 else f"{age // 3600} h ago"


class EnergyScene(P.PageScene):
    """``graphics: {scene: energy, source, title, px_per_kw, ...}`` (``core/energyopts.py``)."""

    def __init__(self, w: int, h: int, *, title: str = "", tz: str = "UTC", hour_format: str = "24h",
                 px_per_kw: Any = "auto", source: str = "", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.tz, self.hour_format, self.px_per_kw, self.source = title, tz, hour_format, px_per_kw, source

    def model(self, view: Any, t: float) -> EM.Model:
        return EM.read(view, t, source=self.source, tz=self.tz, hour_format=self.hour_format)

    def draw(self, c: wx.C, m: EM.Model) -> None:
        info = "  ·  ".join(p for p in (f"source {m.source}" if m.source else "", m.kind,
                                          "" if m.age is None or m.state else _ago(m.age)) if p)
        P.header(c, self.title or "Energy", f"{m.clock} {m.ampm}".rstrip(), m.weekday, m.date,
                 live=not m.state, live_word=m.state, info=info, strip=_strip(m), alarms=_alarms(m),
                 quiet="alarms unknown" if m.state else "no alarms")
        counters = not m.today.empty
        fw = 1216 if counters else 1856
        level = _flow_level(m)
        P.card(c, 32, 124, fw, 592, "Power flow · now", level=level)
        if m.state:
            _state_message(c, 32, 124, fw, 592, m.state, m.reason, 1.0)
        else:
            k = flow(c, 32, 124, fw, 592, m, EM.scale(m, self.px_per_kw))
            if EM.flows(m.now):
                c.caps(32 + fw - 20, 156, f"ribbon width = power · {k:.3g} px per kW", 13, wx.DIM, anchor="r",
                   bold=False)
        if counters:
            today_card(c, 1264, 124, 624, 592, m.today)
        day_card(c, 32, 732, 1856, 308, m, night=self.night)
        if m.state:
            foot = f"SOURCE NOT CURRENT  ·  {m.reason}  ·  the curve shows what was recorded before"
        else:
            foot = ("SOURCE OK  ·  grid + = import, battery + = charging  ·  pair flows and the house's sources are "
                    "computed from the power values")
            if counters:
                foot += "  ·  shares from today's energy counters"
        P.footer(c, foot)


# ---------------------------------------------------------------- the box
def _tiles(c: wx.C, rw: float, rh: float, top: float, m: EM.Model) -> None:
    """A small box: the current values in large figures, no diagram."""
    n = m.now
    cells = []
    if n.has_pv:
        cells.append(("Solar", kw_txt(n.pv), "kW", PV_C))
    if n.has_load:
        cells.append(("House", kw_txt(n.load), "kW", HOUSE_C))
    if n.has_grid:
        word = "Grid" if n.grid is None or abs(n.grid) < EM.IDLE_KW else "Export" if n.grid < 0 else "Import"
        cells.append(("Grid", "OUTAGE", "", wx.RED) if n.outage else (word, kw_txt(n.grid), "kW", GRID_C))
    if n.has_bat:
        col = {"warn": wx.AMBER, "crit": wx.RED}.get(n.bat_level, BAT_C)
        word = {"warn": "Battery low", "crit": "Battery crit"}.get(n.bat_level, "Battery")
        cells.append((word, f"{n.soc:.0f}", "%", col) if n.soc is not None else (word, kw_txt(n.bat), "kW", col))
    if not cells:
        return
    cols = 2 if len(cells) > 1 else 1
    rows = (len(cells) + cols - 1) // cols
    cw, ch = (rw - 32) / cols, (rh - top - 14) / rows
    lab = max(15.0, min(34.0, ch * 0.2))
    for i, (label, val, unit, col) in enumerate(cells):
        x, y = 16 + (i % cols) * cw, top + (i // cols) * ch
        c.rect(x + 8, y + 10, 6, ch - 20, col, r=3)
        wide = sum(c.tw(ch, lab, True) + 0.14 * lab for ch in label.upper())
        c.caps(x + 26, y + 10 + lab, label, lab * min(1.0, (cw - 36) / max(1.0, wide)))
        size = min(110.0, ch - lab - 26)
        _number(c, x + 26, y + ch - 12, val, unit, size, cw - 40, wx.RED if val == "OUTAGE" else wx.TXT)


def box_picture(m: EM.Model, w: int, h: int, px_per_kw: Any = "auto") -> Image.Image:
    """The picture of an ``energy.flow`` box of ``w`` x ``h`` pixels. The design is 960 x 540; below half that size
    the diagram gives way to four large figures."""
    w, h = max(1, w), max(1, h)
    small = min(w / 960, h / 480) < 0.5
    scale = max(0.3, min(w / 480, h / 270) * 0.8) if small else min(w / 960, h / 540 if h / w > 0.45 else h / 480)
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    P.card(c, 4, 4, rw - 8, rh - 8, level=_flow_level(m))
    top = 58.0
    used = 24.0 + sum(c.tw(ch, 13) + 1.82 for ch in m.clock) + 20      # the clock, drawn last with its note
    title = "Energy  ·  power flow"
    if sum(c.tw(ch, 17, True) + 2.4 for ch in title.upper()) > rw - used - 24:
        title = "Energy"
    c.caps(24, 38, title, 17, wx.SOFT)
    note = m.clock

    def head() -> Image.Image:
        c.caps(rw - 24, 38, note, 13, wx.DIM, anchor="r", bold=False)
        return c.done(w, h)

    if m.state:
        s = min(1.0, rw / 640, (rh - top) / 260)
        _state_message(c, 4, top, rw - 8, rh - top, m.state, m.reason, max(0.55, s))
        return head()
    if small:
        _tiles(c, rw, rh, top - 6, m)
        return head()
    d = m.today
    cells = [(name, value, unit) for name, value, unit in (
        ("Solar", d.pv, "kWh"), ("House", d.load, "kWh"), ("Exported", d.exp, "kWh"), ("Own power", d.sufficiency, "%"))
        if value is not None]
    strip = 62.0 if cells and rh >= 520 else 0.0
    area_h = rh - 44 - strip - 8
    s = 0.72 * min(1.0, area_h / 426) if area_h < 426 else min(0.72 * area_h / 426, 0.72 * rw / 960, 1.0)
    s = min(s, 0.72 * rw / 960 if rw < 960 else 1.0)
    fh = min(area_h, 426 * s / 0.72 * 1.1)
    k = flow(c, 8, 44 + (area_h - fh) / 2, rw - 16, fh, m, EM.scale(m, px_per_kw), s)
    if rw - used - 24 > 420 and EM.flows(m.now):
        note = f"{m.clock}  ·  {k * s:.0f} px per kW" if k * s >= 1 else m.clock
    if strip:
        yy = rh - strip
        c.line([(24, yy), (rw - 24, yy)], wx.CARD_EDGE, width=1, round_cap=False)
        cx = 28 + c.caps(28, yy + 36, "Today", 14, wx.SOFT) + 40
        for name, value, unit in cells:
            text = f"{value:.0f}" if unit == "%" else kwh_txt(value)
            need = sum(c.tw(ch, 13, True) + 1.82 for ch in name.upper()) + 10 + c.tw(text, 30) + c.tw(unit, 16) + 4
            if cx + need > rw - 20:
                break
            lw = c.caps(cx, yy + 36, name, 13)
            cx += lw + 10 + c.value(cx + lw + 10, yy + 40, text, unit, 30, fill=wx.TXT, usize=16) + 34
    return head()
