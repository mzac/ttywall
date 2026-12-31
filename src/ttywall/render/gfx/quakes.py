"""The earthquake map page (#540): ``graphics: {scene: quakes, source, region}``. A map of the chosen region with one
mark per quake (size by magnitude; a threshold crossed changes colour and shape, fainter when older) and the newest
ones listed below. It reads ``render/quakemodel.py`` only: no distance and no position of anybody is on the picture,
and the region is the page's own choice. Pillow only, no I/O."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Hashable

from ttywall.core import quakeopts as QO
from ttywall.render import quakemodel as QM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.worldmap import WorldMap
from ttywall.render.transitmodel import clock_text, zone

MAP = (32, 124, 1856, 752)          # the aspect of quakeopts.ASPECT
LIST_Y = 892
COLUMNS, ROWS = 3, 4
LABELS = 8                          # magnitudes written beside the strongest marks


def radius(mag: float) -> float:
    return max(5.0, min(30.0, 3.0 + 2.2 * max(0.0, mag - 2.0) ** 1.4))


def mark(c: wx.C, x: float, y: float, r: float, level: str, fade: float) -> None:
    """Below the thresholds a ring, warn a triangle, crit an octagon; ``fade`` 0 (new) to 1 (old)."""
    col = wx.mix(P.CYAN if level in ("ok", "info") else P.level_colour(level), (23, 30, 42), 0.55 * fade)
    if level in ("warn", "crit"):
        P.sev_glyph(c, x, y, r * 2.2, level, col=col)
    else:
        c.circle(x, y, r, outline=col, width=max(2.0, r * 0.2))
        c.circle(x, y, max(1.5, r * 0.22), fill=col)


def _age(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h" if s < 48 * 3600 else f"{s // 86400} d"


class QuakesScene(P.PageScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", region: str = "world", tz: str = "UTC",
                 hour_format: str = "inherit", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Earthquakes"
        self.region = region if region in QO.REGIONS else "world"
        self.tz, self.hour_format = zone(tz), hour_format

    def model(self, view: Any, t: float) -> Hashable:
        return QM.model(view, self.region), int(t // 60)

    def draw(self, c: wx.C, model: Any) -> None:
        m, minute = model
        now = minute * 60.0
        when = datetime.fromtimestamp(now, self.tz)
        label = QO.REGIONS[self.region][0]
        span = {"hour": "the last hour", "day": "the last 24 hours", "week": "the last 7 days"}.get(m.period, "")
        alarms = [("unknown", m.reason)] if m.reason else [
            (lv, f"M{q.mag:.1f}") for lv in ("crit", "warn") for q in m.quakes if q.level == lv]
        strip = ""
        if not m.reason:
            top = max(m.quakes, key=lambda q: q.mag, default=None)
            parts = [f"{len(m.quakes)} QUAKES", label.upper()]
            if m.min_mag is not None:
                parts.append(f"FROM M{m.min_mag:g}")
            if top is not None:
                parts.append(f"LARGEST M{top.mag:.1f}")
            strip = "  ·  ".join(parts)
        P.header(c, self.title, clock_text(when, self.hour_format), f"{when:%A}", f"{when.day} {when:%B}",
                 live=not m.reason, live_word=m.reason, info=" · ".join(x for x in (label, span) if x), strip=strip,
                 alarms=alarms[:6], quiet="no alarms")
        self._map(c, m, now)
        self._list(c, m, now)
        P.footer(c, "Earthquakes: USGS · marks grow with magnitude and fade with age · region chosen for this page, "
                    "not a position")

    def credit(self, view: Any) -> Any:
        return None     # earthquakes only (USGS, named in the footer): the source's credit is for GDACS events

    def _map(self, c: wx.C, m: QM.Model, now: float) -> None:
        x, y, w, h = MAP
        top, bot, lon0, span = QO.bounds(self.region)
        wm = WorldMap(c, x, y, w, h, lon0=lon0, lat_top=top, lat_bot=bot, span=span)
        wm.base()
        if m.reason:
            c.rect(x + w / 2 - 385, y + h / 2 - 60, 770, 120, wx.CARD, r=14, outline=wx.CARD_EDGE, width=1.5)
            P.sev_glyph(c, x + w / 2 - 335, y + h / 2, 46, "unknown")
            c.text(x + w / 2 - 285, y + h / 2 + 10, P.fit(c, m.reason.capitalize(), 30, 640, True), 30, wx.TXT,
                   bold=True)
            return
        old = {"hour": 3600, "week": 7 * 86400}.get(m.period, 86400)
        shown = []
        for q in sorted(m.quakes, key=lambda q: (q.level in ("warn", "crit"), q.mag)):    # strongest on top
            px, py = wm.xy(q.lat, q.lon)
            r = radius(q.mag)
            if not (x <= px <= x + w and y <= py <= y + h):     # the world views end at 80 N and 66 S
                continue
            # a mark at the edge is moved in by at most its size (a warning triangle is 1.1 r), never left out
            pad = 1.1 * r + 2
            px, py = min(max(px, x + pad), x + w - pad), min(max(py, y + pad), y + h - pad)
            mark(c, px, py, r, q.level, min(1.0, max(0.0, (now - q.at) / old)))
            shown.append((q, px, py, r))
        used: list[tuple[float, float, float, float]] = []
        for q, px, py, r in sorted(shown, key=lambda s: -s[0].mag):
            text = f"M{q.mag:.1f}"
            tw = c.tw(text, 18, True)
            left = px + r + 8 + tw > x + w - 6
            box = (px - r - 8 - tw if left else px + r + 8, py - 11, tw, 22)
            if any(box[0] < u[0] + u[2] and u[0] < box[0] + box[2] and box[1] < u[1] + u[3] and u[1] < box[1] + box[3]
                   for u in used):
                continue
            c.text(box[0], py + 6, text, 18, wx.TXT, bold=True)
            used.append(box)
            if len(used) >= LABELS:
                break

    def _list(self, c: wx.C, m: QM.Model, now: float) -> None:
        P.card(c, 32, LIST_Y, 1856, 154, "Newest", None, level="unknown" if m.reason else "ok")
        if not m.quakes:
            c.text(56, LIST_Y + 96, m.reason.capitalize() if m.reason else "No earthquakes in this region", 24, wx.DIM)
            return
        cw = (1856 - 48) / COLUMNS
        shown = m.quakes[:COLUMNS * ROWS]
        for i, q in enumerate(shown):
            col, row = divmod(i, ROWS)
            x, y = 56 + col * cw, LIST_Y + 62 + row * 27
            mark(c, x + 10, y - 7, 9, q.level, 0.0)
            c.text(x + 28, y, f"M{q.mag:.1f}", 19, P.level_colour(q.level) if q.level in ("warn", "crit") else wx.TXT,
                   bold=True)
            c.text(x + 150, y, _age(now - q.at), 17, wx.LABEL, anchor="rs")
            c.text(x + 166, y, P.fit(c, q.place or "–", 18, cw - 190), 18, wx.SOFT)
        if len(m.quakes) > len(shown):
            c.caps(1868, LIST_Y + 32, f"+{len(m.quakes) - len(shown)} more", 13, wx.DIM, anchor="r",
                   bold=False)
