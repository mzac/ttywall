"""The day as a picture (#827): a ring the wall's own data paints, one stroke per five minutes (``core/daylog.py``).
Midnight is at the bottom, noon at the top. Today grows on the left, yesterday and the days before stand beside it;
``day: N`` shows one kept day alone. The drawing uses no random numbers and no clock of its own: the same data gives
the same picture (the only "chance", where a star sits, is a hash of date and slot). The place, when the source has
one, is used for the colour of the sky only and is never written. Pillow only, no I/O."""
from __future__ import annotations

import hashlib
from datetime import date, datetime, time
from typing import Any, Hashable, Sequence

from ttywall.core import astro
from ttywall.core import daylog as DL
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

# the picture's own colours: the light of the sky, and what falls from it
NIGHT, DUSK, ROSE, GOLD = (44, 52, 122), (96, 72, 168), (226, 112, 138), (255, 180, 104)
DAY_LOW, DAY_HIGH = (124, 196, 250), (84, 160, 246)
OVERCAST_DAY, OVERCAST_NIGHT = (136, 146, 164), (50, 56, 76)
SNOW_C, STAR_C = (226, 232, 244), (190, 198, 220)
TICK = (60, 70, 90)
AHEAD = (44, 52, 68)
SKY_STOPS = ((-18, NIGHT), (-9, DUSK), (-2, ROSE), (5, GOLD), (14, DAY_LOW), (40, DAY_HIGH))
PLAIN_LENGTH = 110                  # a stroke when there is no temperature at all
SLOTS = DL.SLOTS
WEEK_SHOWN = 6
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


# ---------------------------------------------------------------- what a stroke means
def sky_colour(alt: float | None, cloud: float | None) -> tuple[int, int, int]:
    """Light of the sky from the sun's altitude (None: no place, one plain colour); cloud pulls it towards grey."""
    part = max(0.0, min(1.0, (cloud or 0.0) / 100))
    if alt is None:
        return wx.mix(DAY_LOW, OVERCAST_DAY, 0.78 * part)
    col = SKY_STOPS[-1][1] if alt >= SKY_STOPS[-1][0] else SKY_STOPS[0][1]
    for (a0, c0), (a1, c1) in zip(SKY_STOPS, SKY_STOPS[1:]):
        if a0 <= alt < a1:
            col = wx.mix(c0, c1, (alt - a0) / (a1 - a0))
    grey = OVERCAST_DAY if alt > 0 else (wx.mix(OVERCAST_NIGHT, OVERCAST_DAY, (alt + 12) / 12) if alt > -12
                                         else OVERCAST_NIGHT)
    return wx.mix(col, grey, 0.78 * part)


def length(temp: float | None, low: float, high: float) -> float:
    if temp is None:
        return PLAIN_LENGTH
    return 44 + 172 * max(0.0, min(1.0, (temp - low) / (high - low)))


def bend(wind: float | None) -> float:
    return min(13.0, (wind or 0.0) * 0.2)            # degrees at the tip; 65 km/h and more: the full 13


def bearing(i: float) -> float:
    return 180 + (i + 0.5) / SLOTS * 360             # midnight at the bottom, clockwise: 06 left, noon top


def hour_label(hh: int, hour_format: str) -> str:
    return f"{hh % 12 or 12} {'AM' if hh < 12 else 'PM'}" if hour_format == "12h" else f"{hh:02d}"


def chance(day: str, i: int, n: int) -> int:
    return hashlib.sha256(f"{day}:{i}".encode()).digest()[0] % n


def altitudes(day: str, tz: str, home: tuple[float, float] | None) -> Sequence[float | None]:
    if home is None:
        return [None] * SLOTS
    when, zone = date.fromisoformat(day), DL.zone(tz)
    out = []
    for i in range(SLOTS):
        t = datetime.combine(when, time(i // 12, i % 12 * 5 + 2), zone).timestamp() + 30
        out.append(astro.sun_altitude(home[0], home[1], astro.sun_point(t)))
    return out


# ---------------------------------------------------------------- the ring
def ring(c: wx.C, cx: float, cy: float, s: float, day: DL.DayData, tz: str, home: tuple[float, float] | None,
         scales: tuple[float, float, float], *, hours: bool = True, hour_format: str = "24h", now: bool = False,
         centre: tuple[str, str, str] = ("", "", "")) -> None:
    """The picture of a day at scale ``s`` (1: the base ring has radius 205, the longest stroke ends at 427).
    ``now``: the day is still being painted."""
    low, high, kw = scales
    upto = day.upto
    r0 = 205 * s

    def at(r: float, b: float) -> tuple[float, float]:
        return wx.pol(cx, cy, r, b)

    step = 360 / SLOTS
    skip = DL.skipped_slots(date.fromisoformat(day.date), DL.zone(tz))
    temp, wind, cloud, rain, solar, load = (day.of(r) for r in
                                            ("temperature", "wind", "cloud", "rain", "solar", "load"))
    has_temp = any(v is not None for v in temp)

    def gone(i: int) -> bool:
        if i in skip:
            return False
        if not day.ran[i]:
            return True
        return temp[i] is None if has_temp else all(v[i] is None for v in day.values)

    c.circle(cx, cy, r0, outline=wx.CARD_EDGE, width=max(1, 1.5 * s))
    for i in range(upto if now else SLOTS, SLOTS, 3):
        c.circle(*at(r0 + 9 * s, bearing(i)), max(0.8, 1.4 * s), fill=AHEAD)
    if hours:
        for hh in (0, 6, 12, 18):
            if now and min(abs(upto - hh * 12), SLOTS - abs(upto - hh * 12)) < 7:
                continue                             # the "now" label stands there
            c.text(*at((444 if hour_format == "12h" else 458) * s, 180 + hh * 15), hour_label(hh, hour_format), max(13, 17 * s), wx.DIM, anchor="mm")
        for hh in range(24):
            b = 180 + hh * 15
            c.line([at(r0 - 3 * s, b), at(r0 + 3 * s, b)], TICK, width=max(1, 1.5 * s), round_cap=False)

    # inside: power from the sun (towards the centre) and what the house used, on the same scale
    line: list[tuple[float, float]] = []

    def flush() -> None:
        if len(line) > 1:
            c.line(line, wx.HUMID, width=max(1, 2.2 * s), round_cap=False)
        line.clear()

    for i in range(upto):
        b = bearing(i)
        if solar[i] is not None and solar[i] > 0.05:
            ln = 76 * s * min(1.0, solar[i] / kw)
            c.poly([at(r0 - 8 * s, b - step * .42), at(r0 - 8 * s, b + step * .42), at(r0 - 8 * s - ln, b + step * .42),
                    at(r0 - 8 * s - ln, b - step * .42)], wx.mix(wx.SUN, wx.BG, 0.1))
        if load[i] is None:
            if i not in skip:
                flush()
            continue
        line.append(at(r0 - 8 * s - 76 * s * max(0.0, min(1.0, load[i] / kw)), b))
    flush()

    alts = altitudes(day.date, tz, home)
    for i in range(upto):
        b = bearing(i)
        if i in skip:
            continue
        if gone(i):                                  # no data: a short hollow grey stub, never a guess
            c.poly([at(r0 + 7 * s, b - step * .3), at(r0 + 7 * s, b + step * .3), at(r0 + 30 * s, b + step * .3),
                    at(r0 + 30 * s, b - step * .3)], None, outline=wx.UNKNOWN, width=max(1, 1.2 * s))
            continue
        ln = length(temp[i], low, high) * s
        bd = bend(wind[i])
        left, right = [], []
        for t in (0.0, 0.3, 0.6, 0.86):
            r = r0 + 7 * s + ln * t
            off = bd * t * t
            half = step * 0.40 * (r0 + 7 * s) / r * (1 + 0.9 * t)       # a feather: a little wider towards the tip
            left.append(at(r, b + off - half))
            right.append(at(r, b + off + half))
        c.poly(left + [at(r0 + 7 * s + ln, b + bd)] + right[::-1], sky_colour(alts[i], cloud[i]))
        beyond = r0 + 7 * s + ln
        wet = rain[i] or 0.0
        if wet > 0.15:
            col = SNOW_C if temp[i] is not None and temp[i] < 0.5 else wx.RAIN
            for k in range(1 + (wet > 1.5) + (wet > 4)):
                c.circle(*at(beyond + (9 + 9 * k) * s, b + bd * (1 + 0.1 * k)), max(0.9, 2.1 * s), fill=col)
        elif alts[i] is not None and alts[i] < -9 and cloud[i] is not None and cloud[i] < 30 \
                and chance(day.date, i, 3) == 0:
            c.circle(*at(beyond + (10 + chance(day.date, i + 1000, 22)) * s, b + bd), max(0.8, 1.5 * s), fill=STAR_C)

    # on the ring: incidents (arc in the colour of the level, its shape at the start) and messages (white bead)
    for i0, i1, level, _sid, _a, _b in sorted(day.problems, key=lambda p: P.LEVELS.index(p[2])):
        if i0 >= upto:
            continue
        i1 = max(i0, min(i1, upto - 1))
        col = P.level_colour(level)
        a0, a1 = 180 + i0 / SLOTS * 360, 180 + (i1 + 1) / SLOTS * 360
        c.arc(cx, cy, r0, a0, a1, max(3, 7 * s), col)
        x, y = at(r0, a0)
        if s >= 0.45:
            P.sev_glyph(c, x, y, 21 * s if s < 0.8 else 19, level, wx.BG)
        else:
            c.circle(x, y, max(2, 9 * s), fill=col)
    for i in day.messages:
        if i < upto or not now:
            c.circle(*at(r0, bearing(i)), max(2, 6.5 * s), fill=wx.TXT, outline=wx.BG, width=max(1, 2 * s))

    if now:
        b = 180 + upto / SLOTS * 360
        c.line([at(r0 - 86 * s, b), at(r0 + 236 * s, b)], wx.TXT, width=max(1, 2 * s), round_cap=False)
        c.text(*at(r0 + 252 * s, b), "now", 20 * s, wx.TXT, anchor="mm", bold=True)
    top, mid, bottom = centre
    if s >= 0.8:
        if top:
            c.caps(cx, cy - 34 * s, top, 15 * s, wx.LABEL, anchor="m")
        c.text(cx, cy + 10 * s, mid, 38 * s, wx.TXT, anchor="ms", bold=True)
        c.text(cx, cy + 42 * s, bottom, 23 * s, wx.SOFT, anchor="ms")
    elif s >= 0.45:
        c.text(cx, cy + 9, mid, 25, wx.TXT, anchor="ms", bold=True)


# ---------------------------------------------------------------- numbers about a day
def temp_shown(v: float, unit: str) -> str:
    return f"{round(v * 1.8 + 32) if unit.endswith('F') else round(v)}".replace("-", "−")


def wind_shown(v: float, unit: str) -> tuple[str, str]:
    u = unit.lower()
    factor, label = {"mph": (1 / 1.609344, "mph"), "kn": (1 / 1.852, "kn"), "m/s": (1 / 3.6, "m/s"),
                     "ms": (1 / 3.6, "m/s")}.get(u, (1.0, "km/h"))
    return f"{v * factor:.0f}", label


def facts(day: DL.DayData) -> dict[str, Any]:
    temp = [v for v in day.of("temperature") if v is not None]
    solar = [v for v in day.of("solar") if v is not None]
    rain = [v for v in day.of("rain") if v is not None]
    wind = [v for v in day.of("wind") if v is not None]
    return {"temp": (min(temp), max(temp)) if temp else None,
            "kwh": sum(max(0.0, v) for v in solar) / 12 if solar else None,
            "wet": sum(1 for v in rain if v > 0.15) * 5 if rain else None,
            "wind": max(wind) if wind else None,
            "warn": sum(1 for p in day.problems if p[2] == "warn"),
            "crit": sum(1 for p in day.problems if p[2] == "crit"),
            "unknown": sum(1 for p in day.problems if p[2] == "unknown")}


def summary(day: DL.DayData) -> list[str]:
    f = facts(day)
    out = []
    if f["temp"]:
        u = day.units[0]
        out.append(f"{temp_shown(f['temp'][0], u)} to {temp_shown(f['temp'][1], u)} {'°F' if u.endswith('F') else '°C'}")
    if f["kwh"] is not None:
        out.append(f"{f['kwh']:.1f} kWh sun")
    if f["crit"]:
        out.append(f"{f['crit']} critical")
    if f["warn"]:
        out.append(f"{f['warn']} warning" + ("s" if f["warn"] > 1 else ""))
    if f["unknown"]:
        out.append(f"{f['unknown']} without data")
    return out


# ---------------------------------------------------------------- the key
def legend(c: wx.C, x: float, y: float, units: str, scales: tuple[float, float, float], rows: range,
           row: float = 59) -> None:
    """How to read it: small samples drawn with the same parts as the picture."""
    def feather(px: float, py: float, ln: float, bd: float, col: tuple) -> None:
        left, right = [], []
        for t in (0.0, 0.3, 0.6, 0.86):
            xx, yy, hw = px + bd * t * t, py - ln * t, 3.2 * (1 + 0.9 * t)
            left.append((xx - hw, yy))
            right.append((xx + hw, yy))
        c.poly(left + [(px + bd, py - ln)] + right[::-1], col)

    low, high = scales[0], scales[1]
    unit = "°F" if units.endswith("F") else "°C"
    keys = (("stroke", "One stroke = 5 minutes", "midnight at the bottom, noon at the top"),
            ("colour", "Colour = light of the sky", "night, twilight, low sun, day, cloud"),
            ("length", "Length = temperature", f"{temp_shown(low, units)} to {temp_shown(high, units)} {unit}"),
            ("bend", "Bend = wind", "upright in a calm, bent over in a gale"),
            ("dots", "Dots = rain, snow, stars", "blue, white, and small on clear nights"),
            ("inside", "Inside = power", "sun (yellow), what the house used (line)"),
            ("ring", "On the ring = events", "warning, critical problem, message"),
            ("gap", "Grey stub = no data", "never a guess"))
    for k, i in enumerate(rows):
        kind, head, sub = keys[i]
        yy = y + k * row
        base = yy + 40
        if kind == "stroke":
            for j in range(5):
                feather(x + 10 + j * 12, base, 34, 3, DAY_LOW)
        elif kind == "colour":
            for j, col in enumerate((NIGHT, DUSK, ROSE, GOLD, DAY_LOW, OVERCAST_DAY)):
                feather(x + 6 + j * 11, base, 34, 0, col)
        elif kind == "length":
            for j, ln in enumerate((14, 20, 27, 34, 41)):
                feather(x + 10 + j * 12, base, ln, 0, DAY_HIGH)
        elif kind == "bend":
            for j, bd in enumerate((0, 3, 7, 12, 17)):
                feather(x + 6 + j * 11, base, 36, bd, OVERCAST_DAY)
        elif kind == "dots":
            for j, col in enumerate((wx.RAIN, wx.RAIN, SNOW_C, SNOW_C)):
                c.circle(x + 10 + j * 13, base - 26 + (j % 2) * 9, 2.6, fill=col)
            c.circle(x + 62, base - 30, 1.8, fill=STAR_C)
            c.circle(x + 56, base - 12, 1.8, fill=STAR_C)
        elif kind == "inside":
            for j, ln in enumerate((8, 16, 24, 28, 24, 15, 6)):
                c.rect(x + 6 + j * 8, base - 36, 6, ln, wx.SUN)
            c.line([(x + 6, base - 24), (x + 22, base - 26), (x + 38, base - 18), (x + 62, base - 8)], wx.HUMID,
                   width=2.2)
        elif kind == "ring":
            c.line([(x + 2, base - 16), (x + 66, base - 16)], wx.CARD_EDGE, width=2)
            c.line([(x + 10, base - 16), (x + 26, base - 16)], wx.AMBER, width=6, round_cap=False)
            P.sev_glyph(c, x + 10, base - 16, 15, "warn", wx.BG)
            c.line([(x + 34, base - 16), (x + 48, base - 16)], wx.RED, width=6, round_cap=False)
            P.sev_glyph(c, x + 34, base - 16, 15, "crit", wx.BG)
            c.circle(x + 60, base - 16, 5.5, fill=wx.TXT)
        else:
            for j in range(5):
                c.rect(x + 8 + j * 12, base - 30, 6, 22, None, outline=wx.UNKNOWN, width=1.3)
        c.text(x + 86, yy + 20, head, 20, wx.TXT)
        c.text(x + 86, yy + 43, sub, 15, wx.LABEL)


def _day_words(iso: str) -> tuple[str, str]:
    d = date.fromisoformat(iso)
    return WEEKDAYS[d.weekday()], f"{d.day} {MONTHS[d.month - 1]}"


class DayPictureScene(P.PartsScene):
    wants_home = True

    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", hour_format: str = "24h", tz: str = "",
                 server_tz: str = "UTC", day: int = 0, keep_days: int = 6, temp_min: float = -10.0,
                 temp_max: float = 35.0, power_max: float = 7.0, **kw: Any) -> None:
        super().__init__(w, h, **{k: v for k, v in kw.items() if k != "inputs"})
        self.source, self.title, self.hour_format = str(source), str(title), hour_format
        self.tz = tz or server_tz or "UTC"
        self.day, self.keep = int(day), int(keep_days)
        self.scales = (float(temp_min), float(temp_max), float(power_max))
        self._record: tuple[DL.DayData, ...] = ()
        self._home: tuple[float, float] | None = None

    def set_record(self, record: tuple[DL.DayData, ...]) -> None:
        self._record = record
        self._model_key = None

    def set_home(self, home: tuple[float, float] | None) -> None:
        self._home = home
        self._model_key = None

    def model(self, view: Any, t: float) -> Hashable:
        now = datetime.fromtimestamp(int(t // 60) * 60, DL.zone(self.tz))
        if view is None:
            why = "source not found"
        elif view.status.state.value != "fresh":
            why = "no current data from " + self.source
        else:
            why = ""
        return int(now.timestamp()), why, self._record, self._home, self.alert

    # ---- parts
    def parts(self, model: Any) -> list:
        minute, why, record, home, alert = model
        now = datetime.fromtimestamp(minute, DL.zone(self.tz))
        by_date = {d.date: d for d in record}
        units = record[0].units[0] if record else "°C"
        ago = date.fromordinal(now.date().toordinal() - self.day).isoformat()
        empty = bool(self.day) and ago not in by_date
        head = (minute, why, empty, alert if self.alerts else None)
        out = [("head", (0, 0, 1920, 100), head, lambda c: self._head(c, now, why, alert, empty)),
               ("foot", (0, 1044, 1920, 36), home is None, lambda c: self._foot(c, home))]
        if self.day:
            kept = by_date.get(ago)
            out.append(("kept", (28, 100, 1008, 944), (kept, home), lambda c: self._kept_ring(c, kept, home)))
            out.append(("facts", (1060, 100, 860, 944), (kept, ago), lambda c: self._kept_facts(c, kept, ago)))
            return out
        today = by_date.get(now.date().isoformat())
        back = [by_date.get(date.fromordinal(now.date().toordinal() - k).isoformat())
                for k in range(1, self.keep + 1)]
        yesterday = back[0] if back else None
        week = tuple(d for d in back[1:] if d is not None)[:WEEK_SHOWN]
        out += [
            ("today", (28, 100, 920, 944), (today, home), lambda c: self._today(c, today, home)),
            ("yesterday", (960, 100, 496, 564), (yesterday, home), lambda c: self._yesterday(c, yesterday, home)),
            ("legend", (1464, 100, 456, 564), units,
             lambda c: (c.caps(1478, 132, "How to read it", 17), legend(c, 1478, 150, units, self.scales, range(8)))),
            ("week", (960, 668, 960, 372), (week, home), lambda c: self._week(c, week, home))]
        return out

    def _head(self, c: wx.C, now: datetime, why: str, alert: tuple, empty: bool = False) -> None:
        title = self.title or ("A day as a picture" if self.day else "Today as a picture")
        clock = P.clock_label(now, self.hour_format)
        weekday, day_month = ("", "") if self.day else (WEEKDAYS[now.weekday()], f"{now.day} {MONTHS[now.month - 1]} {now.year}")
        right = c.clock_block(clock, weekday, day_month, 56, 32, 56) - 24
        if self.alerts:
            crit, warn, _muted, unknown = alert
            for level, n, word in (("unknown", unknown, "unknown"), ("warn", warn, "warning"), ("crit", crit, "critical")):
                if n:
                    right -= P.badge(c, right, 42, level, f"{n} {word}" + ("s" if word == "warning" and n > 1 else ""),
                                     15, anchor="r") + 10
        title = P.fit(c, title, 40, 640, True)
        c.text(32, 54, title, 40, wx.TXT, bold=True)
        x = 32 + c.tw(title, 40, True) + 20
        live = not empty if self.day else not why
        col = wx.LIVE if live else wx.UNKNOWN
        c.circle(x + 7, 40, 7, fill=col)
        if not live:
            c.circle(x + 7, 40, 3.5, fill=wx.BG)
        wl = c.caps(x + 22, 47, ("Empty" if empty else "Kept") if self.day else "Painting" if live else "Stale", 16, col)
        info = f"finished at midnight  ·  day {self.day} of {max(self.keep, self.day)} kept" if self.day \
            else why or "a stroke every 5 minutes  ·  finished at midnight"
        start = x + 22 + wl + 18
        c.text(start, 48, P.fit(c, info, 18, right - start), 18, wx.LABEL)

    def _foot(self, c: wx.C, home: Any) -> None:
        P.footer(c, "Painted from the wall's own data and the clock  ·  the same data always gives the same picture"
                 + ("" if home is not None else "  ·  the source gives no place: colour shows cloud only"))

    def _today(self, c: wx.C, day: DL.DayData | None, home: Any) -> None:
        if day is None:
            c.text(486, 578, "nothing recorded yet", 28, wx.SOFT, anchor="ms")
            return
        weekday, day_month = _day_words(day.date)
        ring(c, 486, 578, 0.97, day, self.tz, home, self.scales, hour_format=self.hour_format, now=True,
             centre=("today", weekday, day_month))
        parts = summary(day)
        if parts:
            c.caps(40, 944, "So far", 15)
            for k, part in enumerate(parts[:3]):
                c.text(40, 976 + k * 29, P.fit(c, part, 22, 240), 22, wx.SOFT)

    def _yesterday(self, c: wx.C, day: DL.DayData | None, home: Any) -> None:
        c.caps(980, 132, "Yesterday", 17)
        if day is None:
            c.text(1196, 380, "nothing kept yet", 24, wx.LABEL, anchor="ms")
            return
        d = date.fromisoformat(day.date)
        ring(c, 1196, 372, 0.50, day, self.tz, home, self.scales, hours=False,
             centre=("", f"{WEEKDAYS[d.weekday()][:3]} {d.day}", ""))
        c.text(1196, 628, P.fit(c, "  ·  ".join(summary(day)) or "no data", 21, 470), 21, wx.LABEL, anchor="ms")

    def _week(self, c: wx.C, week: tuple, home: Any) -> None:
        if not week:
            return
        c.caps(980, 700, "The days before", 17)
        c.caps(1888, 700, f"kept for {self.keep} days", 13, wx.DIM, anchor="r", bold=False)
        first, pitch, s = (1070, 182, 0.265) if len(week) <= 5 else (1046, 156, 0.22)
        for k, day in enumerate(week):
            x = first + k * pitch
            ring(c, x, 850, s, day, self.tz, home, self.scales, hours=False)
            d = date.fromisoformat(day.date)
            c.text(x, 1010, f"{WEEKDAYS[d.weekday()][:3]} {d.day}", 22, wx.SOFT, anchor="ms")

    def _kept_ring(self, c: wx.C, day: DL.DayData | None, home: Any) -> None:
        if day is None:
            c.text(520, 578, "nothing kept for that day", 28, wx.SOFT, anchor="ms")
            return
        weekday, day_month = _day_words(day.date)
        ring(c, 520, 578, 1.0, day, self.tz, home, self.scales, hour_format=self.hour_format,
             centre=("", weekday, day_month))

    def _kept_facts(self, c: wx.C, day: DL.DayData | None, iso: str) -> None:
        x = 1080
        weekday, day_month = _day_words(iso)
        c.text(x - 3, 222, P.fit(c, f"{weekday} {day_month}", 60, 810, True), 60, wx.TXT, bold=True)
        c.text(x, 268, iso[:4], 30, wx.LABEL)
        c.caps(x, 656, "How to read it", 17)
        units = day.units[0] if day else "°C"
        legend(c, x, 676, units, self.scales, range(4), row=62)
        legend(c, x + 410, 676, units, self.scales, range(4, 8), row=62)
        if day is None:
            return
        f = facts(day)
        cols = []
        if f["temp"]:
            u = day.units[0]
            cols.append((f"{temp_shown(f['temp'][0], u)} to {temp_shown(f['temp'][1], u)}",
                         f"{'°F' if u.endswith('F') else '°C'} outside"))
        if f["kwh"] is not None:
            cols.append((f"{f['kwh']:.1f}", "kWh from the sun"))
        if f["wet"] is not None:
            cols.append((f"{f['wet'] // 60} h {f['wet'] % 60:02d}", "rain or snow") if f["wet"] else ("dry", "all day"))
        if f["wind"] is not None:
            value, unit = wind_shown(f["wind"], day.units[1])
            cols.append((value, f"{unit} top wind"))
        xx = float(x)
        for value, label in cols:
            c.text(xx, 372, value, 50, wx.TXT)
            c.text(xx, 404, label, 19, wx.LABEL)
            xx += max(c.tw(value, 50), c.tw(label, 19)) + 36
        y = 470.0
        tz = DL.zone(self.tz)
        rows = day.problems if len(day.problems) <= 4 else day.problems[:3]
        for _i0, _i1, level, sid, a, b in rows:
            P.sev_glyph(c, x + 13, y - 8, 24, level, wx.BG)
            span = " to ".join(P.clock_label(datetime.fromtimestamp(v, tz), self.hour_format) for v in (a, b))
            used = c.text(x + 38, y, span, 24, wx.SOFT)
            text = sid + (": no data" if level == "unknown" else "")
            c.text(x + 38 + used + 18, y, P.fit(c, text, 24, 780 - used - 56), 24, wx.TXT)
            y += 40
        if len(day.problems) > len(rows):
            c.text(x + 38, y, f"+{len(day.problems) - len(rows)} more", 24, wx.LABEL)
            y += 40
        if not day.problems:
            P.sev_glyph(c, x + 13, y - 8, 24, "ok", wx.BG)
            c.text(x + 38, y, "no problems all day", 24, wx.SOFT)
            y += 40
        n = len(day.messages)
        if n:
            c.circle(x + 13, y - 8, 7, fill=wx.TXT)
            c.text(x + 38, y, f"messages on the wall at {n} " + ("times" if n > 1 else "time"), 24, wx.SOFT)
