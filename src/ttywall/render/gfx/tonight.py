"""The Tonight page (#800): the graphics page ``graphics: {scene: tonight}``, and the picture of the ``sky.tonight``
box. Time to darkness and the Moon, the night chart (twilight steps, the Moon, the brightest planet and up to five
targets), the sky conditions on the same time axis, and the targets. All values come from ``render/tonightmodel.py``.
``altitude_picture`` is the same chart as the ``sky.altitude`` box; ``planets_picture`` the ``sky.planets`` box, on the
same axis and twilight steps. Pillow only, no I/O."""
from __future__ import annotations

from typing import Any, Callable, Hashable, Iterable, Mapping, Sequence

from PIL import Image

from ttywall.render import tonightmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

SERIES = (P.CYAN, (72, 206, 190), (176, 148, 255), (240, 150, 200), (150, 215, 255),
          (178, 222, 110))     # pinned targets (the sixth: the altitude box with ``max: 6``)
PLANET_C = (255, 206, 110)
MOON_C = (200, 206, 220)
BANDS = ((46, 58, 82), (36, 46, 68), (27, 35, 53), (19, 25, 39), (9, 12, 18))          # day .. night
# the red night look takes the colours away: every curve has a line of its own too (dash, gap)
DASHES: tuple = (None, (18, 7), (3, 5), (10, 5), (28, 8))
PLANET_DASH = (4, 12)
MOON_DASH = (7, 6)
CELL_BAD, CELL_GOOD = (27, 33, 45), (58, 128, 186)
ROW_BG = (22, 28, 38)
OLD_BAR = (62, 70, 88)
Rect = tuple[int, int, int, int]
Box = tuple[float, float, float, float]
FOOT = ("Sun, Moon, planets and target altitudes computed locally from the clock and your position (never shown)  ·  "
        "the sky forecast is from a model: a guide, not a promise")


def _hits(b: Box, others: Sequence[Box]) -> bool:
    return any(b[0] < o[2] and b[2] > o[0] and b[1] < o[3] and b[3] > o[1] for o in others)


def _fitted(c: wx.C, s: str, size: float, room: float, bold: bool = False) -> tuple[str, float]:
    width = c.tw(s, size, bold)
    if width > room:
        size = max(size * 0.5, size * room / width)
    return P.fit(c, s, size, room, bold), size


def _x(t: float, t0: float, t1: float, x0: float, x1: float) -> float:
    return x0 + (t - t0) / max(1.0, t1 - t0) * (x1 - x0)


def series_colour(s: Any) -> tuple:
    return MOON_C if s.kind == "moon" else PLANET_C if s.kind == "planet" else SERIES[s.colour % len(SERIES)]


def series_dash(s: Any, night: bool) -> tuple | None:
    if s.kind == "moon":
        return MOON_DASH
    if not night:
        return None
    return PLANET_DASH if s.kind == "planet" else DASHES[s.colour % len(DASHES)]


def _stroke(c: wx.C, pts: list, col: tuple, width: float, dash: tuple | None) -> None:
    if len(pts) < 2:
        return
    if dash:
        P.dashed(c, pts, col, width, *dash)
    else:
        c.line(pts, col, width=width)


def bands(c: wx.C, m: M.Model, x0: float, x1: float, y: float, h: float) -> None:
    c.rect(x0, y, x1 - x0, h, BANDS[0] if not m.levels else BANDS[m.levels[0][2]])
    for a, b, level in m.levels:
        xa, xb = _x(a, m.t0, m.t1, x0, x1), _x(b, m.t0, m.t1, x0, x1)
        c.rect(xa, y, min(x1, xb + 1) - xa, h, BANDS[level])


def chart(c: wx.C, m: M.Model, x0: float, x1: float, top: float, bot: float, night: bool) -> list[tuple[str, Box]]:
    """The curves over the night in the plot rectangle. Returns the boxes of the curve labels (none lies over
    another): each is at its curve's highest point, moved along the curve when that place is taken."""
    bands(c, m, x0, x1, top, bot - top)

    def y_of(alt: float) -> float:
        return bot - max(0.0, min(90.0, alt)) / 90 * (bot - top)

    for alt in (30, 60):
        if abs(alt - m.min_alt) > 1:
            c.line([(x0, y_of(alt)), (x1, y_of(alt))], (38, 47, 64), width=1, round_cap=False)
    P.dashed(c, [(x0, y_of(m.min_alt)), (x1, y_of(m.min_alt))], (120, 132, 152), 1.5, 5, 6)

    lines: list[tuple[Any, list[list[tuple[float, float]]]]] = []
    for s in m.series:
        runs: list[list[tuple[float, float]]] = []
        bright: list[list[tuple[float, float]]] = []
        run: list[tuple[float, float]] = []
        lit: list[tuple[float, float]] = []
        x = x0
        while x <= x1 + 0.01:
            t = m.t0 + (x - x0) / (x1 - x0) * (m.t1 - m.t0)
            alt = s.at(t)
            if alt is not None and alt >= 0:
                run.append((x, y_of(alt)))
            else:
                runs.append(run)
                run = []
            if alt is not None and alt >= m.min_alt and any(a <= t <= b for a, b in m.dark):
                lit.append((x, y_of(alt)))
            else:
                bright.append(lit)
                lit = []
            x += 3
        runs.append(run)
        bright.append(lit)
        col, dash = series_colour(s), series_dash(s, night)
        if s.kind == "moon":
            for r in runs:
                _stroke(c, r, col, 2.5, dash)
        else:
            for r in runs:
                _stroke(c, r, wx.mix(col, BANDS[4], 0.55), 2, dash)
            for r in bright:
                _stroke(c, r, col, 4.5, dash)
        lines.append((s, [r for r in runs if len(r) > 1]))

    now_x = _x(m.now, m.t0, m.t1, x0, x1)
    taken: list[Box] = []
    for a, b, level in m.levels:            # words for the sky's steps at the foot of the plot
        word = "day" if level == 0 else "astronomical dark" if level == 4 else ""
        if not word:
            continue
        xa, xb = _x(a, m.t0, m.t1, x0, x1), _x(b, m.t0, m.t1, x0, x1)
        width = c.tw(word.upper(), 11) * 1.3
        if xb - xa > width + 8:
            centre = (xa + xb) / 2
            c.caps(centre, bot - 10, word, 11, (150, 162, 184) if level == 0 else (96, 108, 130), anchor="m",
                   bold=False)
            taken.append((centre - width / 2 - 4, bot - 23, centre + width / 2 + 4, bot))
    if x0 <= now_x <= x1:
        c.line([(now_x, top - 6), (now_x, bot)], wx.TXT, width=2, round_cap=False)
        right = now_x + 8 + c.tw("now", 15, True) <= x1
        nx = now_x + 8 if right else now_x - 8
        c.text(nx, top + 16, "now", 15, wx.TXT, anchor="ls" if right else "rs", bold=True)
        w = c.tw("now", 15, True)
        taken.append((nx - 2 if right else nx - w - 2, top, nx + w + 2 if right else nx + 2, top + 22))
    labels: list[tuple[str, Box]] = []
    curves = [p for _, rs in lines for r in rs for p in r]
    for s, runs in sorted(lines, key=lambda x: (x[0].kind != "target", x[0].colour)):
        pts = [p for r in runs for p in r]
        if not pts:
            continue
        width = c.tw(s.id, 17) + 6
        peak = min(range(len(pts)), key=lambda i: pts[i][1])
        if s.kind == "moon":
            peak = len(pts) // 3
        spots = sorted(range(len(pts)), key=lambda i: abs(pts[i][0] - pts[peak][0]))
        own = set(pts)
        found = None
        # first clear of every curve (near the peak), then only of the other labels
        for clear in (True, False):
            for i in spots:
                px, py = pts[i]
                if clear and abs(px - pts[peak][0]) > 90:
                    break
                for base in (py - 9, py + 24, py - 30):
                    left = min(max(px - width / 2, x0 + 2), x1 - width - 2)
                    box = (left, base - 16, left + width, base + 5)
                    if box[1] < top + 1 or box[3] > bot - 1 or _hits(box, taken):
                        continue
                    if clear and any(box[0] < qx < box[2] and box[1] < qy < box[3] for qx, qy in curves
                                     if (qx, qy) not in own):
                        continue
                    found = (left + width / 2, base, box)
                    break
                if found:
                    break
            if found:
                break
        if found:
            at = m.t0 + (found[0] - x0) / (x1 - x0) * (m.t1 - m.t0)
            under = next((BANDS[lv] for a, b, lv in m.levels if a <= at < b), BANDS[4])
            c.halo_text(found[0], found[1], s.id, 17, series_colour(s), under, anchor="ms")
            taken.append(found[2])
            labels.append((s.id, found[2]))
    c.rect(x0, top, x1 - x0, bot - top, None, outline=wx.CARD_EDGE, width=1)
    return labels


def _moon(c: wx.C, m: M.Model, cx: float, cy: float, r: float) -> None:
    assert m.moon is not None
    wx.moon(c, cx, cy, r, m.moon.lit / 100, m.moon.waxing)


def _cell_colour(q: float) -> tuple:
    return wx.mix(CELL_BAD, CELL_GOOD, q)


def cond_cell(c: wx.C, cell: M.Cell, x: float, y: float, w: float, h: float, size: float = 17,
              small: float = 13, floor: float | None = None) -> None:
    """One hour of one condition: brighter = better, amber past the limit, an outline and "?" when unknown. The text
    is left out when it does not fit even at ``small``; with ``floor`` it first shrinks to that size."""
    fill, edge, ink = _cell_colour(cell.q or 0.0), None, wx.TXT if (cell.q or 0) > 0.45 else wx.SOFT
    if cell.warn:
        fill, edge, ink = wx.mix(wx.AMBER, wx.CARD, 0.78), wx.mix(wx.AMBER, wx.CARD, 0.2), wx.AMBER
    elif cell.q is None:
        fill, ink = wx.CARD, wx.LABEL
        edge = wx.CARD_EDGE
    c.rect(x, y, w, h, fill, r=min(7, h / 3), outline=edge, width=1.5)
    size = size if c.tw(cell.text, size, cell.warn) <= w - 2 else small
    if floor is not None and (width := c.tw(cell.text, size, cell.warn)) > w - 2:
        size = max(floor, size * (w - 2) / width)
    if c.tw(cell.text, size, cell.warn) <= w:
        c.text(x + w / 2, y + h / 2, cell.text, size, ink, anchor="mm", bold=cell.warn)


def _swatch(c: wx.C, x: float, y: float, h: float, s_colour: tuple, dash: tuple | None, night: bool) -> None:
    """The mark of a table row that is drawn on the chart: a bar of the curve's colour; in the night look a piece of
    its line."""
    if not night:
        c.rect(x, y, 5, h, s_colour, r=2)
    else:
        _stroke(c, [(x - 10, y + h / 2), (x + 8, y + h / 2)], s_colour, 4, dash)


class TonightScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "", server_tz: str = "UTC",
                 hour_format: str = "24h", pinned: Sequence[str] = (), conditions: str = "", satellites: str = "",
                 space: str = "", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.tz, self.server_tz, self.hour_format = title, tz, server_tz, hour_format
        self.pinned = tuple(pinned)
        self.named = tuple(k for k, v in (("conditions", conditions), ("satellites", satellites), ("space", space)) if v)
        self._companions: dict[str, Any] = {}
        self.labels: list[tuple[str, Box]] = []      # of the chart, as last drawn

    def set_companions(self, views: Mapping[str, Any]) -> None:
        self._companions = dict(views)
        self._model_key = None

    def model(self, view: Any, t: float) -> Hashable:
        m = M.build(view, t, companions=self._companions, named=self.named, tz=self.tz, server_tz=self.server_tz,
                    hour_format=self.hour_format, pinned=self.pinned)
        return m, self.night          # the night look draws other lines, so it is part of what the picture shows

    def parts(self, model: Any) -> list[tuple[str, Rect, Hashable, Callable[[wx.C], None]]]:
        m = model[0]
        out: list[tuple[str, Rect, Hashable, Callable[[wx.C], None]]] = [
            ("header", (0, 0, 1920, 116), (m.clock, m.weekday, m.date, m.live, m.state_word, m.info, m.strip,
                                             m.alarms, bool(m.reason)),
             lambda c: self._header(c, m)),
            ("footer", (0, 1048, 1920, 24), (), lambda c: P.footer(c, FOOT))]
        if m.reason:
            r = (32, 124, 1856, 916)
            return out + [("notice", r, m.reason, lambda c: self._notice(c, r, m.reason))]
        full = "conditions" in self.named
        hero = (32, 124, 588, 330 if full else 500)
        right = (636, 124, 1252, 500)
        chart_key = (m.now, m.t0, m.t1, m.levels, m.dark, m.series, m.events, m.ticks, m.min_alt, m.tz, self.night)
        hero_key = (m.head, m.big, m.line, m.sub, m.moon, m.live, None if full else m.events)
        out += [("hero", hero, hero_key, lambda c: self._hero(c, hero, m, not full)),
                ("chart", right, chart_key, lambda c: self._chart(c, right, m))]
        table_key = (m.rows, m.min_alt, bool(m.dark), self.night)
        if full:
            table, lower = (32, 470, 588, 570), (636, 640, 1252, 400)
            out += [("targets", table, table_key, lambda c: self._targets(c, table, m)),
                    ("conditions", lower, (m.cond, m.now, m.t0, m.t1, m.ticks),
                     lambda c: self._conditions(c, lower, m))]
        else:
            wide = (32, 640, 1856, 400)
            out.append(("targets", wide, table_key, lambda c: self._wide_targets(c, wide, m)))
        return out

    def _header(self, c: wx.C, m: M.Model) -> None:
        P.header(c, self.title or "Tonight", m.clock, m.weekday, m.date, live=m.live, live_word=m.state_word,
                 info=m.info, strip=m.strip, alarms=m.alarms, quiet="alarms unknown" if m.reason else "")

    def _notice(self, c: wx.C, r: Rect, reason: str) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, level="unknown")
        P.sev_glyph(c, x + w / 2, y + h / 2 - 90, 72, "unknown")
        c.text(x + w / 2, y + h / 2 + 10, "No sky data", 44, wx.TXT, anchor="ms", bold=True)
        c.text(x + w / 2, y + h / 2 + 58, P.fit(c, reason[:1].upper() + reason[1:], 26, w - 60), 26, wx.LABEL,
               anchor="ms")

    def _hero(self, c: wx.C, r: Rect, m: M.Model, tall: bool) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, m.head, level="ok" if m.live else "unknown")
        big, size = _fitted(c, m.big, 104, 388)
        c.text(x + 22, y + 150, big, size, wx.TXT)
        c.text(x + 24, y + 196, P.fit(c, m.line, 28, 380), 28, wx.SOFT)
        c.text(x + 24, y + 232, P.fit(c, m.sub, 20, 380), 20, wx.LABEL)
        moon = m.moon
        if moon is None:
            return
        mx, my = x + w - 96, y + 112
        _moon(c, m, mx, my, 62)
        c.text(mx, my + 94, f"{moon.lit}% lit", 24, wx.TXT, anchor="ms")
        name, ns = _fitted(c, moon.name.lower(), 17, 160)
        c.text(mx, my + 120, name, ns, wx.LABEL, anchor="ms")
        c.rect(x + 22, y + 254, w - 44, 1, wx.CARD_EDGE)
        c.caps(x + 24, y + 284, "Moon-free dark", 14)
        c.text(x + 24, y + 316, moon.free, 28, wx.TXT)
        used = c.tw(moon.free, 28) + 12
        c.text(x + 24 + used, y + 316, P.fit(c, moon.free_note, 20, 400 - used), 20, wx.LABEL)
        if moon.event:
            c.caps(x + w - 24, y + 284, f"Moon {moon.event}", 14, anchor="r")
            c.text(x + w - 24, y + 316, moon.event_text, 28, wx.TXT, anchor="rs")
        if not tall:
            return
        c.rect(x + 22, y + 338, w - 44, 1, wx.CARD_EDGE)
        words = {"sunset": "Sunset", "astro_end": "Astronomical dark", "astro_start": "Dawn begins",
                 "sunrise": "Sunrise", "nautical_end": "Nautical dark", "nautical_start": "Nautical dawn"}
        shown = [(words[k], text) for k, _t, text in m.events if k in words]
        step = min(36, 136 / max(1, len(shown)))
        for i, (word, text) in enumerate(shown):
            yy = y + 368 + i * step
            c.text(x + 24, yy, word, 19, wx.LABEL)
            c.text(x + w - 24, yy, text, 19, wx.SOFT, anchor="rs")

    def _chart(self, c: wx.C, r: Rect, m: M.Model) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, "The night", f"altitude over the night  ·  twilight steps  ·  times {m.tz}")
        x0, x1 = x + 168, x + w - 30
        top, bot = y + 62, y + h - 56
        self.labels = chart(c, m, x0, x1, top, bot, self.night)
        for alt in (0, 30, 60, 90):
            yy = bot - alt / 90 * (bot - top)
            c.text(x0 - 12, yy, f"{alt}°", 15, wx.LABEL, anchor="rm")
        c.caps(x + 22, bot - m.min_alt / 90 * (bot - top) - 18, "your limit", 11, wx.DIM)
        for t, text in m.ticks:
            xx = _x(t, m.t0, m.t1, x0, x1)
            c.line([(xx, bot), (xx, bot + 6)], wx.LABEL, width=1.5, round_cap=False)
            c.text(xx, bot + 26, text, 16, wx.LABEL, anchor="ms")
        words = {"sunset": "sunset", "astro_end": "dark", "astro_start": "dawn", "sunrise": "sunrise"}
        if m.dark_kind == "nautical":
            words.update(nautical_end="dark", nautical_start="dawn")
        last = 0.0
        for key, t, text in sorted(m.events, key=lambda e: e[1]):
            if key not in words:
                continue
            label = f"{words[key]} {text}"
            half = c.tw(label, 13) / 2
            xx = min(max(_x(t, m.t0, m.t1, x0, x1), x0 + half), x1 - half)
            if xx - half > last + 8:
                c.text(xx, bot + 46, label, 13, wx.DIM, anchor="ms")
                last = xx + half

    # ---- targets
    def _mark(self, c: wx.C, m: M.Model, row: M.Row, x: float, y: float) -> None:
        if not row.drawn:
            return
        s = next((s for s in m.series if s.id == row.id and s.kind == row.kind), None)
        if s is not None:
            _swatch(c, x, y, 26, series_colour(s), series_dash(s, self.night), self.night)

    @staticmethod
    def _pick(rows: Sequence[M.Row], room: int) -> list[M.Row]:
        """The rows on the chart first, then the soonest; shown by best time."""
        keep = sorted(rows, key=lambda r: (not r.drawn, r.best))[:room]
        return sorted(keep, key=lambda r: r.best)

    @staticmethod
    def _sub(c: wx.C, row: M.Row, room: float) -> str:
        text = f"{row.name}  ·  {row.const}" if row.const else row.name
        if c.tw(text, 14) > room:
            text = row.name
        return P.fit(c, text, 14, room)

    def _empty(self, c: wx.C, m: M.Model, x: float, y: float) -> None:
        text = "There is no darkness tonight." if not m.dark else "Nothing on your list gets high enough while it is dark."
        c.text(x, y, text, 19, wx.LABEL)

    def _targets(self, c: wx.C, r: Rect, m: M.Model) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, "Targets tonight", f"dark and above {m.min_alt:.0f}°")
        hy = y + 66
        cols = dict(best=x + 368, alt=x + 428, hrs=x + 500, moon=x + w - 22)
        for k, lab in (("best", "Best"), ("alt", "Alt"), ("hrs", "Hours"), ("moon", "Moon")):
            c.caps(cols[k], hy, lab, 12, wx.DIM, anchor="r")
        c.caps(x + 22, hy, "Object", 12, wx.DIM)
        rows = self._pick(m.rows, 9)
        if not rows:
            self._empty(c, m, x + 24, hy + 50)
        for i, row in enumerate(rows):
            yy = hy + 14 + i * 46
            if i % 2 == 0:
                c.rect(x + 10, yy, w - 20, 42, ROW_BG, r=8)
            self._mark(c, m, row, x + 16, yy + 8)
            ident = P.fit(c, row.id, 22, 170, True)
            c.text(x + 30, yy + 28, ident, 22, wx.TXT, bold=True)
            nx = x + 30 + c.tw(ident, 22, True) + 10
            c.text(nx, yy + 27, self._sub(c, row, cols["best"] - c.tw(row.best_text, 21) - 10 - nx), 14, wx.LABEL)
            c.text(cols["best"], yy + 28, row.best_text, 21, wx.TXT, anchor="rs")
            c.text(cols["alt"], yy + 28, f"{row.alt}°", 21, wx.SOFT, anchor="rs")
            c.text(cols["hrs"], yy + 28, f"{row.hours:.1f} h", 19, wx.SOFT, anchor="rs")
            c.text(cols["moon"], yy + 28, f"{row.moon}°", 19, wx.LABEL, anchor="rs")
        fy = y + h - 58
        c.rect(x + 22, fy - 22, w - 44, 1, wx.CARD_EDGE)
        c.text(x + 24, fy + 4, "Best = highest point while dark   ·   Moon = distance from the Moon", 14, wx.DIM)
        c.text(x + 24, fy + 30, "Marked rows are drawn on the chart   ·   list from your own target list", 14, wx.DIM)

    def _wide_targets(self, c: wx.C, r: Rect, m: M.Model) -> None:
        """Without a conditions source the targets take the lower card: two columns, with from and to."""
        x, y, w, h = r
        P.card(c, x, y, w, h, "Targets tonight", f"dark and above {m.min_alt:.0f}°")
        rows = self._pick(m.rows, 12)
        half = (w - 24) / 2
        for col in range(2):
            x0 = x + 10 + col * (half + 4)
            cols = dict(span=x0 + 540, best=x0 + 664, alt=x0 + 728, hrs=x0 + 818, moon=x0 + half - 14)
            for k, lab in (("span", "From - to"), ("best", "Best"), ("alt", "Alt"), ("hrs", "Hours"), ("moon", "Moon")):
                c.caps(cols[k], y + 62, lab, 12, wx.DIM, anchor="r")
            c.caps(x0 + 20, y + 62, "Object", 12, wx.DIM)
            for i, row in enumerate(rows[col * 6:col * 6 + 6]):
                yy = y + 72 + i * 46
                if i % 2 == 0:
                    c.rect(x0, yy, half, 42, ROW_BG, r=8)
                self._mark(c, m, row, x0 + 7, yy + 8)
                ident = P.fit(c, row.id, 22, 170, True)
                c.text(x0 + 20, yy + 28, ident, 22, wx.TXT, bold=True)
                nx = x0 + 20 + c.tw(ident, 22, True) + 10
                span = f"{row.start_text} - {row.end_text}"
                c.text(nx, yy + 27, self._sub(c, row, cols["span"] - c.tw(span, 18) - 14 - nx), 14, wx.LABEL)
                c.text(cols["span"], yy + 28, span, 18, wx.SOFT, anchor="rs")
                c.text(cols["best"], yy + 28, row.best_text, 20, wx.TXT, anchor="rs")
                c.text(cols["alt"], yy + 28, f"{row.alt}°", 21, wx.SOFT, anchor="rs")
                c.text(cols["hrs"], yy + 28, f"{row.hours:.1f} h", 19, wx.SOFT, anchor="rs")
                c.text(cols["moon"], yy + 28, f"{row.moon}°", 19, wx.LABEL, anchor="rs")
        if not rows:
            self._empty(c, m, x + 30, y + 120)
        c.text(x + 24, y + h - 16, "No conditions source: name a skycast source on this page for cloud, wind, dew and "
               "seeing.   Best = highest point while dark  ·  Moon = distance from the Moon", 15, wx.LABEL)

    # ---- conditions
    def _conditions(self, c: wx.C, r: Rect, m: M.Model) -> None:
        x, y, w, h = r
        cond = m.cond
        if cond.state != "ok":
            P.card(c, x, y, w, h, "Sky conditions", level="unknown")
            P.sev_glyph(c, x + w / 2, y + 150, 56, "unknown")
            c.text(x + w / 2, y + 232, "No sky forecast", 34, wx.TXT, anchor="ms", bold=True)
            c.text(x + w / 2, y + 272, P.fit(c, cond.note[:1].upper() + cond.note[1:], 22, w - 60), 22, wx.LABEL,
                   anchor="ms")
            return
        note = f"old forecast: {cond.age}" if cond.old and cond.age else "old forecast" if cond.old \
            else "forecast per hour  ·  brighter = better"
        P.card(c, x, y, w, h, "Sky conditions", note, level="unknown" if cond.old else "ok")
        x0, x1 = x + 168, x + w - 30
        r0 = y + 62
        rh = 250 / len(cond.rows)
        now_x = _x(m.now, m.t0, m.t1, x0, x1)
        if x0 <= now_x <= x1:
            c.line([(now_x, r0 - 4), (now_x, r0 + 250 + 38)], wx.TXT, width=2, round_cap=False)
        for i, (label, unit, cells) in enumerate(cond.rows):
            yy = r0 + i * rh
            mid = yy + rh / 2 - 1
            c.text(x + 22, mid + 2, label, 19, wx.SOFT)
            c.text(x + 22, mid + 19, unit, 12, wx.DIM)
            for cell in cells:
                a = max(x0, _x(cell.t, m.t0, m.t1, x0, x1))
                b = min(x1, _x(cell.t + M.HOUR, m.t0, m.t1, x0, x1))
                if b - a < 8:
                    continue
                cond_cell(c, cell, a + 2, yy + 4, b - a - 4, rh - 10)
        self._lane(c, x, r0 + 258, x0, x1, m)

    def _lane(self, c: wx.C, x: float, y: float, x0: float, x1: float, m: M.Model) -> None:
        cond = m.cond
        c.text(x + 22, y + 22, "Worth it", 19, wx.TXT, bold=True)
        c.rect(x0, y + 6, x1 - x0, 22, ROW_BG, r=6)
        mid = y + 17
        for a, b in cond.good:
            ga, gb = _x(max(a, m.t0), m.t0, m.t1, x0, x1), _x(min(b, m.t1), m.t0, m.t1, x0, x1)
            c.rect(ga, y + 6, gb - ga, 22, OLD_BAR if cond.old or cond.past else wx.GOOD, r=6)
        for t, text in m.ticks:
            c.text(_x(t, m.t0, m.t1, x0, x1), y + 52, text, 15, wx.LABEL, anchor="ms")
        if cond.best is None:
            text = P.fit(c, cond.verdict.upper(), 15, x1 - x0 - 16, True)
            c.text((x0 + x1) / 2, mid, text, 15, wx.TXT, anchor="mm", bold=True)
            return
        ga, gb = _x(max(cond.best[0], m.t0), m.t0, m.t1, x0, x1), _x(min(cond.best[1], m.t1), m.t0, m.t1, x0, x1)
        ink = wx.TXT if cond.old or cond.past else (10, 24, 14)
        short = cond.verdict.split("  ·  ")[0]
        inside = next((s for s in (cond.verdict, short, short.split("  ")[0]) if c.tw(s, 14, True) <= gb - ga - 12), "")
        if inside:
            c.text((ga + gb) / 2, mid, inside, 14, ink, anchor="mm", bold=True)
        right, left = x1 - gb - 16, ga - x0 - 16          # room beside the bar
        end = cond.end
        if not inside:
            end = short + (f", {end}" if end else "")
        if end:
            col = wx.AMBER if "dew" in end else wx.SOFT
            if c.tw(end, 13) <= right:
                c.text(gb + 10, mid, end, 13, col, anchor="lm")
            elif c.tw(f"after it: {end}", 13) <= left:
                c.text(ga - 10, mid, f"after it: {end}", 13, col, anchor="rm")


# ---- the box ----------------------------------------------------------------------------------------------------------


def box_picture(m: M.Model, w: int, h: int) -> Image.Image:
    """The picture of a ``sky.tonight`` box of ``w`` x ``h`` pixels. The design is 960 x 540; a wider or taller box
    centres it, a small one drops the target tiles and then the night bar."""
    w, h = max(1, w), max(1, h)
    scale = max(min(w / 960, h / 540), min(0.55, w / 560, h / 230))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    P.card(c, 4, 4, rw - 8, rh - 8, level="ok" if m.live else "unknown")
    bw = min(rw, 960.0)
    ox = (rw - bw) / 2
    oy = max(0.0, (rh - 540) / 2)
    c.caps(ox + 24, oy + 38, "Tonight", 17, wx.SOFT)
    if m.reason:
        P.sev_glyph(c, rw / 2, rh / 2 - 20, 56, "unknown")
        c.text(rw / 2, rh / 2 + 44, P.fit(c, "No sky data: " + m.reason, 24, bw - 40), 24, wx.LABEL, anchor="ms")
        return c.done(w, h)
    c.caps(ox + bw - 24, oy + 38, P.fit(c, f"{m.name}  ·  {m.tz}", 13, bw - 220), 13, wx.DIM, anchor="r", bold=False)
    top = oy + 52
    c.caps(ox + 28, top + 34, P.fit(c, m.head.upper(), 14, bw - 260), 14)
    big, size = _fitted(c, m.big, 92, bw - 300)
    c.text(ox + 26, top + 126, big, size, wx.TXT)
    c.text(ox + 28, top + 168, P.fit(c, m.line, 22, bw - 280), 22, wx.SOFT)
    if m.moon is not None:
        mx = ox + bw - 140
        _moon(c, m, mx, top + 80, 50)
        text = f"{m.moon.lit}%" + (f" · {m.moon.event} {m.moon.event_text}" if m.moon.event else "")
        c.text(mx, top + 164, P.fit(c, text, 19, 250), 19, wx.SOFT, anchor="ms")
    y = top + 206
    if rh >= 340:
        x0, x1 = ox + 28, ox + bw - 28
        bands(c, m, x0, x1, y, 40)
        c.rect(x0, y, x1 - x0, 40, None, outline=wx.CARD_EDGE, width=1)
        nx = _x(m.now, m.t0, m.t1, x0, x1)
        if x0 <= nx <= x1:
            c.line([(nx, y - 6), (nx, y + 44)], wx.TXT, width=2, round_cap=False)
        for t, label in m.ticks:
            c.text(_x(t, m.t0, m.t1, x0, x1), y + 66, label, 14, wx.LABEL, anchor="ms")
    y += 92
    if rh >= y + 90:
        room = 6 if rh >= y + 90 + 88 else 3            # a second row of tiles where it fits
        rows = sorted(sorted(m.rows, key=lambda r: (not r.drawn, r.colour < 0, r.colour))[:room], key=lambda r: r.best)
        tile = (bw - 56 - 24) / 3
        for i, row in enumerate(rows):
            if i == 3:
                y += 88
            x = ox + 28 + i % 3 * (tile + 12)
            c.rect(x, y, tile, 76, ROW_BG, r=10)
            alt = f"{row.alt}°"
            c.text(x + 14, y + 32, P.fit(c, row.id, 23, tile - c.tw(alt, 23) - 36, True), 23, wx.TXT, bold=True)
            c.text(x + tile - 14, y + 32, alt, 23, wx.SOFT, anchor="rs")
            c.text(x + 14, y + 60, P.fit(c, f"best {row.best_text}  ·  {row.hours:.1f} h", 17, tile - 24), 17, wx.LABEL)
    return c.done(w, h)


ALTITUDE_AXIS, ALTITUDE_FOOT, ALTITUDE_NOTE = 50, 30, 24     # reference units: left of the plot, below it, a note's row


def _tick_labels(c: wx.C, m: M.Model, x0: float, x1: float, edge: float) -> list[tuple[float, float, str]]:
    """(tick x, label centre, text) of the hours that fit side by side: every one, else every second, third..."""
    every = 1
    while True:
        out, last, clash = [], -1e9, False
        for t, text in m.ticks[::every]:
            half = c.tw(text, 17) / 2
            x = _x(t, m.t0, m.t1, x0, x1)
            centre = min(max(x, half + 2), edge - half - 2)
            clash = clash or centre - half < last + 12
            last = centre + half
            out.append((x, centre, text))
        if not clash or every >= len(m.ticks):
            return out
        every += 1


def _scale_labels(limit_y: float, y_of: Callable[[float], float]) -> dict[int, float]:
    """The altitudes labelled beside the plot and their height: not one the limit's own label would cover."""
    return {alt: y_of(alt) for alt in (0, 30, 60, 90) if abs(y_of(alt) - limit_y) >= 18}


def _limit_word_fits(limit_y: float, others: Iterable[float]) -> bool:
    """Whether "limit", 16 units under the limit's label, is clear of the other altitude labels."""
    return all(abs(limit_y + 16 - y) >= 16 for y in others)


def altitude_picture(m: M.Model, w: int, h: int, note: str = "") -> Image.Image:
    """The picture of a ``sky.altitude`` box of ``w`` x ``h`` pixels: ``chart`` over the whole box with an altitude
    scale and hour labels. ``note`` is a line above the plot (no darkness, old data)."""
    w, h = max(1, w), max(1, h)
    # text grows with the box but never gets smaller than about the console's
    scale = max(0.75, min(2.0, w / 940, h / 250))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    if m.reason:
        P.sev_glyph(c, rw / 2, rh / 2 - 24, min(56, rh / 3), "unknown")
        c.text(rw / 2, rh / 2 + 34, P.fit(c, "No sky data: " + m.reason, 20, rw - 16), 20, wx.LABEL, anchor="ms")
        return c.done(w, h)
    x0, x1 = ALTITUDE_AXIS, rw - 10
    top = 12 + (ALTITUDE_NOTE if note else 0)
    bot = rh - ALTITUDE_FOOT
    if note:
        c.text(x0, 19, P.fit(c, note, 17, x1 - x0, True), 17, wx.AMBER, bold=True)
    chart(c, m, x0, x1, top, bot, False)

    def y_of(alt: float) -> float:
        return bot - alt / 90 * (bot - top)

    limit_y = y_of(m.min_alt)
    scale_ys = _scale_labels(limit_y, y_of)
    for alt, y in scale_ys.items():
        c.text(x0 - 9, y, f"{alt}°", 17, wx.LABEL, anchor="rm")
    c.text(x0 - 9, limit_y, f"{m.min_alt:.0f}°", 17, wx.TXT, anchor="rm", bold=True)
    if bot - limit_y >= 16 and _limit_word_fits(limit_y, scale_ys.values()):     # not down in the hours
        c.text(x0 - 9, limit_y + 16, "limit", 12, wx.LABEL, anchor="rm")
    for x, centre, text in _tick_labels(c, m, x0, x1, rw):
        c.line([(x, bot), (x, bot + 5)], wx.LABEL, width=1.5, round_cap=False)
        c.text(centre, bot + 23, text, 17, wx.LABEL, anchor="ms")
    return c.done(w, h)


# ---- the planets box --------------------------------------------------------------------------------------------------

PLANET_ROW_MAX, MOON_STRIP, PLANET_AXIS = 78, 88, 30        # reference units
PLANET_DIM = (104, 114, 132)
CHART_MIN, NO_TIMES = 130, 14.0         # least width of the chart beside rise and set; the right margin without them


def _planet_row(c: wx.C, m: M.Model, p: M.Planet, y: float, h: float, x0: float, x1: float, rw: float,
                side: float) -> None:
    tall = h >= 40
    name_c = wx.TXT if p.observable else PLANET_DIM
    sub_c = wx.SOFT if p.observable else PLANET_DIM
    size = max(16.0, min(23.0, h * (0.36 if tall else 0.62)))
    sub = max(15.0, min(18.0, h * 0.29))
    mid = y + h / 2
    best = f"{p.best_text}  {p.alt}°" if p.best is not None else "not up"
    if tall:
        c.text(8, mid - 3, P.fit(c, p.name, size, x0 - 20, True), size, name_c, bold=True)
        text, ss = _fitted(c, f"best {best}" if p.best is not None else best, sub, x0 - 16)
        c.text(8, mid + sub + 1, text, ss, sub_c)
        for i, (word, value) in enumerate((("rise", p.rise_text), ("set", p.set_text)) if side > NO_TIMES else ()):
            yy = mid - 3 if not i else mid + sub + 1
            c.text(rw - 8, yy, value, sub, sub_c, anchor="rs")
            c.text(rw - side + 6, yy, word, 14, wx.LABEL if p.observable else PLANET_DIM)
    else:           # one line: name, best time and altitude
        c.text(8, mid + size * 0.36, P.fit(c, p.name, size, x0 * 0.42, True), size, name_c, bold=True)
        text, ss = _fitted(c, best, sub, x0 * 0.58 - 14)
        c.text(x0 - 10, mid + ss * 0.36, text, ss, sub_c, anchor="rs")
        if side > NO_TIMES:
            text, ss = _fitted(c, f"{p.rise_text} - {p.set_text}", sub, side - 10)
            c.text(rw - 8, mid + ss * 0.36, text, ss, sub_c, anchor="rs")
    bar = max(8.0, min(24.0, h * 0.4))
    top = mid - bar / 2
    colour = PLANET_C if p.observable else PLANET_DIM
    for a, b in p.up:
        xa, xb = _x(a, m.t0, m.t1, x0, x1), _x(b, m.t0, m.t1, x0, x1)
        c.rect(xa, mid - 2, xb - xa, 4, wx.mix(colour, BANDS[4], 0.35), r=2)
    for a, b in p.high:
        xa, xb = _x(a, m.t0, m.t1, x0, x1), _x(b, m.t0, m.t1, x0, x1)
        c.rect(xa, top, xb - xa, bar, wx.mix(colour, BANDS[4], 0.55), r=4)
        for da, db in m.dark:       # bright where it is dark too: that is when to look
            a2, b2 = max(a, da), min(b, db)
            if b2 > a2 and p.observable:
                xa2, xb2 = _x(a2, m.t0, m.t1, x0, x1), _x(b2, m.t0, m.t1, x0, x1)
                c.rect(xa2, top, xb2 - xa2, bar, colour, r=4)
    if p.best is not None and m.t0 <= p.best <= m.t1:
        bx = _x(p.best, m.t0, m.t1, x0, x1)
        c.circle(bx, mid, max(4.5, bar * 0.32), fill=wx.TXT if p.observable else PLANET_DIM, outline=BANDS[4], width=2)


def _moon_strip(c: wx.C, moons: Sequence[tuple[str, float, bool]], y: float, rw: float) -> None:
    """Jupiter and its moons as they stand now, seen from the north: east on the left."""
    c.rect(8, y + 4, rw - 16, 1, wx.CARD_EDGE)
    mid, cy = rw / 2, y + 54
    half = min(rw / 2 - 52, 420.0)
    hidden = [n for n, _x_, h in moons if h]
    c.caps(8, y + 24, "Jupiter now", 13, wx.LABEL)
    if hidden:
        c.text(rw - 8, y + 24, P.fit(c, f"{', '.join(hidden)} behind Jupiter", 15, rw - 170), 15, wx.LABEL,
               anchor="rs")
    c.text(16, cy + 7, "E", 20, wx.SOFT, anchor="ms", bold=True)
    c.text(rw - 16, cy + 7, "W", 20, wx.SOFT, anchor="ms", bold=True)
    c.line([(mid - half, cy), (mid + half, cy)], wx.TRACK, width=1.5, round_cap=False)
    c.circle(mid, cy, 10, fill=PLANET_C)
    c.line([(mid - 9, cy - 3), (mid + 9, cy - 3)], wx.mix(PLANET_C, BANDS[4], 0.4), width=2, round_cap=False)
    c.line([(mid - 9, cy + 4), (mid + 9, cy + 4)], wx.mix(PLANET_C, BANDS[4], 0.4), width=2, round_cap=False)
    taken: list[list[Box]] = [[], []]           # names below the line, names above it
    for name, mx, behind in sorted(moons, key=lambda v: abs(v[1])):
        if behind:
            continue
        x = mid + max(-1.0, min(1.0, mx / 27.0)) * half        # Callisto reaches 26.4 radii
        if abs(x - mid) < 14 and mx:
            x = mid + (14 if mx > 0 else -14)
        c.circle(x, cy, 4.5, fill=wx.TXT)
        width = c.tw(name, 15) + 6
        for row, base in ((0, cy + 25), (1, cy - 11)):
            box = (x - width / 2, base - 13, x + width / 2, base + 3)
            if not _hits(box, taken[row]):
                taken[row].append(box)
                c.text(x, base, name, 15, wx.SOFT, anchor="ms")
                break


def planets_picture(m: M.Model, planets: Sequence[M.Planet], moons: Sequence[tuple[str, float, bool]], w: int, h: int,
                    note: str = "") -> Image.Image:
    """The picture of a ``sky.planets`` box of ``w`` x ``h`` pixels: a bar over the night for every planet (thin: above
    the horizon, thick: above the limit, bright: dark as well), and Jupiter's moons where there is room."""
    w, h = max(1, w), max(1, h)
    scale = max(0.75, min(2.0, w / 620, h / 400))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    if m.reason:
        P.sev_glyph(c, rw / 2, rh / 2 - 24, min(56, rh / 3), "unknown")
        c.text(rw / 2, rh / 2 + 34, P.fit(c, "No sky data: " + m.reason, 20, rw - 16), 20, wx.LABEL, anchor="ms")
        return c.done(w, h)
    top = 4.0
    if note:
        c.text(8, 19, P.fit(c, note, 17, rw - 16, True), 17, wx.AMBER, bold=True)
        top = 26.0
    n = max(1, len(planets))
    strip = MOON_STRIP if moons and (rh - top - PLANET_AXIS - MOON_STRIP) / n >= 34 else 0
    row = min(PLANET_ROW_MAX, (rh - top - PLANET_AXIS - strip) / n)
    side = 130.0 if row >= 40 else 150.0 if not m.twelve else 190.0
    x0 = max(150.0 if not m.twelve else 200.0, min(230.0, rw * 0.26))
    if rw - side - x0 < CHART_MIN:      # the ends of the thin line show rise and set; the chart needs the room more
        side = NO_TIMES
    x1 = rw - side
    top += max(0.0, (rh - top - PLANET_AXIS - strip - row * n) / 2)
    bot = top + row * n
    bands(c, m, x0, x1, top, bot - top)
    now_on = m.t0 <= m.now <= m.t1
    for i, p in enumerate(planets):
        if i:
            c.line([(8, top + i * row), (rw - 8, top + i * row)], wx.CARD_EDGE, width=1, round_cap=False)
        _planet_row(c, m, p, top + i * row, row, x0, x1, rw, side)
    if now_on:
        nx = _x(m.now, m.t0, m.t1, x0, x1)
        c.line([(nx, top - 3), (nx, bot + 3)], wx.TXT, width=2, round_cap=False)
    for x, centre, text in _tick_labels(c, m, x0, x1, rw - side):
        c.line([(x, bot), (x, bot + 5)], wx.LABEL, width=1.5, round_cap=False)
        c.text(centre, bot + 23, text, 17, wx.LABEL, anchor="ms")
    c.rect(8, bot + 11, 22, 10, PLANET_C, r=3)
    c.text(36, bot + 21, P.fit(c, f"above {m.min_alt:.0f}°", 14, x0 - 44), 14, wx.LABEL)
    if strip:
        _moon_strip(c, moons, bot + PLANET_AXIS, rw)
    return c.done(w, h)
