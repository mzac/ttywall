"""The "on this day" page (#807): ``graphics: {scene: onthisday, source}``. One entry large (the year is the hero
number), a few others beside it, and the day's years on one line. It reads ``render/onthisdaymodel.py`` only; no
pictures of the feed. A set that is not today's is shown with its own date and marked old. Pillow only, no I/O."""
from __future__ import annotations

from typing import Any, Hashable

from ttywall.render import onthisdaymodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import clock_text, zone

ACCENT = wx.HUMID           # the page's own colour: never a state
AXIS_FROM = 1500            # years before it sit at the left end of the line
BAR_STEPS = 60              # the bar under the entry fills in this many steps
TEXT_LAST = 700             # the lowest baseline of the entry's text: the row of dots begins at 723
HERO = (32, 124, 1240, 640)
SIDE = (1288, 124, 600, 640)
LINE = (32, 780, 1856, 260)
KINDS = {"birth": "Born", "death": "Died"}


def wrap(c: wx.C, s: str, size: float, room: float) -> list[str]:
    lines, cur = [], ""
    for word in s.split():
        t = f"{cur} {word}".strip()
        if cur and c.tw(t, size) > room:
            lines.append(cur)
            cur = word
        else:
            cur = t
    return [P.fit(c, line, size, room) for line in [*lines, cur] if line]


def para(c: wx.C, x: float, y: float, s: str, size: float, col: Any, room: float, lines: int) -> None:
    """``s`` on at most ``lines`` lines; the last one ends with an ellipsis when text is left over."""
    out = wrap(c, s, size, room)
    if len(out) > lines:
        out = [*out[:lines - 1], P.fit(c, " ".join(out[lines - 1:]), size, room)]
    for i, line in enumerate(out):
        c.text(x, y + i * size * 1.3, line, size, col)


class OnThisDayScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "UTC",
                 hour_format: str = "inherit", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "On this day"
        self.tz, self.hour_format = zone(tz), hour_format

    def model(self, view: Any, t: float) -> Hashable:
        m = M.model(view, t)
        left = (m.rotate - int(t) % m.rotate + 59) // 60      # whole minutes: the card is not redrawn each second
        step = BAR_STEPS * (int(t) % m.rotate) // m.rotate if len(m.main) > 1 else 0
        return m, M.index(m, t), int(t // 60), left, step

    def parts(self, model: Any) -> list:
        m, at, minute, left, step = model
        head = (0, 0, 1920, 116)
        foot = (0, 1048, 1920, 32)
        out = [("head", head, (m.reason, m.old, m.day, m.fetched, m.main, m.language, m.filtered, m.few, minute),
                lambda c: self._head(c, m, minute * 60.0)),
               ("foot", foot, (m.filtered, m.language), lambda c: self._foot(c, m))]
        if m.day is None or not m.main:
            out.append(("empty", (32, 124, 1856, 916), m.reason, lambda c: self._empty(c, m)))
            return out
        note = f"{at + 1} of {len(m.main)}" + ("" if len(m.main) < 2 else
                                              f"  ·  next in {left} min")
        x, y, w, h = HERO
        out += [("hero", (x, y, w, 590), (m.main[at], m.day, m.this_year, m.old, note), lambda c: self._hero(c, m, at, note)),
                ("turn", (x, y + 590, w, h - 590), (len(m.main), at, step, m.old), lambda c: self._turn(c, m, at, step)),
                ("side", SIDE, (m.main, at, m.day, m.this_year, m.old), lambda c: self._side(c, m, at)),
                ("line", LINE, (m.main, m.also, at, m.day, m.this_year), lambda c: self._line(c, m, at))]
        return out

    @staticmethod
    def _filtered_out(m: M.Model) -> bool:
        """Today's set was read and the filter left nothing of it: said calmly, no fault."""
        return m.day is not None and not m.old and not m.main and bool(m.filtered)

    # ---- parts
    def _head(self, c: wx.C, m: M.Model, now: float) -> None:
        from datetime import datetime

        when = datetime.fromtimestamp(now, self.tz)
        info, strip = "", ""
        if m.day is not None:
            parts = [f"{M.LANGUAGES.get(m.language, m.language)} Wikipedia"]
            if m.fetched:
                got = datetime.fromtimestamp(m.fetched, self.tz)
                parts.append(f"fetched {clock_text(got, self.hour_format)}")
            n = len(m.main)
            count = f"{n} {'entry' if n == 1 else 'entries'}"
            if m.few and n:
                count = f"only {count} today after the filter"
            elif m.filtered:
                count += " after the filter"
            parts.append(count)
            info = " · ".join(parts)
            years = [M.year_text(e.year) for e in m.main if e.year is not None]
            strip = "    ".join([M.date_text(m.day).upper(), *years])
        bad = bool(m.old or m.reason) and not self._filtered_out(m)
        word = "Today's set" if not bad else "Old set" if m.old else m.reason
        P.header(c, self.title, P.clock_label(when, self.hour_format), f"{when:%A}",
                 f"{when.day} {when:%B} {when.year}", live=not bad, live_word=word, info=info,
                 strip=strip, alarms=[("unknown", m.old or m.reason)] if bad else [],
                 quiet="")

    def _foot(self, c: wx.C, m: M.Model) -> None:
        note = "Wikimedia \"On this day\" feed, shortened to fit"
        if m.filtered:
            note += f"  ·  filter: {m.filtered}"
        P.footer(c, note)

    def _empty(self, c: wx.C, m: M.Model) -> None:
        calm = self._filtered_out(m)
        P.card(c, 32, 124, 1856, 916, "On this day", level="ok" if calm else "unknown")
        if not calm:
            P.sev_glyph(c, 960, 520, 60, "unknown")
        c.text(960, 620, P.fit(c, (m.reason or "waiting for data").capitalize(), 40, 1600, True), 40, wx.TXT,
               anchor="ms", bold=True)

    def _hero(self, c: wx.C, m: M.Model, at: int, note: str) -> None:
        x, y, w, h = HERO
        e = m.main[at]
        P.card(c, x, y, w, h, M.date_text(m.day) + (", old set" if m.old else ""), note,
               level="unknown" if m.old else "ok")
        if e.year is None:
            c.caps(64, 330, "Observed on this day", 28, ACCENT)
        else:
            number = str(abs(e.year))
            size = c.fit(number, 330, 860, True)
            used = c.text(58, 452, number, size, wx.TXT, bold=True)
            bar = 58 + used + 44
            c.rect(bar, 232, 4, 220, wx.CARD_EDGE)
            n = max(0, M.ago(e.year, m.this_year))
            room = x + w - 24 - (bar + 30)
            c.text(bar + 30, 330, str(n), c.fit(str(n), 120, room, True), ACCENT, bold=True)
            c.caps(bar + 34, 372, "year ago" if n == 1 else "years ago", 22, wx.SOFT)
            extra = " ".join(x for x in (KINDS.get(e.kind, ""), "BC" if e.year < 0 else "") if x)
            if extra:
                c.caps(bar + 34, 440, extra, 22, wx.LABEL)
        top = 540 if e.year is not None else 440
        for size, lines in ((57, 3), (48, 3), (44, 4), (40, 4)):
            n = len(wrap(c, e.text, size, 1180))
            if n <= lines and top + (n - 1) * size * 1.3 <= TEXT_LAST:
                break
        para(c, 64, top, e.text, size, wx.TXT, 1180, lines)

    def _turn(self, c: wx.C, m: M.Model, at: int, step: int) -> None:
        """Which entry is up, and how much of its time has passed."""
        P.card(c, *HERO, level="unknown" if m.old else "ok")     # this part is a slice of the hero card
        n = len(m.main)
        if n < 2:
            return
        first = max(0, min(at - 5, n - 12))
        shown = range(first, min(n, first + 12))
        for k, i in enumerate(shown):
            cx = 76 + k * 30
            if i == at:
                c.circle(cx, 732, 9, fill=ACCENT)
            else:
                c.circle(cx, 732, 7, outline=wx.DIM, width=2)
        x0 = 76 + len(shown) * 30 + 16
        c.rect(x0, 729, 1240 - x0, 6, wx.TRACK, r=3)
        if step:
            c.rect(x0, 729, (1240 - x0) * step / BAR_STEPS, 6, wx.mix(ACCENT, wx.CARD, 0.35), r=3)

    def _side(self, c: wx.C, m: M.Model, at: int) -> None:
        x, y, w, h = SIDE
        P.card(c, x, y, w, h, f"Also on {M.date_text(m.day)}", level="unknown" if m.old else "ok")
        others = [m.main[(at + k) % len(m.main)] for k in range(1, len(m.main))] + list(m.also)
        others = [e for e in others if e.year is not None][:3]
        if not others:
            c.text(x + 24, y + 96, "Nothing else in today's set", 22, wx.DIM)
        for i, e in enumerate(sorted(others, key=lambda e: e.year)):
            top = 176 + i * 196
            if i:
                c.rect(x + 24, top - 4, w - 48, 1, wx.CARD_EDGE)
            c.text(x + 24, top + 72, M.year_text(e.year), 64, wx.TXT, bold=True)
            if e.kind in KINDS:
                c.caps(x + w - 24, top + 44, KINDS[e.kind], 15, anchor="r")
            c.text(x + w - 24, top + 72, M.ago_text(e.year, m.this_year), 20, wx.DIM, anchor="rs")
            para(c, x + 24, top + 112, e.text, 25, wx.SOFT, w - 48, 3)

    def _line(self, c: wx.C, m: M.Model, at: int) -> None:
        x, y, w, h = LINE
        holidays = [e.text for e in m.also if e.kind == "holiday"]
        people = [e for e in m.also if e.kind in KINDS]
        side = bool(holidays or people)
        dated = [e for e in m.main if e.year is not None]
        P.card(c, x, y, w, h, f"Five centuries of {M.date_text(m.day)}" if dated else M.date_text(m.day))
        x0, x1, ay = 84, 1270 if side else 1780, 952
        span = max(1, m.this_year - AXIS_FROM)

        def px(year: int) -> float:
            return x0 + (x1 - x0) * min(span, max(0, year - AXIS_FROM)) / span

        c.rect(x0, ay - 2, x1 - x0, 4, wx.TRACK, r=2)
        for century in range(AXIS_FROM, m.this_year + 1, 100):
            c.rect(px(century) - 1, ay - 9, 2, 18, wx.DIM)
            c.text(px(century), ay + 40, str(century), 18, wx.LABEL, anchor="ms")
        if any(e.year < AXIS_FROM for e in dated):
            c.text(x0 - 24, ay + 68, f"before {AXIS_FROM}: at the left end", 14, wx.DIM)
        hot = m.main[at]
        taken: list[tuple[float, float]] = []       # the labels already written
        for e in sorted(dated, key=lambda e: e != hot):
            sel = e == hot
            col = ACCENT if sel else wx.SOFT
            top = ay - (78 if sel else 50)
            at_x = px(e.year)
            c.rect(at_x - 1.5, top, 3, ay - top, wx.mix(col, wx.CARD, 0.3))
            c.circle(at_x, ay, 13 if sel else 8, fill=col, outline=wx.CARD, width=3)
            size = 44 if sel else 26
            label = M.year_text(e.year)
            half = c.tw(label, size, True) / 2
            if all(at_x + half + 8 < a or at_x - half - 8 > b for a, b in taken):
                at_x = min(max(at_x, x + 20 + half), x + w - 20 - half)     # kept inside the card
                c.text(at_x, top - 10, label, size, wx.TXT if sel else wx.SOFT, anchor="ms", bold=True)
                taken.append((at_x - half, at_x + half))
        c.circle(x1, ay, 7, fill=wx.CARD, outline=wx.TXT, width=2.5)
        c.caps(x1 + 18, ay + 6, "today", 15, wx.SOFT)
        if not side:
            return
        c.rect(1410, y + 26, 1, h - 52, wx.CARD_EDGE)
        c.caps(1440, y + 32, "Also today", 15)
        ty = y + 96
        for i, text in enumerate(holidays[:2]):
            size = 30 if i == 0 else 26
            c.text(1440, ty, P.fit(c, text, size, 424, i == 0), size, wx.TXT if i == 0 else wx.SOFT, bold=i == 0)
            ty += 46
        for e in people[:max(1, 4 - len(holidays[:2]))]:
            line = f"{KINDS[e.kind]} {M.year_text(e.year)}:  {e.text}"
            c.text(1440, ty, P.fit(c, line, 22, 424), 22, wx.LABEL)
            ty += 38
