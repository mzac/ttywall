"""The counter page (#818): ``graphics: {scene: counter, source}``. Left "Ready to collect" with the newest number very
large and the earlier ones in tiles, in the middle "Preparing", right today's specials and the opening hours. Order
numbers only, never names. It reads ``render/countermodel.py`` only. Pillow only, no I/O."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Hashable

from ttywall.core import counter as C
from ttywall.render import countermodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import zone

READY_BG = wx.mix(wx.GOOD, wx.BG, 0.80)
PREPARING_ROWS = 5
TILES = 3


def more_or(values: tuple[str, ...], slots: int) -> list[str]:
    """The numbers for ``slots`` places; when there are more, the last place says how many."""
    if len(values) <= slots:
        return list(values)
    return [*values[:slots - 1], f"+{len(values) - slots + 1}"]


class CounterScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, board: str = "", title: str = "", tz: str = "UTC",
                 hour_format: str = "inherit", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.board, self.title = str(board), str(title)
        self.tz, self.hour_format = zone(tz), hour_format

    def render(self, t: float) -> Any:
        self._model_key = None      # the flash of a new number ends on its own time, not on the wall clock's second
        return super().render(t)

    def model(self, view: Any, t: float) -> Hashable:
        reason = M.problem(view, self.board)
        row = None if view is None else M.board_row(view.facts, self.board)
        counter = None if row is None or reason else M.counter_of(row, t)
        return counter, "" if counter is not None else reason or "waiting for data", int(t // 60), self.alert

    # ---- parts
    def parts(self, model: Any) -> list:
        m, reason, minute, alert = model
        head = (None if m is None else (m.label, m.prefix, m.ready, m.preparing, m.status, m.hours), reason, minute, alert)
        out = [("head", (0, 0, 1920, 116), head, lambda c: self._head(c, m, reason, minute * 60.0)),
               ("foot", (0, 1048, 1920, 32), 0, self._foot)]
        if m is None:
            out.append(("empty", (32, 124, 1856, 916), reason, lambda c: self._empty(c, reason)))
            return out
        out.append(("ready", (32, 124, 800, 916), (m.prefix, m.ready, m.just, m.flash), lambda c: self._ready(c, m)))
        out.append(("preparing", (848, 124, 392, 916), (m.prefix, m.preparing), lambda c: self._preparing(c, m)))
        opening = bool(m.hours or any(m.notes) or m.status == "closed")
        high = 660 if opening else 916
        if m.specials or not opening:
            out.append(("specials", (1256, 124, 632, high), (m.specials, high), lambda c: self._specials(c, m, high)))
        if opening:
            top, tall = (800, 240) if m.specials else (124, 916)
            out.append(("hours", (1256, top, 632, tall), (m.hours, m.notes, m.status, top),
                        lambda c: self._hours(c, m, top, tall)))
        return out

    def _head(self, c: wx.C, m: M.Counter | None, reason: str, now: float) -> None:
        when = datetime.fromtimestamp(now, self.tz)
        word, live, info, strip = reason or "", not reason, "", ""
        if m is not None:
            word = {"open": "Open", "closed": "Closed"}.get(m.status, "Live")
            live = m.status != "closed"
            until = C.closing_time(m.hours)
            info = f"until {until}" if m.status == "open" and until else ""
            strip = (f"Ready: {', '.join(map(m.show, m.ready)) or '–'}   ·   "
                     f"Preparing: {', '.join(map(m.show, m.preparing)) or '–'}")
        crit = self.alert[0] if self.alerts else 0
        alarms = [("crit", f"{crit} critical alert{'s' if crit != 1 else ''}")] if crit else []
        if reason:
            alarms.append(("unknown", reason))
        P.header(c, self.title or (m.label if m is not None else "") or "Counter",
                 P.clock_label(when, self.hour_format), f"{when:%A}", f"{when.day} {when:%B} {when.year}", live=live,
                 live_word=word, info=info, strip=strip, alarms=alarms, quiet="", strip_mono=False)

    def _foot(self, c: wx.C) -> None:
        P.footer(c, "Order numbers only, never names  ·  numbers come from the counter keyboard or the till  ·  "
                    "a number leaves the board when it is collected")

    def _empty(self, c: wx.C, reason: str) -> None:
        P.card(c, 32, 124, 1856, 916, "Counter", level="unknown")
        P.sev_glyph(c, 960, 520, 60, "unknown")
        c.text(960, 620, P.fit(c, reason.capitalize(), 40, 1600, True), 40, wx.TXT, anchor="ms", bold=True)

    def _ready(self, c: wx.C, m: M.Counter) -> None:
        x, y, w = 32, 124, 800
        P.card(c, x, y, w, 916)
        c.line([(x + 30, y + 50), (x + 42, y + 63), (x + 66, y + 34)], wx.GOOD, width=8)
        c.text(x + 88, y + 66, "Ready to collect", 46, wx.TXT, bold=True)
        px, py, pw, ph = x + 24, y + 100, w - 48, 470
        if not m.ready:
            c.rect(px, py, pw, ph, None, r=24, outline=wx.CARD_EDGE, width=2)
            c.text(px + pw / 2, py + ph / 2, "No number is ready", 40, wx.LABEL, anchor="mm")
        else:
            # two seconds inverted when a number arrives; then a bright edge and the pill while it is "just ready"
            ink = wx.BG if m.flash else wx.TXT
            if m.flash:
                c.rect(px, py, pw, ph, wx.GOOD, r=24)
            elif m.just:
                c.rect(px, py, pw, ph, READY_BG, r=24, outline=wx.GOOD, width=6)
            else:
                c.rect(px, py, pw, ph, wx.mix(READY_BG, wx.CARD, 0.35), r=24, outline=wx.mix(wx.GOOD, wx.CARD, 0.45),
                       width=3)
            number = m.show(m.ready[0])
            c.text(px + pw / 2, py + ph / 2 + 22, number, c.fit(number, 380, pw - 70, True), ink, anchor="mm",
                   bold=True)
            if m.just:
                word = "JUST READY"
                tw = c.tw(word, 26, True) + 44
                c.rect(px + pw / 2 - tw / 2, py + 22, tw, 48, wx.BG if m.flash else wx.GOOD, r=24)
                c.text(px + pw / 2, py + 46, word, 26, wx.TXT if m.flash else P.INK, anchor="mm", bold=True)
        c.caps(x + 28, y + 622, "Also ready", 18)
        tw_, th = (w - 48 - 2 * 20) / TILES, 250
        earlier = [m.show(n) for n in more_or(m.ready[1:], TILES)]
        for i in range(TILES):
            tx, ty = x + 24 + i * (tw_ + 20), y + 642
            if i < len(earlier):
                c.rect(tx, ty, tw_, th, wx.mix(READY_BG, wx.CARD, 0.35), r=20, outline=wx.mix(wx.GOOD, wx.CARD, 0.45),
                       width=3)
                c.text(tx + tw_ / 2, ty + th / 2 + 6, earlier[i], c.fit(earlier[i], 130, tw_ - 24, True), wx.TXT,
                       anchor="mm", bold=True)
            else:
                c.rect(tx, ty, tw_, th, None, r=20, outline=wx.CARD_EDGE, width=2)

    def _preparing(self, c: wx.C, m: M.Counter) -> None:
        x, y, w = 848, 124, 392
        P.card(c, x, y, w, 916)
        c.text(x + 30, y + 66, "Preparing", 46, wx.SOFT, bold=True)
        rh = (916 - 100 - 24) / PREPARING_ROWS
        shown = [m.show(n) for n in more_or(m.preparing, PREPARING_ROWS)]
        for i in range(PREPARING_ROWS):
            ry = y + 100 + i * rh
            if i < len(shown):
                c.rect(x + 24, ry, w - 48, rh - 16, wx.TRACK, r=18)
                c.text(x + w / 2, ry + (rh - 16) / 2 + 4, shown[i], c.fit(shown[i], 108, w - 90), wx.SOFT,
                       anchor="mm")
            else:
                c.rect(x + 24, ry, w - 48, rh - 16, None, r=18, outline=wx.CARD_EDGE, width=2)

    def _specials(self, c: wx.C, m: M.Counter, high: int) -> None:
        x, y, w = 1256, 124, 632
        P.card(c, x, y, w, high)
        c.text(x + 30, y + 66, "Today's specials", 46, wx.TXT, bold=True)
        if not m.specials:
            c.text(x + 30, y + 170, "No specials today", 38, wx.LABEL)
            return
        rows = (high - 110) // 134
        shown = m.specials if len(m.specials) <= rows else m.specials[:rows - 1]
        for i, (name, note, price) in enumerate(shown):
            ry = y + 110 + i * 134
            if i:
                c.line([(x + 30, ry), (x + w - 30, ry)], wx.CARD_EDGE, width=2, round_cap=False)
            size = max(30.0, c.fit(price, 46, 200, True))        # a long price shrinks before it is cut
            price = P.fit(c, price, size, 240, True)
            taken = c.tw(price, size, True) + 20 if price else 0
            named = max(30.0, c.fit(name, 38, w - 60 - taken))
            c.text(x + 30, ry + 60, P.fit(c, name, named, w - 60 - taken), named, wx.TXT)
            c.text(x + 30, ry + 102, P.fit(c, note, 26, w - 60), 26, wx.LABEL)
            if price:
                c.text(x + w - 30, ry + 64, price, size, wx.SUN, anchor="rs", bold=True)
        if len(shown) < len(m.specials):
            c.text(x + 30, y + 110 + len(shown) * 134 + 60, f"+{len(m.specials) - len(shown)} more", 30, wx.LABEL)

    def _hours(self, c: wx.C, m: M.Counter, y: int, high: int) -> None:
        x, w = 1256, 632
        P.card(c, x, y, w, high)
        closed = m.status == "closed"
        y += (high - 240) // 2                                  # no specials: the hours stand in the middle
        c.caps(x + 30, y + 42, "Opening hours" if closed else "Open today", 18)
        big = "Closed" if closed else m.hours or "–"
        c.text(x + 30, y + 128, big, max(36.0, c.fit(big, 80, w - 60, True)), wx.TXT, bold=True)
        first, second = m.notes
        right = P.fit(c, second, 30, w - 60) if second else ""
        room = w - 60 - (c.tw(right, 30) + 24 if right else 0)
        if first and c.tw(first, 30) > room:        # too long to stand side by side: one above the other
            c.text(x + 30, y + 178, P.fit(c, first, 30, w - 60), 30, wx.SOFT)
            c.text(x + 30, y + 218, right, 30, wx.LABEL)
            return
        if first:
            c.text(x + 30, y + 190, first, 30, wx.SOFT)
        if right:
            c.text(x + w - 30, y + 190, right, 30, wx.LABEL, anchor="rs")
