"""The "Seismograph" page (#826, scene ``seismo``): a paper drum of the last hours (48 lines, the newest at the
bottom, the live one growing at its right end) with the ground now, the earthquakes of a ``hazards`` source and how
busy each hour was at the right. The values come from ``render/seismomodel.py``. Pillow only, no I/O.

Never an alarm: no amber, no red, no severity; only a silent sensor is shown as such."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Hashable

from ttywall.render import seismomodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import zone

PEN, ODD, EVEN = wx.COLD, (128, 178, 226), wx.SOFT      # the live head, lines of odd and of even hours
PAPER = (15, 19, 27)
ROWS = 48
PX0, PX1, PY0, PY1 = 128, 1242, 220, 1006              # the drum's lines
DY = (PY1 - PY0) / (ROWS - 1)
CLIP = 2.4 * DY                                        # loud minutes clip softly here
SPLIT = PY1 - 3 * DY                                   # below: drawn again as the live line grows
TAGS = 4                                               # the strongest earthquakes that get a tag on the drum


class SeismoScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "UTC",
                 hour_format: str = "inherit", hours: int = 12, gain: float = 0.0, hazards: str = "",
                 **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Seismograph"
        self.tz_name = str(tz)
        self.tz = zone(self.tz_name)
        self.hour_format = "12h" if hour_format == "12h" else "24h"
        self.hours = int(hours)
        self.line_s = self.hours * 3600 / ROWS                 # 450, 900 or 1800 s
        self.gain = float(gain)
        self.hazards = str(hazards)
        self._quake_view: Any = None
        s = min(self.size[0] / wx.REF_W, self.size[1] / wx.REF_H)
        self.cols = max(200, round((PX1 - PX0) * s))           # one column per pixel of the line
        self._cache: dict[tuple, list] = {}

    def set_companions(self, views: dict[str, Any]) -> None:
        self._quake_view = views.get("hazards")
        self._model_key = None

    def _when(self, t: float) -> datetime:
        return datetime.fromtimestamp(t, self.tz)

    def _time(self, t: float) -> str:
        return P.clock_label(self._when(t), self.hour_format)

    # ---- the model
    def _line(self, drum: tuple, start: float) -> list:
        """The columns of one line, kept while the pieces of the drum under it stay the same."""
        under = tuple(tr for tr in drum if tr.t0 < start + self.line_s and tr.t0 + len(tr) * tr.step > start)
        key = (start, under)
        got = self._cache.get(key)
        if got is None:
            got = self._cache[key] = M.columns(under, start, start + self.line_s, self.cols)
        return got

    def _gain(self, lines: list) -> float:
        """Units of the picture per count: fixed by the ``gain`` option, else from the usual width of the finished
        lines, in steps of a factor 1.4 so that the drum is not drawn anew all the time."""
        if self.gain:
            return DY / self.gain
        spans = sorted(c[1] - c[0] for row in (lines[:-1] if any(lines[:-1]) else lines) for c in (row or ())[::7] if c)
        if not spans:
            return 1.0
        usual = max(spans[len(spans) // 2] / 2, 0.5)
        return 2.0 ** (round(math.log2(0.13 * DY / usual) * 2) / 2)

    def model(self, view: Any, t: float) -> Hashable:
        m = M.model(view)
        live_start = math.floor(t / self.line_s) * self.line_s
        starts = [live_start - (ROWS - 1 - i) * self.line_s for i in range(ROWS)]
        lines = [self._line(m.drum, s) if m.heard else None for s in starts]
        keep = {(s, tuple(tr for tr in m.drum if tr.t0 < s + self.line_s and tr.t0 + len(tr) * tr.step > s))
                for s in starts}
        self._cache = {k: v for k, v in self._cache.items() if k in keep}
        quakes, listed = (), ""
        if self.hazards:
            qv = self._quake_view
            if qv is None:
                listed = "the earthquake source was not found"
            else:
                listed = "" if qv.status.state.value == "fresh" else "the list is not current"
                quakes = tuple(q for q in M.quakes(qv) if starts[0] <= q.due <= t)
        return (m, live_start, self._gain(lines), quakes, listed, int(t))

    # ---- parts
    def parts(self, model: Any) -> list:
        m, live_start, gain, quakes, listed, now = model
        starts = [live_start - (ROWS - 1 - i) * self.line_s for i in range(ROWS)]
        lines = [self._line(m.drum, s) if m.heard else None for s in starts]
        tags = tuple(sorted(sorted(quakes, key=lambda q: -q.mag)[:TAGS], key=lambda q: q.due))
        done = tuple(tr for tr in m.drum if tr.t0 + len(tr) * tr.step <= live_start)
        head = int((now - live_start) / self.line_s * (PX1 - PX0))
        top_key = (live_start, gain, done, tags, m.heard)
        low_key = (top_key, tuple(lines[-1] or ()) if m.heard else (), head, m.reason)
        strong = tuple(sorted(sorted(quakes, key=lambda q: -q.mag)[:2], key=lambda q: q.due))
        peak = M.peak_today(m, self.tz_name, now)
        age = max(0, int(now - m.last)) if m.last else -1
        busy = tuple(M.hours(m, self.tz_name, now, self.hours + 1))

        def drum(c: wx.C) -> None:
            self._drum(c, m, starts, lines, gain, tags, now)

        drum.overlap = True  # type: ignore[attr-defined]
        return [
            ("head", (0, 0, 1920, 116), (m.reason, m.station, m.channel, m.rate, age, now // 60, m.value(m.now),
                                         self._quietest(busy), len(quakes), strong),
             lambda c: self._head(c, m, age, busy, quakes, strong, now)),
            ("drum.top", (32, 124, 1240, int(SPLIT) - 124), top_key, drum),
            ("drum.low", (32, int(SPLIT), 1240, 1040 - int(SPLIT)), low_key, drum),
            ("now", (1288, 124, 600, 162), (m.reason, m.heard, m.unit, m.value(m.now), m.usual),
             lambda c: self._now_card(c, m)),
            ("live", (1288, 286, 600, 168), (m.reason, m.live, m.word, peak, m.unit, m.scale),
             lambda c: self._live_card(c, m, peak)),
            ("quakes", (1288, 470, 600, 330), (strong, len(quakes), listed, self.hazards),
             lambda c: self._quake_card(c, strong, len(quakes), listed)),
            ("busy", (1288, 816, 600, 224), (m.reason, tuple((h, None if v is None else m.value(v)) for _, h, v in busy)),
             lambda c: self._busy_card(c, m, busy)),
            ("foot", (0, 1048, 1920, 32), bool(self.hazards), lambda c: self._foot(c)),
        ]

    @staticmethod
    def _quietest(busy: tuple) -> int | None:
        """The hour of the day with the lowest value among the full hours."""
        got = [(v, h) for _, h, v in busy[:-1] if v is not None]
        return min(got)[1] if got else None

    def _hour(self, hour: int) -> str:
        return f"{hour:02d}" if self.hour_format == "24h" else f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"

    def _head(self, c: wx.C, m: M.Model, age: int, busy: tuple, quakes: tuple, strong: tuple, now: float) -> None:
        when = self._when(now // 60 * 60)
        info = ["own sensor"]
        name = ", ".join(x for x in (f"station {m.station}" if m.station else "", m.channel) if x)
        if name:
            info.append(name)
        if not m.reason:
            info += [f"{m.rate:.0f} samples a second", f"{age} s ago"]
        elif m.last:
            info = [*info, f"no data since {self._time(m.last)}"]
        else:
            info.append(m.reason)
        strip = []
        if m.heard:
            strip.append(f"GROUND NOW {'–' if m.reason else m.amount(m.now)}")
            q = self._quietest(busy)
            if q is not None:
                strip.append(f"QUIETEST HOUR {self._hour(q)}")
            if self.hazards:
                strip.append(f"EARTHQUAKES ON THE DRUM {len(quakes)}")
            strip += [f"M {x.mag:.1f} {x.place.upper()} {self._time(x.due)}" for x in strong]
        else:
            strip.append(m.reason.upper())
        P.header(c, self.title, P.clock_label(when, self.hour_format), f"{when:%A}", f"{when.day} {when:%B %Y}",
                 live=not m.reason, info="  ·  ".join(info), strip="   ".join(strip),
                 alarms=[("unknown", "sensor silent")] if m.reason and m.heard else [], quiet="")

    def _drum(self, c: wx.C, m: M.Model, starts: list, lines: list, gain: float, tags: tuple, now: float) -> None:
        minutes = self.line_s / 60
        P.card(c, 32, 124, 1240, 916, f"The last {self.hours} hours",
               f"one line = {minutes:g} minutes  ·  newest at the bottom")
        c.rect(PX0 - 8, PY0 - 22, PX1 - PX0 + 16, PY1 - PY0 + 44, PAPER, r=8)
        ticks = {450: 7.5, 900: 15, 1800: 30}[int(self.line_s)]
        steps = int(ticks / {450: 0.5, 900: 1, 1800: 2}[int(self.line_s)])
        for i in range(steps + 1):
            xx = PX0 + (PX1 - PX0) * i / steps
            major = i % (steps // 3) == 0
            c.rect(xx - 0.75, PY0 - 22, 1.5, PY1 - PY0 + 44, (34, 42, 56) if major else (24, 30, 41))
            if major:
                v = ticks * i / steps
                c.text(xx, PY0 - 32, "0" if not i else f"{v:g} min", 17, wx.LABEL, anchor="rs" if i == steps else "ms")
        labelled = max(1, round(3600 / self.line_s))
        for r, start in enumerate(starts):
            yy = PY0 + r * DY
            when = self._when(start)
            hourly = when.minute * 60 + when.second < self.line_s and (labelled > 2 or self.hours < 24
                                                                       or when.hour % 2 == 0)
            if hourly:
                c.text(PX0 - 20, yy, P.clock_label(when.replace(minute=0), self.hour_format, short=self.hour_format == "12h"),
                       19, wx.SOFT, anchor="rm", bold=True)
            else:
                c.rect(PX0 - 16, yy - 0.75, 6, 1.5, wx.DIM)
        if not m.heard:
            c.text((PX0 + PX1) / 2, 580, P.fit(c, m.reason.capitalize(), 44, PX1 - PX0 - 80, True), 44, wx.TXT,
                   bold=True, anchor="ms")
            c.text((PX0 + PX1) / 2, 628, "Set the device's datacast to this server and the source's UDP port.", 24,
                   wx.LABEL, anchor="ms")
            return
        top, bottom = c.oy - CLIP - 4, c.oy + c.size[1] + CLIP + 4
        step = (PX1 - PX0) / self.cols
        width = max(1, c.p(1.15))
        for r, row in enumerate(lines):
            yy = PY0 + r * DY
            if row is None or not top <= yy <= bottom:
                continue
            col = ODD if self._when(starts[r]).hour % 2 else EVEN
            run: list = []
            for i, v in enumerate([*row, None]):
                if v is None:
                    if len(run) > 1:
                        c.d.line(run, fill=col, width=width)
                    run = []
                    continue
                x = PX0 + (i + 0.5) * step
                a, b = (yy - CLIP * math.tanh(value * gain / CLIP) for value in v)
                if i % 2:
                    a, b = b, a
                run += [c.pt(x, a), c.pt(x, b)]
        # the pen: at the newest sample, grey when the sensor is silent
        if starts[-1] <= m.last:
            xx = PX0 + (PX1 - PX0) * min(1.0, (m.last - starts[-1]) / self.line_s)
            c.circle(xx, PY1, 7, fill=wx.UNKNOWN if m.reason else PEN, outline=PAPER, width=2)
            if not m.reason:
                w = c.tw("NOW", 14, True) + 24
                at = xx + 14 if xx + 14 + w < PX1 else xx - 14 - w
                c.rect(at, PY1 - 13, w, 26, wx.TXT, r=13)
                c.text(at + w / 2, PY1, "NOW", 14, P.INK, anchor="mm", bold=True)
        # earthquakes: where their first waves are due
        taken: list[tuple[float, float, float]] = []
        for q in tags:
            r = int((q.due - starts[0]) // self.line_s)
            if not 0 <= r < ROWS:
                continue
            xx = PX0 + (PX1 - PX0) * ((q.due - starts[r]) / self.line_s)
            yy = PY0 + r * DY
            far = "" if q.km is None else f"  ·  {q.km:,} km away".replace(",", " ")
            place = P.fit(c, q.place, 17, 420, True)
            lab = f"M {q.mag:.1f}  ·  {place}{far}"
            w = c.tw(lab, 17, True) + 26
            bx = xx - 14 if xx - 14 + w < PX1 else xx + 14 - w
            bx = max(PX0, min(bx, PX1 - w))
            by = yy - 58 if yy - 58 >= PY0 - 16 else yy + 28
            for _ in range(6):                                   # not over an earlier tag
                if not any(abs(by - y) < 34 and bx < x1 and x0 < bx + w for x0, x1, y in taken):
                    break
                by += 34
            taken.append((bx, bx + w, by))
            end = yy - 8 if by < yy else yy + 8
            c.line([(xx, by + 30 if by < yy else by), (xx, end)], P.CYAN, width=2.5, round_cap=False)
            d = -9 if by < yy else 9
            c.poly([(xx - 6, end + d), (xx + 6, end + d), (xx, end - d / 9 * 1)], P.CYAN)
            c.rect(bx, by, w, 30, PAPER, r=8, outline=P.CYAN, width=2)
            c.text(bx + 13, by + 15, lab, 17, wx.TXT, anchor="lm", bold=True)

    def _now_card(self, c: wx.C, m: M.Model) -> None:
        P.card(c, 1288, 124, 600, 330, "Ground now", "last 60 seconds  ·  up and down")
        value = "–" if m.reason or m.now is None else m.value(m.now)
        room = 340 if m.usual else 440
        size = min(104, c.fit(value, 104, room - 90))
        w = c.text(1316, 274, value, size, wx.DIM if value == "–" else wx.TXT)
        if value != "–":
            c.text(1316 + w + 12, 274, m.unit, 34 if m.unit != "counts" else 26, wx.LABEL)
        if m.usual:
            c.text(1860, 242, "usual at this hour", 18, wx.LABEL, anchor="rs")
            c.text(1860, 274, f"{m.value(m.usual[0])} to {m.value(m.usual[1])}", 28, wx.SOFT, anchor="rs")

    def _live_card(self, c: wx.C, m: M.Model, peak: tuple | None) -> None:
        P.card(c, 1288, 124, 600, 330)                       # the lower part of the card above
        x0, x1, mid = 1316, 1860, 338
        c.rect(x0, mid - 46, x1 - x0, 92, PAPER, r=8)
        c.rect(x0, mid - 0.75, x1 - x0, 1.5, (34, 42, 56))
        if m.live is not None and not m.reason:
            lo, hi = m.live.values()
            got = [max(-a, b) for a, b in zip(lo, hi) if a <= b]
            top = max(max(got, default=1), 1)
            n = len(lo)
            run: list = []
            for i in range(n + 1):
                if i == n or lo[i] > hi[i]:
                    if len(run) > 1:
                        c.d.line(run, fill=PEN, width=max(1, c.p(1.8)))
                    run = []
                    continue
                x = x0 + (x1 - x0) * i / (n - 1)
                a, b = mid - lo[i] / top * 42, mid - hi[i] / top * 42
                run += [c.pt(x, b if i % 2 else a), c.pt(x, a if i % 2 else b)]
        elif m.heard:
            c.text((x0 + x1) / 2, mid - 10, "no live signal", 22, wx.LABEL, anchor="ms")
        c.text(x0, 406, "60 s ago", 17, wx.LABEL)
        c.text(x1, 406, "now", 17, wx.TXT, anchor="rs", bold=True)
        if m.word and not m.reason:
            c.text((x0 + x1) / 2, 406, f"{m.word} now", 20, wx.TXT, anchor="ms", bold=True)
        if peak is not None:
            c.text(x0, 436, P.fit(c, f"today's peak {m.amount(peak[0])} around {self._time(peak[1])}", 20, x1 - x0), 20,
                   wx.SOFT)

    def _quake_card(self, c: wx.C, strong: tuple, count: int, listed: str) -> None:
        note = "" if not self.hazards else listed or (f"the {len(strong)} strongest of {count}" if count > len(strong)
                                                      else "USGS list")
        P.card(c, 1288, 470, 600, 330, "Earthquakes on the drum", note or None)
        if not strong:
            if not self.hazards:
                a, b = "No earthquake list", "Choose a hazards source in the page's settings."
            elif listed:
                a, b = "Earthquakes not known", listed.capitalize() + "."
            else:
                a, b = "None listed", f"Nothing in the list reached the last {self.hours} hours."
            c.text(1316, 570, a, 34, wx.TXT, bold=True)
            c.text(1316, 612, P.fit(c, b, 22, 548), 22, wx.LABEL)
            return
        for n, q in enumerate(strong):
            ry = 532 + n * 132
            if n:
                c.rect(1316, ry - 7, 544, 1.5, wx.CARD_EDGE)
            c.caps(1318, ry + 26, "magnitude", 13, wx.LABEL, bold=False)
            c.text(1316, ry + 98, f"{q.mag:.1f}", 76, wx.TXT)
            c.text(1478, ry + 44, P.fit(c, q.place, 34, 382, True), 34, wx.TXT, bold=True)
            far = "distance not known" if q.km is None else f"{q.km:,} km away".replace(",", " ")
            c.text(1478, ry + 78, P.fit(c, f"{far}  ·  {self._time(q.at)}", 22, 382), 22, wx.SOFT)
            if q.km is not None:
                mins = (q.due - q.at) / 60
                late = f"{mins:.0f} min later" if mins >= 1 else f"{q.due - q.at:.0f} s later"
                c.text(1478, ry + 108, P.fit(c, f"waves due here {self._time(q.due)}, {late}", 19, 390), 19, P.CYAN)

    def _busy_card(self, c: wx.C, m: M.Model, busy: tuple) -> None:
        P.card(c, 1288, 816, 600, 224, "How busy the ground was", "per hour")
        got = [v for _, _, v in busy if v is not None]
        if not got:
            c.text(1316, 930, "Nothing heard yet", 26, wx.LABEL)
            return
        x0, x1, y0, y1 = 1318, 1858, 890, 996
        bw = (x1 - x0) / len(busy)
        top = max(got) or 1.0
        quiet = min(((v, i) for i, (_, _, v) in enumerate(busy[:-1]) if v is not None), default=(0, -1))[1]
        every = 1 if len(busy) <= 14 else 3
        for i, (_, hour, v) in enumerate(busy):
            last = i == len(busy) - 1
            x = x0 + i * bw
            if v is not None:
                bh = max(3, (y1 - y0) * v / top)
                col = PEN if last and not m.reason else wx.TXT if i == quiet else wx.mix(ODD, wx.CARD, 0.35)
                c.rect(x + bw * 0.08, y1 - bh, bw * 0.84, bh, col, r=min(4, bw * 0.2))
            if i % every == 0 or i == quiet and every == 1:
                strong = i == quiet or last
                c.text(x + bw / 2, y1 + 24, f"{hour:02d}" if self.hour_format == "24h" else f"{hour % 12 or 12}", 17,
                       wx.TXT if strong else wx.LABEL, anchor="ms", bold=strong)
        if quiet >= 0:
            v = busy[quiet][2]
            lab = f"quietest  {m.amount(v)}"
            w = c.tw(lab, 18, True)
            cx = min(max(x0 + quiet * bw + bw / 2, x0 + w / 2), x1 - w / 2)
            # above the quiet bar and above any taller bar the words would cross
            under = [b[2] for i, b in enumerate(busy) if b[2] is not None
                     and x0 + (i + 0.92) * bw > cx - w / 2 and x0 + (i + 0.08) * bw < cx + w / 2]
            yy = max(880, y1 - (y1 - y0) * max(under, default=v) / top - 8)
            c.rect(cx - w / 2 - 6, yy - 18, w + 12, 24, wx.CARD, r=6)
            c.text(cx, yy, lab, 18, wx.TXT, anchor="ms", bold=True)

    def _foot(self, c: wx.C) -> None:
        notes = ["Trace: your own Raspberry Shake, read from its local data stream (hobby instrument)"]
        if self.hazards:
            notes.append("earthquake list: USGS Earthquake Hazards Program, times on the drum worked out from the distance")
        notes.append("a recording, never an earthquake warning")
        P.footer(c, "  ·  ".join(notes))
