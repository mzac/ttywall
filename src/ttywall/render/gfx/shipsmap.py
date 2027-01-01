"""The ground of the ships chart (#789): sea, land, coast and harbour structures from the marine profile of the
``osmmap`` extract, or the bundled Natural Earth lines; place names, range rings, scale bar and north arrow. Nothing
here marks the observer unless the page asks for it. Pillow only."""
from __future__ import annotations

import math
from typing import Any

from ttywall.render.gfx import osmmap
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.geo import Proj
from ttywall.render.gfx.map import world

SEA, LAND, COAST = (12, 21, 36), (48, 57, 72), (112, 126, 150)
QUAY, RING, FERRY = (66, 76, 94), (28, 40, 60), (58, 78, 108)
NAME = (104, 118, 142)                          # a place name, on land or water
Box = tuple[float, float, float, float]


def reach_for(range_km: float, aspect: float) -> float:
    """The radius (km) of the extract that covers a chart of this half height, with room for the rounded centre."""
    need = range_km * max(1.0, aspect) * 1.15 + 3.5
    return next((r for r in (8.0, 20.0, 50.0) if need <= r), 130.0 if need <= 135 else 195.0)


def _hit(a: Box, boxes: list[Box]) -> bool:
    return any(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3] for b in boxes)


def _ground(c: wx.C, area: Any, la0: float, lo0: float, range_km: float, half_w_km: float, px) -> None:
    """The extract around the chart centre ``(la0, lo0)``; ``px(east_km, north_km)`` from that centre to the chart."""
    store = area.store
    oe, on = (v * 1000.0 for v in area.frame.fwd(la0, lo0))
    hx, hy = half_w_km * 1000.0 * 1.05, range_km * 1000.0 * 1.05
    box = (oe - hx, on - hy, oe + hx, on + hy)
    lod = osmmap.lod_for(range_km, 420)

    def pts(xs, ys):
        return [px((x - oe) / 1000.0, (y - on) / 1000.0) for x, y in zip(xs, ys)]

    def rings(layer):
        return [(xs, ys) for xs, ys in osmmap._rings(store, layer, lod, *box) if len(xs) >= 4]

    def lines(layer):
        return [(xs, ys) for xs, ys in osmmap.assemble(store.lines(layer, lod, *box)) if len(xs) >= 2]

    fits = 0 < store.sea_half and all(abs(v) <= store.sea_half for v in box)
    sea = rings("sea") if fits else []
    isle = rings("isle") if fits or not store.sea_half else []     # no closed sea: islands stand on their own
    water, holes, coast = rings("water"), rings("hole"), lines("coast")
    # with no closed sea the ground is: water around islands; land around lakes; water when there is no coast at all
    ground = LAND if sea or (not isle and not coast and water) else SEA
    c.rect(c.ox, c.oy, c.size[0], c.size[1], ground)
    for layer, col in ((sea, SEA), (isle, LAND), (water, SEA), (holes, LAND)):
        for xs, ys in sorted(layer, key=lambda r: -abs(osmmap.ring_area(list(zip(*r))))):
            c.poly(pts(xs, ys), col)
    mpp = range_km * 1000.0 / 420                    # metres per reference unit
    for layer, metres in (("river", 60.0), ("canal", 25.0)):
        for xs, ys in lines(layer):
            c.line(pts(xs, ys), SEA, width=max(3.0, metres / mpp), round_cap=False)
    for xs, ys in coast:
        c.line(pts(xs, ys), COAST, width=1.5, round_cap=False)
    for xs, ys in water:
        p = pts(xs, ys)
        c.line(p, COAST, width=1.2, round_cap=False)
    for xs, ys in rings("dock"):
        c.poly(pts(xs, ys), SEA, outline=COAST, width=1.2)
    for xs, ys in rings("marina"):
        c.line(pts(xs, ys), QUAY, width=1.5, round_cap=False)
    for xs, ys in lines("ferry"):
        _dashed(c, pts(xs, ys), FERRY)
    for layer, metres in (("pier", 13.0), ("breakwater", 26.0)):
        for xs, ys in lines(layer):
            p = pts(xs, ys)
            if len(p) >= 4 and xs[0] == xs[-1] and ys[0] == ys[-1]:
                c.poly(p, QUAY, outline=COAST, width=1.2)
            else:
                c.line(p, COAST, width=max(2.0, metres / mpp), round_cap=False)


def _dashed(c: wx.C, pts, col) -> None:
    from ttywall.render.gfx.pagekit import dashed

    dashed(c, pts, col, 1.2, 8, 8)


def _names(c: wx.C, area: Any, la0: float, lo0: float, px, rect: Box, taken: list[Box]) -> None:
    oe, on = (v * 1000.0 for v in area.frame.fwd(la0, lo0))
    rank = {"city": 0, "town": 1, "harbour": 2, "suburb": 3, "village": 4, "hamlet": 5}
    shown = 0
    for kind, name, e, n in sorted(area.store.places, key=lambda p: (rank.get(p[0], 9), p[1])):
        x, y = px((e - oe) / 1000.0, (n - on) / 1000.0)
        size, col = (19, wx.LABEL) if kind in ("city", "town") else (13, NAME)
        w = sum(c.tw(ch, size) + 0.18 * size for ch in name.upper())
        box = (x - w / 2 - 8, y - size - 4, x + w / 2 + 8, y + 6)
        if box[0] < rect[0] or box[2] > rect[2] or box[1] < rect[1] or box[3] > rect[3] or _hit(box, taken):
            continue
        c.caps(x, y, name, size, col, track=0.18, anchor="m", bold=False)
        taken.append(box)
        shown += 1
        if shown >= 14:
            break


def draw_base(c: wx.C, *, rect: Box, range_km: float, range_value: float, unit: str, offset: tuple[float, float],
              mode: str, area: Any, home: tuple[float, float] | None, rings: bool, observer: bool,
              plate: str, ring_labels: bool = True) -> list[Box]:
    """Everything under the ships on the canvas ``c`` (which covers ``rect`` = x, y, w, h). Returns the boxes a ship
    label must not cover."""
    x, y, w, h = rect
    cx, cy = x + w / 2, y + h / 2
    ppk = h / 2 / range_km

    def px(e: float, n: float) -> tuple[float, float]:
        return cx + e * ppk, cy - n * ppk

    taken: list[Box] = []
    c.rect(x, y, w, h, SEA)
    centre = None if home is None or mode == "none" else Proj(*home).inv(*offset)
    ready = centre is not None and mode == "detailed" and area is not None and area.store is not None
    if ready:
        _ground(c, area, *centre, range_km, range_km * w / h, px)
    elif centre is not None:                         # coarse, or the extract is not there yet: bundled lines
        proj = Proj(*centre)
        reach = range_km * max(1.0, w / h) * 1.2
        for layer, col in (("rivers", QUAY), ("lakes", COAST), ("coast", COAST)):
            for line in world().lines(layer, proj, reach):
                c.line([px(e, n) for e, n in line], col, width=1.5, round_cap=False)

    # ---- range rings round the chart centre (never round the observer)
    if rings:
        for k in range(1, 12):
            r = range_km * k / 4 * ppk
            if r > math.hypot(w / 2, h / 2):
                break
            c.circle(cx, cy, r, outline=RING, width=1.2)
            if k <= 3 and ring_labels:
                lx, ly = wx.pol(cx, cy, r, 196)
                label = f"{range_value * k / 4:g} {unit}"
                c.text(lx, ly + 5, label, 13, wx.DIM, anchor="ms")
                half = c.tw(label, 13) / 2 + 4
                taken.append((lx - half, ly - 9, lx + half, ly + 9))
        c.line([(cx - 8, cy), (cx + 8, cy)], QUAY, width=1.5, round_cap=False)
        c.line([(cx, cy - 8), (cx, cy + 8)], QUAY, width=1.5, round_cap=False)
    # ---- title plate, north arrow, scale bar: ship labels and names keep clear of them
    if plate:
        pw = sum(c.tw(ch, 13, True) + 0.14 * 13 for ch in plate.upper()) + 28
        c.rect(x + 12, y + 12, pw, 30, wx.BG, r=9)
        c.caps(x + 26, y + 32, plate, 13, wx.SOFT)
        taken.append((x + 12, y + 12, x + 12 + pw, y + 42))
    nx, ny = x + w - 40, y + 50
    c.circle(nx, ny, 26, fill=wx.BG)
    c.poly([(nx, ny - 18), (nx - 8, ny + 4), (nx, ny), (nx + 8, ny + 4)], wx.SOFT)
    c.text(nx, ny + 21, "N", 13, wx.TXT, anchor="ms", bold=True)
    taken.append((nx - 28, ny - 28, nx + 28, ny + 28))
    bar = range_value / 2
    blen = h / 4
    bx, by = x + 22, y + h - 26
    c.rect(bx - 10, by - 34, blen + 52, 46, wx.BG, r=8)
    c.rect(bx, by - 2, blen, 5, wx.SOFT)
    c.rect(bx + blen / 2, by - 1, blen / 2 - 1, 3, wx.BG)
    for part, label in ((0.0, "0"), (0.5, f"{bar / 2:g}"), (1.0, f"{bar:g} {unit}")):
        c.text(bx + blen * part, by - 13, label, 13, wx.SOFT, anchor="ls" if not part else "ms")
    taken.append((bx - 10, by - 34, bx + blen + 42, by + 12))

    if observer:
        ox, oy = px(-offset[0], -offset[1])
        c.circle(ox, oy, 7, fill=wx.BG, outline=wx.TXT, width=2)
        c.circle(ox, oy, 2.5, fill=wx.TXT)
        taken.append((ox - 10, oy - 10, ox + 10, oy + 10))
    if ready:
        _names(c, area, *centre, px, (x, y, x + w, y + h), taken)
    if mode != "none" and home is None:
        note = "no map: the source has no observer position"
    elif mode == "detailed" and not ready:
        note = "the map extract could not be built" if area is not None and area.state == "failed" \
            else "the detailed map is being fetched"
    else:
        note = ""
    if note:
        c.text(x + w - 16, y + h - 16, note, 13, wx.LABEL, anchor="rs")
    return taken
