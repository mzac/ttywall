"""The "Birds heard today" page (#819): ``graphics: {scene: birds, source}``. The latest bird large, the day as a band
of colour (detections per 10 minutes, one colour per species, with the sunrise when the source has a place) and species
by hour. It reads ``render/birdsmodel.py`` only. The bird is one plain drawing tinted with the species' colour: no
photographs, no species likeness. Pillow only, no I/O."""
from __future__ import annotations

from typing import Any, Hashable

from ttywall.render import birdsmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

# species colours, given by today's rank: identity, never a state
HUES = (wx.mix(wx.SUN, wx.LABEL, 0.5), wx.COLD, wx.SUN, wx.HOT, wx.HUMID, wx.mix(wx.RAIN, wx.CARD, 0.2),
        wx.mix(wx.HOT, wx.PRESS, 0.5), wx.mix(wx.mix(wx.GOOD, wx.SUN, 0.5), wx.LABEL, 0.3), wx.PRESS)
OTHER = wx.LABEL
NIGHT, TWILIGHT, DAY = wx.mix(wx.BG, wx.RAIN, 0.02), wx.mix(wx.BG, wx.RAIN, 0.1), wx.mix(wx.BG, wx.RAIN, 0.18)
CELL = wx.mix(wx.CARD, wx.TRACK, 0.5)
CARD_LATEST = (32, 124, 600, 330)
CARD_TODAY = (32, 470, 600, 220)
CARD_NEW = (32, 706, 600, 334)
BAND = (648, 124, 1240, 436)
GRID = (648, 576, 1240, 464)
ROWS = 10
HALF = 131                  # the band's half height at the busiest 10 minutes


def hue(rank: int) -> tuple[int, int, int]:
    return HUES[rank] if rank < len(HUES) else OTHER


def bird(c: wx.C, cx: float, cy: float, s: float, col: tuple) -> None:
    """A plain small bird, facing right, and the arcs of its call."""
    dark = wx.mix(col, wx.BG, 0.28)
    c.poly([(cx - s * 0.30, cy + s * 0.02), (cx - s * 0.78, cy + s * 0.20), (cx - s * 0.74, cy + s * 0.32),
            (cx - s * 0.2, cy + s * 0.2)], dark)
    c.line([(cx - s * 0.02, cy + s * 0.24), (cx - s * 0.06, cy + s * 0.5)], wx.SOFT, width=s * 0.03)
    c.line([(cx + s * 0.10, cy + s * 0.24), (cx + s * 0.08, cy + s * 0.5)], wx.SOFT, width=s * 0.03)
    c.ellipse(cx, cy, s * 0.42, s * 0.30, fill=col)
    c.circle(cx + s * 0.34, cy - s * 0.22, s * 0.20, fill=col)
    c.poly([(cx + s * 0.50, cy - s * 0.30), (cx + s * 0.76, cy - s * 0.20), (cx + s * 0.50, cy - s * 0.14)], wx.SOFT)
    c.poly([(cx - s * 0.30, cy - s * 0.06), (cx + s * 0.12, cy - s * 0.10), (cx + s * 0.02, cy + s * 0.14),
            (cx - s * 0.42, cy + s * 0.16)], dark)
    c.circle(cx + s * 0.38, cy - s * 0.26, s * 0.035, fill=P.INK)
    for k, r in enumerate((0.16, 0.27, 0.38)):
        c.arc(cx + s * 0.80, cy - s * 0.22, s * r, 50, 130, max(1.5, s * 0.03), wx.mix(col, wx.CARD, 0.25 + 0.2 * k))


def wrap_name(c: wx.C, name: str, sizes: tuple[float, float], room: float) -> tuple[list[str], float]:
    """A species name whole where possible: one line from ``sizes[0]`` down to 0.8 of it, else two lines of at most
    ``sizes[1]`` broken at a space or a hyphen."""
    size = c.fit(name, sizes[0], room, True)
    if size >= sizes[0] * 0.8:
        return [name], size
    cuts = [i + 1 for i, ch in enumerate(name) if ch in " -"]
    if cuts:
        i = min(cuts, key=lambda i: max(c.tw(name[:i].rstrip(), 30, True), c.tw(name[i:], 30, True)))
        two = [name[:i].rstrip(), name[i:]]
        size = max(28.0, min(sizes[1], *(c.fit(t, sizes[1], room, True) for t in two)))
        return [P.fit(c, t, size, room, True) for t in two], size
    return [P.fit(c, name, sizes[0] * 0.8, room, True)], sizes[0] * 0.8


def smooth(v: list[int]) -> list[float]:
    n = len(v)
    return [sum(v[max(0, i - 1):i + 2]) / (min(n, i + 2) - max(0, i - 1)) for i in range(n)]


def stack_order(species: tuple[M.Species, ...]) -> list[int]:
    """Ranks of the coloured species from the bottom of the band up: the earliest singers in the middle."""
    out: list[int] = []
    for n, i in enumerate(sorted(range(min(len(species), len(HUES))), key=lambda i: species[i].first)):
        out.insert(0, i) if n % 2 else out.append(i)
    return out


class BirdsScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", hour_format: str = "inherit",
                 **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Birds heard today"
        self.hour_format = hour_format

    def model(self, view: Any, t: float) -> Hashable:
        m = M.model(view, t)
        return m, m.hour_format if self.hour_format == "inherit" else self.hour_format, int(t // 60)

    def parts(self, model: Any) -> list:
        m, hf, minute = model
        now = minute * 60.0
        out = [("head", (0, 0, 1920, 116), (m, hf, minute), lambda c: self._head(c, m, hf, now)),
               ("foot", (0, 1048, 1920, 32), (), lambda c: P.footer(
                   c, "Detected by your own BirdNET-Go (BirdNET: Cornell Lab of Ornithology and Chemnitz University of "
                      "Technology)  ·  a machine's guess, wrong now and then  ·  ttywall receives no audio"))]
        if not m.day:
            out.append(("empty", (32, 124, 1856, 916), m.reason, lambda c: self._empty(c, m)))
            return out
        latest = m.latest
        rank = m.species.index(latest) if latest else 0
        blank = m.reason if not m.species else ""
        today = f"{M.local(now, m.tz):%Y-%m-%d}" == m.day
        out += [("latest", CARD_LATEST, (latest, rank, m.old, blank, hf, minute), lambda c: self._latest(c, m, hf, now)),
                ("today", CARD_TODAY, (m.species_count, m.detections, m.yesterday_firsts, m.old, today, minute),
                 lambda c: self._today(c, m, now, today)),
                ("new", CARD_NEW, (m.new, m.last_new, m.year, m.year_count, m.year_since, m.last_year_by_now, m.old,
                                   hf), lambda c: self._new(c, m, hf)),
                ("band", BAND, (m.species, m.rest, m.sun, m.yesterday, m.old, hf, minute),
                 lambda c: self._band(c, m, hf, now)),
                ("grid", GRID, (m.species, m.sun, m.species_count, m.old, hf, int(now // 3600), blank),
                 lambda c: self._grid(c, m, hf, now))]
        return out

    # ---- parts
    def _head(self, c: wx.C, m: M.Model, hf: str, now: float) -> None:
        when = M.local(now, m.tz)
        latest = m.latest
        info = ["detected by BirdNET-Go"]
        if m.day:
            info.append(f"sure {m.floor} % or more" if m.floor else "every detection counted")
        if latest and not m.old:
            info.append(M.ago(latest.last, now))
        bits = []
        if m.day and not m.species and m.sun and m.sun[1] is not None:
            bits = [f"SUNRISE {M.clock(m.sun[1], m.tz, hf)}"]
        if m.species:
            top = m.species[0]
            bits = [f"SPECIES {m.species_count}", f"DETECTIONS {m.detections}",
                    f"TOP {P.fit(c, top.name.upper(), 18, 330)} {top.count}",
                    f"LATEST {P.fit(c, latest.name.upper(), 18, 330)} {M.clock(latest.last, m.tz, hf)}"]
            if m.new:
                bits.append(f"NEW THIS YEAR {P.fit(c, m.new.name.upper(), 18, 330)}")
            if m.sun and m.sun[1] is not None:
                bits.append(f"SUNRISE {M.clock(m.sun[1], m.tz, hf)}")
        word, alarms = "Live", []
        if m.old or not m.day:
            word = "Stale" if m.old and m.day else "No data"
            alarms = [("unknown", m.old or m.reason)]
        P.header(c, self.title, P.clock_label(when, hf), f"{when:%A}", f"{when.day} {when:%B} {when.year}",
                 live=word == "Live", live_word=word, info="  ·  ".join(info), strip="   ".join(bits), alarms=alarms,
                 quiet="")

    def _empty(self, c: wx.C, m: M.Model) -> None:
        P.card(c, 32, 124, 1856, 916, "Birds heard today", level="unknown")
        P.sev_glyph(c, 960, 500, 60, "unknown")
        c.text(960, 600, P.fit(c, (m.reason or "waiting for data").capitalize(), 40, 1600, True), 40, wx.TXT,
               anchor="ms", bold=True)

    def _latest(self, c: wx.C, m: M.Model, hf: str, now: float) -> None:
        x, y, w, h = CARD_LATEST
        s = m.latest
        level = "unknown" if m.old else "ok"
        note = None if s is None else f"as of {M.clock(s.last, m.tz, hf)}" if m.old else M.ago(s.last, now)
        P.card(c, x, y, w, h, "Latest", note, level=level)
        if s is None:
            bird(c, x + 118, y + 180, 132, wx.DIM)
            words = "Nothing heard yet today" if not m.old else "Nothing heard so far"
            for i, line in enumerate((words[:13].strip(), words[13:].strip())):
                c.text(x + 290, y + 170 + i * 40, line, 28, wx.SOFT)
            return
        col = hue(m.species.index(s))
        bird(c, x + 118, y + 180, 132, col)
        room = w - 290 - 16
        lines, size = wrap_name(c, s.name, (58, 40), room)
        for i, line in enumerate(lines):
            c.text(x + 290, y + 150 - (len(lines) - 1 - i) * (size + 6), line, size, wx.TXT, bold=True)
        if s.sci and s.sci != s.name:
            c.text(x + 290, y + 186, P.fit(c, s.sci, 21, room), 21, wx.LABEL)
        when = M.clock(s.last, m.tz, hf)
        sure = "" if s.conf is None else f"{s.conf} % sure"
        size = 46 if hf != "12h" else 38
        used = c.text(x + 290, y + 246, when, size, wx.SOFT if m.old else wx.TXT)
        if sure:
            c.text(x + 290 + used + 16, y + 246, P.fit(c, sure, 24, room - used - 10), 24, wx.SOFT)
        c.text(x + 290, y + 290, f"{s.count} time{'' if s.count == 1 else 's'} today", 22, col, bold=True)

    def _today(self, c: wx.C, m: M.Model, now: float, today: bool) -> None:
        x, y, w, h = CARD_TODAY
        P.card(c, x, y, w, h, "Today", "since midnight", level="unknown" if m.old else "ok")
        species = str(m.species_count) if today else "–"
        found = str(m.detections) if today else "–"
        size = min(124.0, c.fit(species, 124, 190))
        used = c.text(x + 28, y + 162, species, size, wx.TXT if today else wx.DIM)
        c.text(x + 28 + used + 14, y + 162, "species", 34, wx.LABEL)
        c.text(x + 380, y + 126, found, c.fit(found, 60, 200), wx.TXT if today else wx.DIM)
        c.text(x + 380, y + 162, "detections", 24, wx.LABEL)
        if m.yesterday_firsts and today:
            d = M.local(now, m.tz)
            by_now = sum(1 for v in m.yesterday_firsts if v <= d.hour * 60 + d.minute)
            if by_now:
                c.text(x + 28, y + 198, f"yesterday {by_now} species at this hour", 19, wx.DIM)

    def _new(self, c: wx.C, m: M.Model, hf: str) -> None:
        x, y, w, h = CARD_NEW
        P.card(c, x, y, w, h, "New this year", f"first of {m.year}" if m.year else None,
               level="unknown" if m.old else "ok")
        if m.new:
            rank = next((i for i, s in enumerate(m.species) if s.name == m.new.name), len(HUES))
            bird(c, x + 92, y + 122, 92, hue(rank) if rank < len(HUES) else wx.COLD)
            lines, size = wrap_name(c, m.new.name, (44, 32), w - 216 - 20)
            for i, line in enumerate(lines):
                c.text(x + 216, y + 122 - (len(lines) - 1 - i) * (size + 6), line, size, wx.TXT, bold=True)
            times = f"{m.new.count} time{'' if m.new.count == 1 else 's'}"
            heard = f"first heard today {M.clock(m.new.first, m.tz, hf)}  ·  {times}"
            size = max(17.0, c.fit(heard, 21, w - 232))
            c.text(x + 216, y + 158, P.fit(c, heard, size, w - 232), size, wx.SOFT)
        else:
            c.text(x + 28, y + 100, "No new species today", 30, wx.SOFT)
            if m.last_new:
                c.text(x + 28, y + 146, P.fit(c, f"last new: {m.last_new[0]}, {M.month_day(m.last_new[1])}", 21, w - 56),
                       21, wx.LABEL)
        c.line([(x + 28, y + 196), (x + w - 28, y + 196)], wx.CARD_EDGE, width=1.5, round_cap=False)
        count = str(m.year_count)
        used = c.text(x + 28, y + 290, count, c.fit(count, 84, 170), wx.TXT)
        c.text(x + 28 + used + 12, y + 264, "species", 24, wx.SOFT)
        since = f"since {M.month_day(m.year_since)}" if m.year_since else f"so far in {m.year}"
        c.text(x + 28 + used + 12, y + 292, since, 20, wx.LABEL)
        if m.last_year_by_now is not None:
            c.text(x + 330, y + 250, "last year by now", 20, wx.LABEL)
            used = c.text(x + 330, y + 292, str(m.last_year_by_now), 40, wx.SOFT)
            came = M.month_day(m.new.last_year) if m.new else ""
            if came:
                c.text(x + 330 + used + 14, y + 292, P.fit(c, f"this one: {came}", 19, w - 330 - used - 30), 19,
                       wx.DIM)

    def _band(self, c: wx.C, m: M.Model, hf: str, now: float) -> None:
        X, Y, W, H = BAND
        P.card(c, X, Y, W, H)
        lo, hi = M.span(m)
        px0, px1 = X + 1, X + W - 1
        top, bot = Y + 1, Y + H - 44

        def fx(h: float) -> float:
            return px0 + (px1 - px0) * (min(hi, max(lo, h)) - lo) / (hi - lo)

        sun = [None if t is None else M.hour_of(t, m.tz) for t in m.sun] if m.sun else [None] * 4
        dawn, rise, sset, dusk = sun
        if rise is not None and sset is not None:
            a = lo if dawn is None else dawn
            b = hi if dusk is None else dusk
            for t0, t1, col in ((lo, a, NIGHT), (a, rise, TWILIGHT), (rise, sset, DAY), (sset, b, TWILIGHT),
                                (b, hi, NIGHT)):
                if t1 > t0:
                    c.rect(fx(t0), top, fx(t1) - fx(t0) + 1, bot - top, col)
            sky = DAY
        else:
            c.rect(px0, top, px1 - px0, bot - top, TWILIGHT)
            sky = TWILIGHT
        c.rect(X, Y, W, H, None, r=14, outline=wx.CARD_EDGE, width=1)
        mid = (top + bot) / 2 + 44
        n_bin = 60 // M.BIN_MIN
        here = M.hour_of(now, m.tz)
        now_bin = min(M.BINS - 1, int(here * n_bin))

        def bx(i: int) -> float:
            return fx((i + 0.5) / n_bin)

        order = stack_order(m.species)

        def level(v: list[int]) -> list[float]:
            """Smoothed up to now. The 10 minutes still running are no drop: they stand at least at the level before."""
            v = v[:now_bin + 1]
            if now_bin:
                v[now_bin] = max(v[now_bin], v[now_bin - 1])
            return smooth(v) + [0.0] * (M.BINS - len(v))

        layers = [(level(m.species[i].series()), hue(i)) for i in order]
        others = [0] * M.BINS
        for s in m.species[len(HUES):]:
            for i, n in s.bins:
                others[i] += n
        for i, n in m.rest:
            others[i] += n
        layers.append((level(others), OTHER))
        total = [sum(v[i] for v, _ in layers) for i in range(M.BINS)]
        past = smooth(list(m.yesterday)) if m.yesterday else []
        peak = max(1.0, *total, *past)
        scale = min(2 * HALF / peak, 2 * HALF / 8)          # a few detections do not fill the card
        # the chorus words sit above the band: the band gives way under them
        what = M.chorus(m)
        words, box = None, None
        empty = "No bird heard yet today" if not m.old else "No data for today"
        if what:
            title, a, b, count = what
            sub = f"{M.hour_label(a, hf)} to {M.hour_label(b, hf)}  ·  {count} detection{'' if count == 1 else 's'}"
            wide = max(c.tw(title, 40, True), c.tw(sub, 21))
            tx = fx(b + 0.6)
            if tx + wide > px1 - 220:
                tx = max(px0 + 24, fx(a - 0.4) - wide)
            if sset is not None and tx - 16 < fx(sset) < tx + wide + 16:      # short days: not across the sunset line
                left, right = fx(sset) - 16 - wide, fx(sset) + 16
                if left >= (px0 + 24 if rise is None else fx(rise) + 16):
                    tx = left
                elif right + wide <= px1 - 8:
                    tx = right
            under = max([total[i] for i in range(M.BINS) if tx - 12 <= bx(i) <= tx + wide + 12] or [0])
            if under:
                scale = max(scale * 0.55, min(scale, 2 * 60 / under))
            words, box = (title, sub, tx), (tx - 12, tx + wide + 12)
        elif not m.species:
            wide = c.tw(empty, 30)
            box = (X + W / 2 - wide / 2 - 12, X + W / 2 + wide / 2 + 12)
        gaps = [] if box is None else [(*box, mid - 148, mid - 62)]      # where the line of now does not go
        start = lo * n_bin
        end = min(hi * n_bin, now_bin + 1)
        base = [-t / 2 for t in total]
        if end - start > 1 and m.species:
            for values, col in layers:
                upper = [base[i] + values[i] for i in range(M.BINS)]
                if any(values[start:end]):
                    pts = [(bx(i), mid + base[i] * scale) for i in range(start, end)]
                    pts += [(bx(i), mid + upper[i] * scale) for i in range(end - 1, start - 1, -1)]
                    c.poly(pts, col)
                    if self.night:              # the red filter: the layers are still told apart
                        c.line([(bx(i), mid + upper[i] * scale) for i in range(start, end)], wx.BG, width=1.5)
                base = upper
        # yesterday, as an outline, for what is still to come (all day when nothing was heard)
        first = now_bin if m.species else start
        if past and hi * n_bin - first > 2:
            for sign in (-1, 1):
                P.dashed(c, [(bx(i), mid + sign * past[i] / 2 * scale) for i in range(first, hi * n_bin)], wx.LABEL, 2,
                         8, 6)
            x0, x1 = bx(first), px1
            if x1 - x0 > 220:
                word = "yesterday evening" if m.species and here >= 12 else "yesterday"
                c.text((x0 + x1) / 2, bot - 40, word, 18, wx.SOFT, anchor="ms")
        if rise is not None and lo <= rise <= hi:
            wx.icon_sun(c, fx(rise), top + 62, 56)
            c.line([(fx(rise), top + 96), (fx(rise), bot)], wx.mix(wx.SUN, sky, 0.45), width=2, round_cap=False)
            text = M.clock(m.sun[1], m.tz, hf)
            wide = max(c.tw(text, 26, True), c.tw("sunrise", 19))
            near = sset is not None and fx(sset) - fx(rise) < wide + 70     # the sunset's sun would stand on the label
            x0, side = (fx(rise) - 40, "rs") if near else (fx(rise) + 40, "ls")
            c.text(x0, top + 58, "sunrise", 19, wx.SOFT, anchor=side)
            c.text(x0, top + 86, text, 26, wx.TXT, anchor=side, bold=True)
            x0 -= wide if near else 0
            gaps.append((x0 - 8, x0 + wide + 8, top + 40, top + 94))
        if sset is not None and lo <= sset <= hi:
            text, xs = M.clock(m.sun[2], m.tz, hf), fx(sset)
            wide = max(c.tw(text, 26, True), c.tw("sunset", 19))
            # on a short day the label stands right of the line, clear of the sunrise's, and above the words
            after = rise is not None and xs - fx(rise) < 2 * wide + 90
            x0, x1 = (xs + 34, xs + 34 + wide) if after else (xs - 34 - wide, xs - 34)
            up = 30 if box and x0 - 10 < box[1] and x1 + 10 > box[0] else 0
            wx.icon_sun(c, xs, top + 92 - up, 44, col=wx.mix(wx.SUN, sky, 0.4))
            c.line([(xs, top + 118 - up), (xs, bot)], wx.mix(wx.SUN, sky, 0.7), width=2, round_cap=False)
            side, tx = ("ls", x0) if after else ("rs", x1)
            c.text(tx, top + 88 - up, "sunset", 19, wx.LABEL, anchor=side)
            c.text(tx, top + 116 - up, text, 26, wx.SOFT, anchor=side, bold=True)
            gaps.append((x0 - 8, x1 + 8, top + 70 - up, top + 124 - up))
        c.caps(X + 22, Y + 34, "The day in song", 15, wx.SOFT)
        note = "band height = detections per 10 minutes"
        c.caps(X + W - 20, Y + 34, note, 13, wx.LABEL, bold=False, anchor="r")
        if lo <= here <= hi and not m.old:
            xn = fx(here)
            y = top + 40
            for y0, y1 in sorted((g[2], g[3]) for g in gaps if g[0] <= xn <= g[1]) + [(bot, bot)]:
                if y0 > y:
                    c.line([(xn, y), (xn, y0)], wx.TXT, width=2.5, round_cap=False)
                y = max(y, y1)
            # the pill leaves the title, the note and the sun's labels alone
            low = xn < X + 250 or xn > X + W - 400 or any(
                g[0] - 34 <= xn <= g[1] + 34 and g[2] < top + 46 for g in gaps)
            wx.pill(c, min(max(xn, px0 + 42), px1 - 42), bot - 22 if low else top + 30, "NOW", 16, P.INK, wx.TXT, anchor="m")
        if words:
            title, sub, tx = words
            c.text(tx, mid - 104, title, 40, wx.TXT, bold=True)
            c.text(tx, mid - 72, sub, 21, wx.SOFT)
        elif not m.species:
            c.text(X + W / 2, mid - 104, empty, 30, wx.SOFT, anchor="ms")
        for h in range(lo + lo % 2, hi, 2):
            if h == lo:
                continue
            label = f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}" if hf == "12h" else f"{h:02d}"
            c.text(fx(h), Y + H - 14, label, 18, wx.LABEL, anchor="ms")
            c.line([(fx(h), bot - 8), (fx(h), bot)], wx.LABEL, width=1.5, round_cap=False)

    def _grid(self, c: wx.C, m: M.Model, hf: str, now: float) -> None:
        X, Y, W, H = GRID
        P.card(c, X, Y, W, H, "Species by hour", "brighter = heard more often  ·  count and last time at the right"
               if m.species else None, level="unknown" if m.old else "ok")
        if not m.species:
            P.sev_glyph(c, X + W / 2, Y + 200, 44, "unknown" if m.old else "info")
            c.text(X + W / 2, Y + 270, "No bird heard yet today" if not m.old else "No data for today", 28, wx.SOFT,
                   anchor="ms")
            return
        lo, hi = M.span(m)
        gx0, gx1 = X + 270, X + W - 196
        cw = (gx1 - gx0) / (hi - lo)
        rh, ry0 = 37, Y + 58
        rows = m.species[:ROWS]
        now_h = int(M.hour_of(now, m.tz))
        sx = None
        if m.sun and m.sun[1] is not None and lo <= M.hour_of(m.sun[1], m.tz) <= hi:
            sx = gx0 + (M.hour_of(m.sun[1], m.tz) - lo) * cw
            c.line([(sx, ry0), (sx, ry0 + len(rows) * rh + 2)], wx.mix(wx.SUN, wx.CARD, 0.3), width=2, round_cap=False)
        for r, s in enumerate(rows):
            ry = ry0 + r * rh
            col = hue(r)
            c.rect(X + 22, ry + 6, 8, rh - 14, col, r=3)
            bold = r < 3 and c.tw(s.name, 19, True) <= 212       # a long name is rather thin than cut
            size = max(17.0, c.fit(s.name, 23, 212, bold))
            c.text(X + 42, ry + rh / 2 + 1, P.fit(c, s.name, size, 218, bold), size, wx.TXT, anchor="lm", bold=bold)
            per = M.per_hour(s.series(), lo, hi)
            most = max(per) or 1
            for i, v in enumerate(per):
                cx = gx0 + i * cw
                if lo + i > now_h and not v:
                    c.rect(cx + 2, ry + 4, cw - 4, rh - 8, None, r=5, outline=wx.GRID, width=1.5)
                    continue
                c.rect(cx + 2, ry + 4, cw - 4, rh - 8, wx.mix(CELL, col, (v / most) ** 0.7 if v else 0), r=5)
            c.text(gx1 + 74, ry + rh / 2 + 1, str(s.count), 28, wx.TXT, anchor="rm", bold=True)
            c.text(X + W - 24, ry + rh / 2 + 1, M.clock(s.last, m.tz, hf), 20, wx.LABEL, anchor="rm")
        ay = ry0 + ROWS * rh + 22
        for i, h in enumerate(range(lo, hi)):
            if h % 2 == 1:
                label = str(h % 12 or 12) if hf == "12h" else f"{h:02d}"
                c.text(gx0 + i * cw + cw / 2, ay, label, 17, wx.LABEL, anchor="ms")
        if sx is not None:
            wx.icon_sun(c, sx, ry0 - 14, 20)
        c.caps(gx1 + 74, Y + 52, "today", 13, wx.DIM, anchor="r", bold=False)
        c.caps(X + W - 24, Y + 52, "last", 13, wx.DIM, anchor="r", bold=False)
        more = m.species_count - len(rows)
        if more > 0:
            c.text(X + 42, ay, f"+{more} more species", 18, wx.LABEL)
