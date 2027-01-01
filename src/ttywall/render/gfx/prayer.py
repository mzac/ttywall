"""The Prayer times page (#814, scene ``prayer``): the day as a 24-hour ring with noon at the top, the countdown to the
next prayer in its middle, today's times and the date in both calendars. The values come from
``render/prayermodel.py``; the position of the place is never known here. Pillow only, no I/O."""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime
from typing import Any, Hashable

from ttywall.render import prayermodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

ACCENT = wx.HUMID                       # the page's own colour: never a state
NIGHT_SKY = (24, 31, 48)
TWILIGHT = (56, 76, 120)
DAYLIGHT = (84, 118, 164)
RING = (506, 580, 292, 46)              # centre, radius of the middle of the band, its width
X = 1028                                # the left edge of the cards at the right
LABEL_STEP = 68                         # the least height between two names at the ring


def bearing(minute: float) -> float:
    return (minute / 1440 * 360 + 180) % 360        # noon at the top, clockwise


def ring_arc(c: wx.C, m0: float, m1: float, col: Any, r: float = RING[2], width: float = RING[3]) -> None:
    cx, cy = RING[0], RING[1]
    b0, b1 = bearing(m0), bearing(m1)
    if b1 < b0:
        c.arc(cx, cy, r, b0, 360, width, col)
        c.arc(cx, cy, r, 0, b1, width, col)
    else:
        c.arc(cx, cy, r, b0, b1, width, col)


def frieze(c: wx.C, x: float, y: float, w: float, h: float, col: Any) -> None:
    """Eight-pointed stars of two squares: geometry only."""
    r = h / 2
    n = int(w // h)
    x0 = x + (w - n * h) / 2 + r
    for i in range(n):
        for rot, size in ((0, 0.94), (45, 0.94), (0, 0.28)):
            c.poly([wx.pol(x0 + i * h, y + r, r * size, rot + 90 * k) for k in range(4)], None, outline=col, width=2)


def time_text(c: wx.C, right: float, y: float, text: str, size: float, col: Any, bold: bool = False) -> None:
    """A time that ends at ``right``; AM and PM are small."""
    number, _, suffix = text.partition(" ")
    if suffix:
        small = max(15, size * 0.38)
        c.text(right, y, suffix, small, col, anchor="rs")
        right -= c.tw(suffix, small) + size * 0.12
    c.text(right, y, number, size, col, anchor="rs", bold=bold)


def spread(ys: list[float], step: float) -> list[float]:
    """``ys`` moved apart so that neighbours are ``step`` or more from each other."""
    order = sorted(range(len(ys)), key=ys.__getitem__)
    out = list(ys)
    for a, b in zip(order, order[1:]):
        out[b] = max(out[b], out[a] + step)
    return out


class PrayerScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", hour_format: str = "inherit",
                 **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Prayer times"
        self.hour_format = hour_format

    def model(self, view: Any, t: float) -> Hashable:
        m = M.model(view, t)
        if self.hour_format != "inherit":
            m = replace(m, hour_format=self.hour_format)
        return m, int(t // 60)

    def parts(self, model: Any) -> list:
        m, minute = model
        now = minute * 60.0
        head = (0, 0, 1920, 116)
        foot = (0, 1048, 1920, 32)
        out = [("head", head, (m.reason, m.old, m.day, m.place, m.method, m.source, m.rows, m.tz, m.hour_format, minute),
                lambda c: self._head(c, m, now)),
               ("foot", foot, (m.method, m.angles, m.asr, m.high_latitude, m.moved, m.source, m.table_missing,
                               bool(m.rows)), lambda c: self._foot(c, m))]
        if not m.rows:
            out.append(("empty", (32, 124, 1856, 916), m.reason, lambda c: self._empty(c, m)))
            return out
        out += [("ring", (32, 124, 980, 916), (m.rows, m.old, m.tz, m.hour_format, minute, self.night),
                 lambda c: self._ring(c, m, now)),
                ("times", (X, 124, 860, 696), (m.rows, m.old, m.tz, m.hour_format), lambda c: self._times(c, m)),
                ("date", (X, 836, 860, 204), (m.hijri, m.day), lambda c: self._date(c, m))]
        return out

    # ---- parts
    def _head(self, c: wx.C, m: M.Model, now: float) -> None:
        tz = M.zone(m.tz)
        when = datetime.fromtimestamp(now, tz)
        info = "  ·  ".join(x for x in (m.place, f"{m.method} method" if m.method and m.source != "timetable" else "",
                                        f"times {m.tz}" if m.day else "") if x)
        strip = "    ".join(f"{r.name.upper()} {M.clock(r.today, tz, m.hour_format)}" for r in m.rows)
        bad = m.old or m.reason
        word = bad or ("Calculated" if m.source == "calculated" else "Timetable")
        P.header(c, self.title, P.clock_label(when, m.hour_format), f"{when:%A}", f"{when.day} {when:%B} {when.year}",
                 live=not bad, live_word=word, info=info, strip=strip, alarms=[("unknown", bad)] if bad else [],
                 quiet="")

    def _foot(self, c: wx.C, m: M.Model) -> None:
        if not m.rows:
            P.footer(c, "Calculated on the server from the Sun's position, or read from a timetable")
            return
        P.footer(c, f"{M.method_text(m)}  ·  Hijri date: tabular calendar, may differ by a day")

    def _empty(self, c: wx.C, m: M.Model) -> None:
        P.card(c, 32, 124, 1856, 916, "Prayer times", level="unknown")
        P.sev_glyph(c, 960, 520, 60, "unknown")
        c.text(960, 620, P.fit(c, (m.reason or "waiting for data").capitalize(), 40, 1600, True), 40, wx.TXT,
               anchor="ms", bold=True)

    def _ring(self, c: wx.C, m: M.Model, now: float) -> None:
        tz = M.zone(m.tz)
        P.card(c, 32, 124, 980, 916, "The day", "noon at the top  ·  24 hours clockwise",
               level="unknown" if m.old else "ok")
        cx, cy, radius, width = RING

        def minute_of(t: float) -> float:
            d = datetime.fromtimestamp(t, tz)
            return d.hour * 60 + d.minute

        today = {r.key: minute_of(r.today) for r in m.rows if r.today is not None}
        c.arc(cx, cy, radius, 0, 360, width, wx.TRACK)
        for a, b, col in (("isha", "fajr", NIGHT_SKY), ("fajr", "sunrise", TWILIGHT), ("sunrise", "maghrib", DAYLIGHT),
                          ("maghrib", "isha", TWILIGHT)):
            if a in today and b in today:
                ring_arc(c, today[a], today[b], col)
        now_m = minute_of(now)
        nxt = m.next if not m.old else None
        if nxt is not None and nxt.at is not None and 0 < nxt.at - now < 86400:
            end = minute_of(nxt.at)
            ring_arc(c, now_m, end, ACCENT)
            if self.night:          # the red look: the time left has a light edge, not only a colour of its own
                ring_arc(c, now_m, end, wx.TXT, radius + width / 2 - 3, 6)
        for hour in range(24):
            b = bearing(hour * 60)
            inner = radius - width / 2
            c.line([wx.pol(cx, cy, inner - 8, b), wx.pol(cx, cy, inner - (22 if hour % 6 == 0 else 15), b)],
                   wx.LABEL if hour % 6 == 0 else wx.DIM, width=2, round_cap=False)
            if hour % 6 == 0:
                x, y = wx.pol(cx, cy, inner - 44, b)
                word = f"{hour:02d}" if m.hour_format != "12h" else \
                    f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"
                c.text(x, y, word, 18, wx.LABEL, anchor="mm")
        self._marks(c, m, today)
        lx = 150.0
        for name, col in (("night", NIGHT_SKY), ("twilight", TWILIGHT), ("daylight", DAYLIGHT), ("time left", ACCENT)):
            c.rect(lx, 992, 34, 14, col, r=7, outline=wx.LABEL if col == NIGHT_SKY else None)
            lx += 46 + c.caps(lx + 46, 1005, name, 15, wx.LABEL, bold=False) + 40
        if m.old:
            c.text(cx, cy, P.fit(c, m.old.capitalize(), 34, 420, True), 34, wx.SOFT, anchor="mm", bold=True)
            return
        sx, sy = wx.pol(cx, cy, radius, bearing(now_m))
        c.circle(sx, sy, 31, fill=wx.CARD)
        day = "sunrise" in today and "maghrib" in today and today["sunrise"] <= now_m < today["maghrib"]
        if day:
            wx.icon_sun(c, sx, sy, 62)
        else:
            wx.icon_crescent(c, sx, sy, 19)
        if nxt is None or nxt.at is None:
            c.text(cx, cy, "No next prayer time", 34, wx.SOFT, anchor="mm")
            return
        c.caps(cx, cy - 112, f"{nxt.name}{' tomorrow' if nxt.tomorrow else ''} in", 30, ACCENT, anchor="m")
        left = M.countdown_text(nxt.at, now)
        # between the 6 and 18 o'clock words of the ring, which are wider as "6 AM" and "6 PM"
        c.text(cx, cy + 52, left, c.fit(left, 126, 364 if m.hour_format == "12h" else 404), wx.TXT, anchor="ms")
        c.text(cx, cy + 124, f"at {M.clock(nxt.at, tz, m.hour_format)}", 46, wx.TXT, anchor="ms", bold=True)
        if nxt.meet is not None:
            c.text(cx, cy + 172, f"congregation {M.clock(nxt.meet, tz, m.hour_format)}", 26, wx.SOFT, anchor="ms")

    def _marks(self, c: wx.C, m: M.Model, today: dict[str, float]) -> None:
        """A tick on the ring for each time, with its name and time outside."""
        tz = M.zone(m.tz)
        cx, cy, radius, width = RING
        rows = [r for r in m.rows if r.key in today]
        places = []
        for r in rows:
            b = bearing(today[r.key])
            side = math.sin(math.radians(b))
            anchor = "l" if side > 0.25 else "r" if side < -0.25 else "m"
            x, y = wx.pol(cx, cy, radius + width / 2 + 26, b)
            if anchor == "m":
                y += -34 if math.cos(math.radians(b)) > 0 else 22
            else:
                y -= 16 * math.cos(math.radians(b))
            places.append([x, y, anchor, b])
        for anchor in ("l", "r"):
            group = [p for p in places if p[2] == anchor]
            for p, y in zip(group, spread([p[1] for p in group], LABEL_STEP)):
                p[1] = y
        for r, (x, y, anchor, b) in zip(rows, places):
            sun = r.key == "sunrise"
            c.line([wx.pol(cx, cy, radius - width / 2 - 3, b), wx.pol(cx, cy, radius + width / 2 + 12, b)],
                   wx.LABEL if sun else wx.TXT, width=4, round_cap=False)
            col = ACCENT if r.next and not r.tomorrow and not m.old else wx.LABEL if sun else wx.TXT
            c.text(x, y, r.name, 30, col, anchor=anchor + "s", bold=not sun)
            # the ring is today's: a row that shows tomorrow's time keeps its place with that time
            c.text(x, y + 32, M.clock(r.today, tz, m.hour_format), 28, wx.SOFT, anchor=anchor + "s")

    def _times(self, c: wx.C, m: M.Model) -> None:
        tz = M.zone(m.tz)
        P.card(c, X, 124, 860, 696, "Today", level="unknown" if m.old else "ok")
        meet = any(r.meet is not None for r in m.rows)
        right = X + 548 if meet else X + 830
        c.caps(right, 156, "begins", 15, wx.LABEL, anchor="r")
        if meet:
            c.caps(X + 830, 156, "congregation", 15, wx.LABEL, anchor="r")
        y = 178
        for r in m.rows:
            sun = r.key == "sunrise"
            h = 78 if sun else 108
            nxt = r.next and not m.old
            if nxt:
                c.rect(X + 14, y + 4, 832, h - 8, wx.mix(ACCENT, wx.CARD, 0.86), r=12)
                c.rect(X + 14, y + 14, 6, h - 28, ACCENT, r=3)
            mid = y + h / 2
            past = r.past or m.old
            name_col = ACCENT if nxt else wx.LABEL if past or sun else wx.TXT
            time_col = wx.TXT if nxt else wx.LABEL if past or sun else wx.TXT
            text = M.clock(r.at, tz, m.hour_format)
            if sun:
                wx.icon_sun(c, X + 54, mid, 34, col=wx.LABEL)
                c.text(X + 86, mid + 11, r.name, 30, wx.LABEL)
                time_text(c, right, mid + 13, text, 38, wx.LABEL)
            else:
                note = "tomorrow" if r.tomorrow else "calculated" if r.calculated else ""
                up = 8 if note else 0
                c.text(X + 40, mid + 18 - up, r.name, 52, name_col, bold=nxt)
                if note:
                    c.caps(X + 40, mid + 40, note, 13, wx.SOFT)
                time_text(c, right, mid + 26, text, 76, time_col, nxt)
                if r.meet is not None:
                    time_text(c, X + 830, mid + 18, M.clock(r.meet, tz, m.hour_format), 44,
                              wx.DIM if past else wx.SOFT)
            y += h

    def _date(self, c: wx.C, m: M.Model) -> None:
        P.card(c, X, 836, 860, 204)
        c.text(X + 30, 906, m.hijri, 46, wx.TXT, bold=True)
        c.text(X + 30, 952, f"{m.day:%A} {m.day.day} {m.day:%B} {m.day.year}", 28, wx.SOFT)
        frieze(c, X + 30, 970, 800, 44, wx.mix(ACCENT, wx.CARD, 0.62))
