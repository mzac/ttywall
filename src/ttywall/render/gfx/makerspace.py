"""The makerspace page (#823): ``graphics: {scene: makerspace, source, ...}``. Left the open sign (OPEN, CLOSED or a
grey "?" when it is not known), right the machines, what is coming up and the 3D printer's job. No names of people.
It reads ``render/makerspacemodel.py`` only. Pillow only, no I/O."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Hashable, Mapping
from zoneinfo import ZoneInfo

from ttywall.render import machinesmodel as MM
from ttywall.render import makerspacemodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

SIGN_ON = (120, 232, 150)
SIGN_ON_BG = (20, 70, 46)
SIGN_OFF_BG = wx.mix(wx.UNKNOWN, wx.BG, 0.78)
CORD_ON, CORD_OFF = wx.mix(wx.LABEL, wx.TXT, 0.25), wx.mix(wx.UNKNOWN, wx.LABEL, 0.3)
WORD_OFF = wx.mix(wx.LABEL, wx.SOFT, 0.35)


def _size(c: wx.C, s: str, size: float, least: float, room: float, bold: bool = False) -> float:
    got = c.fit(s, size, room, bold)
    return size if got >= size else max(least, got * 0.97)


def _line(c: wx.C, x: float, y: float, s: str, size: float, least: float, room: float, col: tuple, *,
          anchor: str = "ls", bold: bool = False) -> None:
    size = _size(c, s, size, least, room, bold)
    c.text(x, y, P.fit(c, s, size, room, bold), size, col, anchor=anchor, bold=bold)


class MakerspaceScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", subtitle: str = "", welcome: str = "",
                 machines: tuple = (), calendar: str = "", printer: str = "", tz: str = "",
                 hour_format: str = "24h", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.welcome = str(welcome)
        self.options = {"source": str(source), "title": str(title), "subtitle": str(subtitle),
                        "machines": tuple(machines), "calendar": str(calendar), "printer": str(printer),
                        "tz": str(tz), "hour_format": str(hour_format)}
        self.hour_format = "24h" if hour_format == "inherit" else str(hour_format)
        self.extra_sources = tuple(dict.fromkeys(r.source for r in self.options["machines"]))
        self.companions: Mapping[str, Any] = {}

    def set_companions(self, companions: Mapping[str, Any]) -> None:
        self.companions = dict(companions)

    def model(self, view: Any, t: float) -> Hashable:
        return M.build(view, t, self.options, self.companions), self.alert

    # ---- parts
    def parts(self, model: Any) -> list:
        m, alert = model
        out = [("head", (0, 0, 1920, 116), (m.title, m.sign, m.live, m.since, m.strip, m.info, m.now, alert),
                lambda c: self._head(c, m)),
               ("foot", (0, 1048, 1920, 32), 0, self._foot),
               ("sign", (32, 124, 760, 916), (m.sign, m.live, m.since, m.line2, m.line3), lambda c: self._sign(c, m))]
        has_events = m.events_label is not None
        lower = has_events or m.job is not None
        height = 540 if lower else 916
        if m.machines:
            out.append(("machines", (808, 124, 1080, height), (m.machines, height),
                        lambda c: self._machines(c, m.machines, height)))
        elif not lower:
            out.append(("none", (808, 124, 1080, 916), 0, self._none))
        y, h = (680, 360) if m.machines else (124, 916)
        if has_events:
            w = 640 if m.job is not None else 1080
            out.append(("events", (808, y, w, h), (m.events_label, m.events, m.events_note),
                        lambda c, w=w: self._events(c, m, y, w, h)))
        if m.job is not None:
            x, w = (1464, 424) if has_events else (808, 1080)
            out.append(("job", (x, y, w, h), m.job, lambda c: self._job(c, m.job, x, y, w, h)))
        return out

    def _head(self, c: wx.C, m: M.Model) -> None:
        d = datetime.fromtimestamp(m.now, ZoneInfo(m.tz) if m.tz else ZoneInfo("UTC"))
        word = {"open": "Open", "closed": "Closed", "unknown": "Unknown"}[m.sign]
        crit = self.alert[0] if self.alerts else 0
        alarms = [("crit", f"{crit} critical alert{'s' if crit != 1 else ''}")] if crit else []
        if m.sign == "unknown":
            alarms.append(("unknown", "open state unknown"))
        P.header(c, m.title, P.clock_label(d, self.hour_format), f"{d:%A}", f"{d.day} {d:%B} {d.year}",
                 live=m.sign == "open", live_word=word, info=m.info, strip=m.strip, alarms=alarms, quiet="",
                 strip_mono=False)

    def _foot(self, c: wx.C) -> None:
        P.footer(c, "Open state from the space's own SpaceAPI endpoint  ·  machines from the workshop's sources  ·  "
                    "no member names")

    # ---- the sign on its cord
    def _sign(self, c: wx.C, m: M.Model) -> None:
        x, y, w, h = 32, 124, 760, 916
        P.card(c, x, y, w, h, level="unknown" if m.sign == "unknown" else "ok")
        cx = x + w / 2
        nail, bx, by, bw, bh = (cx, y + 34), x + 40, y + 150, w - 80, 370
        on = m.sign == "open"
        cord = CORD_ON if on else CORD_OFF
        for sx in (bx + 70, bx + bw - 70):
            c.line([nail, (sx, by + 8)], cord, width=5)
        c.circle(*nail, 11, fill=cord)
        c.rect(bx, by, bw, bh, SIGN_ON_BG if on else SIGN_OFF_BG, r=34, outline=SIGN_ON if on else wx.UNKNOWN,
               width=10)
        c.rect(bx + 22, by + 22, bw - 44, bh - 44, None, r=20,
               outline=wx.mix(SIGN_ON, SIGN_ON_BG, 0.55) if on else wx.mix(wx.UNKNOWN, SIGN_OFF_BG, 0.5), width=3)
        if on:
            c.text(cx, by + bh / 2 + 6, "OPEN", 200, wx.TXT, anchor="mm", bold=True)
        elif m.sign == "closed":
            c.text(cx, by + bh / 2 + 4, "CLOSED", 144, WORD_OFF, anchor="mm", bold=True)
        else:
            c.text(cx, by + bh / 2 + 4, "?", 230, WORD_OFF, anchor="mm", bold=True)
        for sx in (bx + 70, bx + bw - 70):
            c.circle(sx, by + 8, 8, fill=cord)
        room = w - 80
        _line(c, cx, y + 626, m.since, 54, 34, room, wx.TXT if on else wx.SOFT, anchor="ms", bold=True)
        c.line([(x + 60, y + 668), (x + w - 60, y + 668)], wx.CARD_EDGE, width=2, round_cap=False)
        _line(c, cx, y + 742, m.line2, 44, 30, room, wx.TXT, anchor="ms")
        _line(c, cx, y + 802, m.line3, 36, 26, room, wx.SOFT, anchor="ms")
        _line(c, cx, y + 868, self.welcome, 26, 18, room, wx.LABEL, anchor="ms")

    # ---- machines
    def _none(self, c: wx.C) -> None:
        P.card(c, 808, 124, 1080, 916, "Machines")
        c.text(1348, 580, "Add the machines in the page's settings", 36, wx.LABEL, anchor="ms")

    def _machines(self, c: wx.C, machines: tuple, h: int) -> None:
        x, y, w = 808, 124, 1080
        level = "unknown" if any(m.state == MM.UNKNOWN for m in machines) else "ok"
        P.card(c, x, y, w, h, "Machines", MM.summary(machines), level=level)
        tall = h > 600
        per = 8 if tall else 4                          # rows in a column
        cols = 2 if len(machines) <= 2 * per else 3
        room = cols * per
        shown = machines if len(machines) <= room else machines[:room - 1]
        rows = per if len(machines) > per * (cols - 1) or not tall else max(4, -(-len(machines) // cols))
        rh, cw = (h - 64) / rows, (w - 40) / cols
        narrow = cols == 3
        for i, mc in enumerate(shown):
            col, row = i // rows, i % rows
            mx, my = x + 20 + col * cw, y + 54 + row * rh
            if row:
                c.line([(mx + 14, my), (mx + cw - 14, my)], wx.CARD_EDGE, width=1.5, round_cap=False)
            self._machine(c, mc, mx, my + rh / 2, cw, narrow)
        if len(shown) < len(machines):
            col, row = len(shown) // rows, len(shown) % rows
            c.text(x + 20 + col * cw + 90, y + 54 + row * rh + rh / 2, f"+{len(machines) - len(shown)} more", 30,
                   wx.LABEL, anchor="lm")

    def _machine(self, c: wx.C, mc: MM.Machine, x: float, cy: float, w: float, narrow: bool) -> None:
        g = 38 if narrow else 46
        gx = x + (28 if narrow else 46)
        if mc.state == MM.FREE:
            P.sev_glyph(c, gx, cy, g, "ok")
            word_col = wx.GOOD
        elif mc.state == MM.BUSY:
            c.circle(gx, cy, g / 2, fill=None, outline=P.CYAN, width=5)
            c.circle(gx, cy, g * 0.22, fill=P.CYAN)
            word_col = P.CYAN
        elif mc.state == MM.OUT:
            P.sev_glyph(c, gx, cy + 2, g, "warn")
            word_col = wx.AMBER
        else:
            P.sev_glyph(c, gx, cy, g, "unknown")
            word_col = wx.LABEL
        tx = x + (60 if narrow else 90)
        room = x + w - 14 - tx
        _line(c, tx, cy - 6, mc.name, 30 if narrow else 36, 24, room,
              wx.TXT if mc.state in (MM.FREE, MM.BUSY) else wx.SOFT, bold=True)
        word = MM.WORDS[mc.state]
        size = 20 if narrow else 24
        c.text(tx, cy + 34, word, size, word_col, bold=True)
        if mc.note:
            used = c.tw(word, size, True) + 16
            c.text(tx + used, cy + 34, P.fit(c, mc.note, size, room - used), size, wx.LABEL)

    # ---- what is coming up
    def _events(self, c: wx.C, m: M.Model, y: int, w: int, h: int) -> None:
        x = 808
        P.card(c, x, y, w, h, m.events_label, level="unknown" if "(old)" in (m.events_label or "") else "ok")
        if not m.events:
            c.text(x + 24, y + 100, P.fit(c, m.events_note, 30, w - 48), 30, wx.LABEL)
            return
        er = min(76.0, (h - 64) / M.MAX_EVENTS)
        dw = max(c.tw(e.day, 28, True) for e in m.events)
        tw = max(c.tw(e.time, 28) for e in m.events)
        for i, e in enumerate(m.events):
            cy = y + 56 + i * er + er / 2
            c.text(x + 24, cy, e.day, 28, P.CYAN, anchor="lm", bold=True)
            c.text(x + 40 + dw, cy, e.time, 28, wx.SOFT, anchor="lm")
            tx = x + 56 + dw + tw
            room = x + w - 20 - tx
            size = _size(c, e.title, 30, 24, room)
            c.text(tx, cy, P.fit(c, e.title, size, room), size, wx.TXT, anchor="lm")

    # ---- the printer
    def _job(self, c: wx.C, j: M.Job, x: int, y: int, w: int, h: int) -> None:
        P.card(c, x, y, w, h, j.name[:28], level=j.level)
        colour = {"done": wx.GOOD, "paused": wx.AMBER, "printing": P.CYAN}.get(j.word, wx.LABEL)
        _line(c, x + 24, y + 110, j.title, 34, 24, w - 48, wx.TXT)
        if j.percent is None:
            _line(c, x + 24, y + 200, j.word.capitalize(), 72, 40, w - 48, colour, bold=True)
            _line(c, x + 24, y + 270, j.when, 28, 22, w - 48, wx.SOFT)
            return
        used = c.text(x + 24, y + 222, f"{j.percent}", 100, wx.TXT, bold=True)
        c.text(x + 24 + used + 8, y + 222, "%", 44, wx.LABEL)
        c.text(x + w - 24, y + 222, j.word, 34, colour, anchor="rs", bold=True)
        c.rect(x + 24, y + 252, w - 48, 30, wx.TRACK, r=15)
        fill = (w - 48) * min(100, max(0, j.percent)) / 100
        if fill >= 1:
            c.rect(x + 24, y + 252, fill, 30, colour, r=min(15, fill / 2))
        _line(c, x + 24, y + 330, j.when, 28, 22, w - 48, wx.SOFT)
