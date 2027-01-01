"""The scoreboard page (#813): ``graphics: {scene: scoreboard, source}``. Two halves with the team on top and its score
as large as the card takes, between them the period and the match clock; below them the operator strip (the last entry,
which is what undo takes back, and the keys). It reads ``render/scoreboardmodel.py`` only. Pillow only, no I/O."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, Hashable

from ttywall.core import keyboard as K
from ttywall.core import scoreboard as S
from ttywall.render import scoreboardmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import zone

COLOURS = {"teal": wx.HUMID, "violet": wx.PRESS, "blue": wx.RAIN, "sky": P.CYAN, "white": wx.TXT}
PULSE_S = 1.0
BEST_OF = {3: "three", 5: "five", 7: "seven", 9: "nine"}


def fit_name(c: wx.C, name: str, size: float, room: float) -> tuple[str, float]:
    """The name at the largest size that fits; never cut in the middle of a word unless one word alone is too long."""
    fitted = c.fit(name, size, room, True)
    if fitted >= size * 0.55:
        return name, fitted
    words = name.split()
    while len(words) > 1 and c.fit(" ".join(words), size, room, True) < size * 0.55:
        words.pop()
    text = " ".join(words)
    return P.fit(c, text, size * 0.55, room, True), size * 0.55


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def pips(c: wx.C, x: float, y: float, n: int, total: int, col: Any, r: float = 13, gap: float = 12,
         anchor: str = "l") -> None:
    width = total * 2 * r + (total - 1) * gap
    x -= width if anchor == "r" else width / 2 if anchor == "m" else 0
    for i in range(total):
        cx = x + r + i * (2 * r + gap)
        if i < n:
            c.circle(cx, y, r, fill=col)
        else:
            c.circle(cx, y, r - 1.5, outline=wx.mix(col, wx.CARD, 0.55), width=3)


def keycap(c: wx.C, x: float, y: float, key: str, what: str, size: float = 20) -> float:
    kw = max(size * 1.7, c.tw(key, size, True) + size * 0.9)
    c.rect(x, y - size * 0.85, kw, size * 1.7, wx.TRACK, r=6, outline=wx.DIM, width=1.5)
    c.text(x + kw / 2, y, key, size, wx.TXT, anchor="mm", bold=True)
    return kw + 8 + c.text(x + kw + 8, y, what, size, wx.LABEL, anchor="lm")


class ScoreboardScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, board: str = "", title: str = "", tz: str = "UTC",
                 hour_format: str = "inherit", operator: bool = True, hold: bool = True, **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.board, self.title = str(board), str(title) or "Scoreboard"
        self.tz, self.hour_format, self.operator = zone(tz), hour_format, bool(operator)
        self.keys_here = False              # this display's keyboard operates the board
        self._scores: dict[str, int] = {}
        self._pulse: dict[str, float] = {}

    def set_operable(self, on: bool) -> None:
        if bool(on) != self.keys_here:
            self.keys_here, self._model_key = bool(on), None

    def render(self, t: float) -> Any:
        self._model_key = None      # the clock turns its second on its own time, not on the wall clock's
        return super().render(t)

    def model(self, view: Any, t: float) -> Hashable:
        reason = M.problem(view, self.board)
        row = None if view is None else M.board_row(view.facts, self.board)
        match = M.match_of(row, t) if row is not None else None
        if match is not None and match.clock is not None:    # only the face's text is drawn: no new picture within a second
            match = replace(match, clock=replace(match.clock, shown=0.0))
        pulse = []
        if match is not None:
            for side in S.SIDES:
                score = getattr(match, side).score
                if self._scores.get(side, score) != score:
                    self._pulse[side] = t + PULSE_S
                self._scores[side] = score
                if t < self._pulse.get(side, 0.0):
                    pulse.append(side)
        return match, reason, tuple(pulse), int(t // 60), self.alert, self.keys_here

    # ---- parts
    def parts(self, model: Any) -> list:
        m, reason, pulse, minute, alert, keys_here = model
        head_key = (None if m is None else (m.label, m.rules, m.period, m.home, m.away, m.winner, m.on,
                                           m.clock and (m.clock.state, m.clock.text)), reason, minute, alert,
                    keys_here)
        out = [("head", (0, 0, 1920, 116), head_key, lambda c: self._head(c, m, reason, minute * 60.0)),
               ("foot", (0, 1048, 1920, 32), 0, self._foot)]
        if m is None:
            out.append(("empty", (32, 124, 1856, 916), reason, lambda c: self._empty(c, reason)))
            return out
        stale = bool(reason)
        bottom = 860 if self.operator else 1040
        for side, x in (("home", 32), ("away", 1248)):
            team = getattr(m, side)
            out.append((side, (x, 124, 640, bottom - 124), (m.rules, team, side in pulse, stale),
                        lambda c, x=x, team=team, side=side: self._team(c, m, x, team, side in pulse, stale, bottom)))
        clock = m.clock and (m.clock.state, m.clock.text)
        out.append(("centre", (688, 124, 544, bottom - 124),
                    (m.rules, m.period, m.period_word, m.results, clock, m.home.sets, m.away.sets, m.home.colour,
                     m.away.colour, m.winner, stale),
                    lambda c: self._centre(c, m, stale, bottom)))
        if self.operator:
            out.append(("strip", (32, 876, 1856, 164), (m.rules, m.last, m.period, m.winner, keys_here, stale),
                        lambda c: self._strip(c, m, keys_here)))
        return out

    def _head(self, c: wx.C, m: M.Match | None, reason: str, now: float) -> None:
        when = datetime.fromtimestamp(now, self.tz)
        word, live, info, strip = reason or "No board", False, "", ""
        if m is not None and not reason:
            if m.winner:
                word = "Match over"
            elif m.clock is not None:
                word = {"running": "Clock running", "stopped": "Clock stopped", "ready": "Ready",
                        "ended": "Time"}[m.clock.state]
                live = m.clock.state == "running"
            else:
                word, live = ("Match on", True) if m.on else ("Ready", False)
        if m is not None:
            info = (f"{m.rules.sport.replace('_', ' ')} preset  ·  operated from "
                    + ("the keyboard" if self.keys_here else "the web page, Home Assistant or the API"))
            items = [f"SET {m.period}" if m.rules.sets else S.period_short(m.rules, m.period)
                     + (f" {m.clock.text}" if m.clock else ""),
                     f"{m.home.name.upper()} {m.home.score}", f"{m.away.name.upper()} {m.away.score}"]
            if m.rules.sets:
                items.append(f"{m.period_word.upper()}S {m.home.sets}-{m.away.sets}")
            if m.rules.fouls:
                items.append(f"TEAM FOULS {m.home.fouls}-{m.away.fouls}")
            if m.rules.timeouts and not m.rules.sets:
                items.append(f"TIMEOUTS LEFT {M.timeouts_left(m, m.home)}-{M.timeouts_left(m, m.away)}")
            serving = m.home if m.home.serving else m.away if m.away.serving else None
            if serving is not None:
                items.append(f"{serving.name.upper()} SERVING")
            strip = "    ".join(items)
        crit = self.alert[0] if self.alerts else 0
        alarms = [("crit", f"{crit} critical alert{'s' if crit != 1 else ''}")] if crit else []
        if reason:
            alarms.append(("unknown", reason))
        P.header(c, self.title, P.clock_label(when, self.hour_format), f"{when:%A}",
                 f"{when.day} {when:%B} {when.year}", live=live, live_word=word, info=info, strip=strip,
                 alarms=alarms, quiet="")

    def _foot(self, c: wx.C) -> None:
        P.footer(c, "The score is ttywall's own state, changed from the display keyboard, MQTT, the API or the web page"
                    "  ·  team names and colours are typed in")

    def _empty(self, c: wx.C, reason: str) -> None:
        P.card(c, 32, 124, 1856, 916, "Scoreboard", level="unknown")
        P.sev_glyph(c, 960, 520, 60, "unknown")
        c.text(960, 620, P.fit(c, (reason or "waiting for data").capitalize(), 40, 1600, True), 40, wx.TXT,
               anchor="ms", bold=True)

    def _team(self, c: wx.C, m: M.Match, x: float, team: M.Side, pulse: bool, stale: bool, bottom: int) -> None:
        w, h = 640, bottom - 124
        col = wx.UNKNOWN if stale else COLOURS.get(team.colour, wx.TXT)
        P.card(c, x, 124, w, h, level="unknown" if stale else "ok")
        if pulse:
            c.rect(x + 3, 127, w - 6, h - 6, wx.mix(col, wx.CARD, 0.78), r=12, outline=col, width=6)
        c.rect(x + 1, 125, w - 2, 16, col, r=12)
        c.rect(x + 1, 135, w - 2, 8, col)
        name, size = fit_name(c, team.name.upper(), 62, w - 80)
        c.text(x + w / 2, 238, name, size, wx.TXT, anchor="ms", bold=True)
        rows: list[tuple[str, int, int]] = []
        if m.rules.sets:
            rows.append((f"{m.period_word}s won", team.sets, m.rules.need))
        if m.rules.fouls:
            rows.append(("Team fouls", min(team.fouls, m.rules.fouls), m.rules.fouls))
        if m.rules.timeouts:
            rows.append(("Timeouts left", max(0, m.rules.timeouts - team.taken), m.rules.timeouts))
        extra = bottom - 860
        if stale:
            c.text(x + w / 2, 650 + extra / 2, "–", 300, wx.DIM, anchor="ms", bold=True)
        else:
            score = str(team.score)
            c.text(x + w / 2, 650 + extra / 2, score, c.fit(score, 400, w - 80, True), wx.TXT, anchor="ms", bold=True)
        if team.serving and not stale:
            c.circle(x + w / 2 - 70, 293, 10, fill=col)
            c.caps(x + w / 2 - 50, 301, "serving", 20, col)
        if not rows:
            return
        c.rect(x + 30, 700 + extra, w - 60, 1, wx.CARD_EDGE)
        y = 750 + extra
        for label, n, total in rows:
            c.caps(x + 34, y + 7, label, 20, wx.SOFT)
            if stale:
                c.text(x + w - 34, y + 7, "–", 20, wx.DIM, anchor="rs")
            elif total <= 8:
                pips(c, x + w - 34, y, n, total, col, anchor="r")
            else:
                c.text(x + w - 34, y + 10, f"{n} / {total}", 30, wx.TXT, anchor="rs", bold=True)
            y += 62

    def _centre(self, c: wx.C, m: M.Match, stale: bool, bottom: int) -> None:
        x, w, cx = 688, 544, 960
        P.card(c, x, 124, w, bottom - 124, level="unknown" if stale else "ok")
        r = m.rules
        drop = 0 if r.sets or m.clock is not None else 200      # nothing below it: the period takes the middle
        c.caps(cx, 190 + drop, m.period_word, 22, wx.LABEL, anchor="m")
        c.text(cx, 330 + drop, "–" if stale else str(m.period), 150, wx.TXT, anchor="ms", bold=True)
        if r.sets:
            c.caps(cx, 376, f"best of {BEST_OF.get(r.best_of, r.best_of)}  ·  to {self._target(m)}", 17, wx.LABEL,
                   anchor="m", bold=False)
        elif 1 < r.periods <= 8 and not stale:
            pips(c, cx, 376 + drop, min(m.period, r.periods), r.periods, wx.SOFT, r=10, gap=24, anchor="m")
        if not drop:
            c.rect(718, 420, 484, 1, wx.CARD_EDGE)
        home, away = (wx.UNKNOWN if stale else COLOURS.get(s.colour, wx.TXT) for s in (m.home, m.away))
        if r.sets:
            c.caps(cx, 470, f"{m.period_word}s", 22, wx.LABEL, anchor="m")
            c.text(cx - 50, 610, "–" if stale else str(m.home.sets), 150, home, anchor="rs", bold=True)
            c.text(cx, 596, ":", 110, wx.DIM, anchor="ms", bold=True)
            c.text(cx + 50, 610, "–" if stale else str(m.away.sets), 150, away, anchor="ls", bold=True)
            if m.winner:
                who = m.home if m.winner == "home" else m.away
                text, size = fit_name(c, f"{who.name} wins".upper(), 30, w - 60)
                c.text(cx, 664, text, size, wx.TXT, anchor="ms", bold=True)
        elif m.clock is not None:
            c.caps(cx, 470, "match clock", 22, wx.LABEL, anchor="m")
            face = "--:--" if stale else m.clock.text
            size = min(150.0, 150.0 * 484 / max(1.0, c.mono_width(face, 150)))
            c.mono(cx, 610, face, size, wx.TXT, anchor="ms", bold=True)
            if not stale:
                self._clock_word(c, cx, m.clock)
        # the running period alone would only repeat the two big numbers
        shown = [] if stale or (len(m.results) < 2 and not r.sets) else list(m.results)[-4:]
        if not shown:
            return
        c.rect(718, 700, 484, 1, wx.CARD_EDGE)
        step = 160 if len(shown) <= 3 else 484 / len(shown)
        size = 38 if len(shown) <= 3 else 30
        x0 = cx - step * (len(shown) - 1) / 2
        for i, (n, a, b, current) in enumerate(shown):
            rx = x0 + i * step
            c.caps(rx, 742, f"{m.period_word} {n}" if r.sets else S.period_short(r, n), 17, wx.LABEL, anchor="m")
            lead_a = wx.SOFT if not r.sets else wx.TXT if a > b else wx.LABEL
            lead_b = wx.SOFT if not r.sets else wx.TXT if b > a else wx.LABEL
            c.text(rx - 12, 800, str(a), size, lead_a, anchor="rs", bold=True)
            c.text(rx, 797, ":", size * 0.84, wx.DIM, anchor="ms")
            c.text(rx + 12, 800, str(b), size, lead_b, anchor="ls", bold=True)
            if current:
                c.rect(rx - 58, 818, 116, 4, wx.mix(wx.TXT, wx.CARD, 0.5), r=2)

    def _clock_word(self, c: wx.C, cx: float, clock: S.Clock) -> None:
        """Running, stopped or time: in words and with a mark of its own shape, not by colour alone."""
        word = {"running": "running", "stopped": "stopped (paused)", "ready": "ready", "ended": "time is up"}[clock.state]
        col = wx.LIVE if clock.state == "running" else wx.TXT
        width = c.tw(word.upper(), 20, True) * 1.16
        left = cx - (width + 30) / 2
        if clock.state == "running":
            c.circle(left + 8, 655, 8, fill=col)
        else:
            c.rect(left + 1, 646, 5, 18, col)
            c.rect(left + 11, 646, 5, 18, col)
        c.caps(left + 28, 662, word, 20, col)

    def _target(self, m: M.Match) -> int:
        return S.set_target(m.rules, {"home_sets": m.home.sets, "away_sets": m.away.sets})

    def _strip(self, c: wx.C, m: M.Match, keys_here: bool) -> None:
        P.card(c, 32, 876, 1856, 164)
        c.caps(54, 908, "last entry", 15)
        last = m.last or "Nothing entered yet"
        size = max(18.0, c.fit(last, 44, 600, True))
        c.text(54, 968, P.fit(c, last, size, 620, True), size, wx.TXT if m.last else wx.LABEL, bold=True)
        rules = m.rules
        if rules.sets:
            then = f"a {m.period_word.lower()} goes to {self._target(m)}, two points clear" + (f", {rules.cap} at most" if rules.cap else "")
        elif rules.periods and m.period < rules.periods:
            then = f"then  {ordinal(m.period + 1)} {m.period_word.lower()}"
            if rules.clock == "down":
                then += f"  {S.T.clock_text(rules.length)[0]}"
        else:
            then = ""
        undo = "U takes it back" if keys_here else "Undo takes it back"
        c.text(54, 1012, P.fit(c, "  ·  ".join(t for t in (undo if m.last else "", then) if t), 22, 620), 22, wx.LABEL)
        c.rect(700, 900, 1, 116, wx.CARD_EDGE)
        if not keys_here:
            c.caps(730, 908, "operating", 15)
            c.text(730, 968, "From the Boards page, Home Assistant or the API. Display keys need operate mode.", 20,
                   wx.LABEL, anchor="lm")
            return
        c.caps(730, 908, "keys on this display", 15)
        keys = K.score_key_caps(rules)
        size = 20.0
        while size > 13 and sum(max(size * 1.7, c.tw(k, size, True) + size * 0.9) + 8 + c.tw(t, size) + 22
                                for k, t in keys) > 1856 - 730:
            size -= 1
        x = 730.0
        for k, what in keys:
            x += keycap(c, x, 968, k, what, size) + 22
