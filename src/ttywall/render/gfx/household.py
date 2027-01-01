"""The household board page (#825): ``graphics: {scene: household, source}``. Top left the bin for tonight, drawn in its
colour; dinner; whose turn it is. Below what is coming up, the days to the next marked date, and when to leave for the
bus with a word about the weather (companions ``transit`` and ``weather``). Names only as the privacy level allows.
Pillow only, no I/O."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Hashable, Mapping

from ttywall.render import householdmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

# identities (a bin's or a person's colour), never states: no amber and no red
BIN_COLOURS = {"grey": (128, 136, 150), "blue": (64, 140, 236), "green": (86, 176, 104), "brown": (150, 104, 70),
               "black": (78, 86, 102), "purple": (148, 112, 220), "white": (206, 212, 224)}
PEOPLE = (wx.COLD, wx.PRESS, wx.HUMID, (240, 140, 190), wx.RAIN, wx.SOFT)
WEATHER_DAYS_BEFORE = 12        # before noon the hint is for today, after it for tomorrow
PLATE, PLATE_IN = (206, 212, 224), (176, 184, 200)


def colour(i: int) -> tuple:
    return PEOPLE[i % len(PEOPLE)] if i >= 0 else wx.LABEL


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def leave_by(view: Any, now: float, walk: int) -> tuple | None:
    """The first departure that can still be walked to: ``(leave at, departs at, route, stop)``; None without one."""
    if view is None or view.status.state.value != "fresh":
        return None
    best: tuple | None = None
    for it in view.items:
        lb = it.labels
        if lb.get("kind") != "departure" or lb.get("cancelled"):
            continue
        try:
            t = int(float(lb.get("time")))
        except (TypeError, ValueError, OverflowError):
            continue
        if t - walk * 60 >= now and (best is None or t < best[1]):
            best = (t - walk * 60, t, str(lb.get("route") or "")[:6], str(lb.get("stop_name") or lb.get("stop") or "")[:60])
    return best


def _sky(code: Any) -> str:
    c = int(code) if isinstance(code, (int, float)) and not isinstance(code, bool) else 3
    if c <= 1:
        return "sun"
    if c == 2:
        return "partly"
    if c >= 95:
        return "thunder"
    if 71 <= c <= 77 or c in (85, 86):
        return "snow"
    if 51 <= c <= 67 or 80 <= c <= 82:
        return "rain"
    return "cloudy"


def weather_hint(view: Any, now: datetime) -> tuple[str, str] | None:
    """``(icon, words)`` about today's or tomorrow's weather, None when nothing current is known."""
    if view is None or view.status.state.value != "fresh":
        return None
    tomorrow = now.hour >= WEATHER_DAYS_BEFORE
    want = date.fromordinal(now.date().toordinal() + tomorrow).isoformat()
    row = next((d for d in view.facts.get("daily") or () if isinstance(d, Mapping) and d.get("date") == want), None)
    if row is None:
        return None
    day = "tomorrow" if tomorrow else "today"
    pop, low, high = _num(row.get("pop")), _num(row.get("low")), _num(row.get("high"))
    freezing = 32 if str(view.facts.get("temp_unit") or "").endswith("F") else 0
    sky = _sky(row.get("code"))
    if sky == "snow":
        return "snow", f"Snow {day}: dress warm"
    if pop is not None and pop >= 50:
        return "rain", f"Rain {day}: take a coat"
    if low is not None and low <= freezing:
        return sky, f"Frost {day}: dress warm"
    if high is None:
        return None
    return sky, f"{day.capitalize()} up to {round(high)}°".replace("-", "−")


class HouseholdScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", hour_format: str = "24h",
                 privacy: str = "source", walk: int = 5, weather: str = "", transit: str = "", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.hour_format = str(title), hour_format
        self.privacy = privacy if privacy in ("initials", "hidden") else "names"
        self.walk, self.has_weather, self.has_transit = int(walk), bool(weather), bool(transit)
        self._companions: dict[str, Any] = {}

    def set_companions(self, views: Mapping[str, Any]) -> None:
        self._companions = dict(views)
        self._model_key = None

    def model(self, view: Any, t: float) -> Hashable:
        minute = float(int(t // 60) * 60)
        home = M.home_of(view, minute, self.privacy)
        if home is None:
            return None, M.problem(view) or "waiting for data", int(minute), None, None, self.alert
        now = datetime.fromtimestamp(minute, M.zone(home.tz))
        bus = self._companions.get("transit")
        bus_state = "" if bus is not None and bus.status.state.value == "fresh" else "no current departures"
        leave = (leave_by(bus, t, self.walk), bus_state) if self.has_transit else None
        hint = weather_hint(self._companions.get("weather"), now) if self.has_weather else None
        return home, "", int(minute), leave, hint, self.alert

    # ---- parts
    def parts(self, model: Any) -> list:
        home, reason, minute, leave, hint, alert = model
        head = (None if home is None else (home.state, home.title, home.collection, home.dinner[0], home.mark,
                                           home.level, home.date), reason, minute, leave, alert)
        out = [("head", (0, 0, 1920, 116), head, lambda c: self._head(c, home, reason, float(minute), leave)),
               ("foot", (0, 1048, 1920, 32), None if home is None else home.level, lambda c: self._foot(c, home))]
        if home is None:
            out.append(("empty", (32, 124, 1856, 916), reason, lambda c: self._empty(c, reason)))
            return out
        out += [
            ("bin", (32, 124, 640, 520), (home.state, home.collection, home.later, home.bins_none, home.bins_error,
                                          home.date), lambda c: self._bin(c, home)),
            ("dinner", (688, 124, 600, 520), (home.state, home.dinner, home.dinner_error),
             lambda c: self._dinner(c, home)),
            ("turns", (1304, 124, 584, 520), (home.state, home.turns), lambda c: self._turns(c, home)),
            ("events", (32, 660, 800, 380), (home.state, home.events, home.has_events, home.events_error),
             lambda c: self._events(c, home)),
            ("mark", (848, 660, 420, 380), (home.state, home.mark), lambda c: self._mark(c, home)),
            ("leave", (1284, 660, 604, 380), (leave, hint), lambda c: self._leave(c, home, leave, hint))]
        return out

    def _clock(self, t: float, tz: str) -> str:
        return M.clock(datetime.fromtimestamp(t, M.zone(tz)), self.hour_format)

    def _head(self, c: wx.C, home: M.Home | None, reason: str, now: float, leave: Any) -> None:
        at = datetime.fromtimestamp(now, M.zone(home.tz if home else "UTC"))
        word, live, strip, info = reason, False, [], ""
        if home is not None:
            live = not home.state
            word = home.state.capitalize() if home.state else "Home"
            info = "names hidden" if home.level == "hidden" else ""
            col = home.collection
            if col and col.days <= 1:
                names = " and ".join(b["name"] for b in col.bins)
                strip.append(f"{names} out {'tonight' if col.days else 'now'}")
            today = home.dinner[0]
            if today.dish:
                strip.append(f"Dinner: {today.dish}" + (f", {M.time_text(today.time, self.hour_format)}"
                                                        if today.time else ""))
            if leave and leave[0]:
                strip.append(f"Leave by {self._clock(leave[0][0], home.tz)}")
            if home.mark:
                strip.append(f"{home.mark.name} today" if not home.mark.days else
                             f"{home.mark.name} in {home.mark.days} day{'s' if home.mark.days != 1 else ''}")
        crit = self.alert[0] if self.alerts else 0
        alarms = [("crit", f"{crit} critical alert{'s' if crit != 1 else ''}")] if crit else []
        if reason or (home is not None and home.state):
            alarms.append(("unknown", reason or home.state))
        P.header(c, self.title or (home.title if home else "Household"), P.clock_label(at, self.hour_format),
                 f"{at:%A}", f"{at.day} {at:%B} {at.year}", live=live, live_word=word, info=info,
                 strip="  ·  ".join(strip), alarms=alarms, quiet="", strip_mono=False)

    def _foot(self, c: wx.C, home: M.Home | None) -> None:
        who = {"names": "first names only", "initials": "initials only", "hidden": "names are hidden"}
        P.footer(c, "Bin days and events from the household's calendars  ·  dinner and turns from its own lists  ·  "
                    + who[home.level if home else "hidden"])

    def _empty(self, c: wx.C, reason: str) -> None:
        P.card(c, 32, 124, 1856, 916, "Household", level="unknown")
        P.sev_glyph(c, 960, 520, 60, "unknown")
        c.text(960, 620, P.fit(c, reason.capitalize(), 40, 1600, True), 40, wx.TXT, anchor="ms", bold=True)

    def _warn(self, c: wx.C, x: float, y: float, w: float, words: str) -> None:
        P.sev_glyph(c, x + 13, y - 8, 24, "unknown")
        c.text(x + 36, y, P.fit(c, words.capitalize(), 24, w - 36), 24, wx.SOFT)

    # ---- the bin
    def _bin(self, c: wx.C, home: M.Home) -> None:
        x, y, w, h = 32, 124, 640, 520
        col = home.collection
        title = "Tonight" if col and col.days == 1 else "This morning" if col and col.days == 0 else "Bins"
        P.card(c, x, y, w, h, title, level="unknown" if home.state or home.bins_error else "ok")
        if col is None:
            c.text(x + w / 2, y + 260, P.fit(c, home.bins_none.capitalize(), 34, w - 60), 34, wx.SOFT, anchor="ms")
            if home.bins_error:
                self._warn(c, x + 30, y + h - 32, w - 60, home.bins_error)
            return
        stale = bool(home.state)
        lead = "Put out the" if col.days <= 1 else f"Next: {M.when(col.date, home.date, long=True)}"
        c.text(x + 30, y + 104, P.fit(c, lead, 44, w - 60), 44, wx.SOFT)
        shown = col.bins[:2]
        collected = ("Collected this morning" if col.days == 0 else f"Collected {col.date:%A} morning" if col.days == 1
                     else f"{(col.date - home.date).days} days from now")
        if len(shown) == 1:
            b = shown[0]
            tint = wx.UNKNOWN if stale else BIN_COLOURS.get(b["colour"], BIN_COLOURS["grey"])
            big = col.days <= 1
            _wheelie(c, x + 44, y + (140 if big else 190), 330 if big else 250, tint, b["icon"])
            tx, room = x + 300, w - 324
            words = b["name"].split()
            head, tail = (words[0], " ".join(words[1:])) if len(words) > 1 else (b["name"], "")
            ink = wx.mix(tint, wx.TXT, 0.35) if b["colour"] == "black" else tint
            size = max(44, min(104, c.fit(head, 104, room, True)))
            c.text(tx, y + 240, P.fit(c, head, size, room, True), size, ink, bold=True)
            if tail:
                size = max(36, min(92, c.fit(tail, 92, room, True)))
                c.text(tx, y + 336, P.fit(c, tail, size, room, True), size, wx.TXT, bold=True)
            c.text(tx, y + 396, P.fit(c, b["contents"], 30, room), 30, wx.TXT)
            for n, line in enumerate(_wrap(c, collected, 26, room)):
                c.text(tx, y + 440 + n * 32, line, 26, wx.LABEL)
        else:
            for k, b in enumerate(shown):
                bx = x + 30 + k * 300
                tint = wx.UNKNOWN if stale else BIN_COLOURS.get(b["colour"], BIN_COLOURS["grey"])
                _wheelie(c, bx + 66, y + 130, 240, tint, b["icon"])
                c.text(bx + 140, y + 420, P.fit(c, b["name"], 44, 280, True), 44, wx.TXT, anchor="ms", bold=True)
                c.text(bx + 140, y + 454, P.fit(c, b["contents"], 24, 280), 24, wx.SOFT, anchor="ms")
            if len(col.bins) > 2:  # no room for a third drawing: it is named
                collected = f"Also {', '.join(b['name'] for b in col.bins[2:])}  ·  {collected}"
            c.text(x + 30, y + 486, P.fit(c, collected, 22, w - 60), 22, wx.LABEL)
        if home.bins_error:
            self._warn(c, x + 30, y + h - 16, w - 60, home.bins_error)
        elif home.later and len(shown) == 1:
            n = home.later[0]
            line = f"Then {', '.join(b['name'] for b in n.bins)}, {M.when(n.date, home.date)}"
            c.text(x + 30, y + h - 20, P.fit(c, line, 22, w - 60), 22, wx.LABEL)

    # ---- dinner
    def _dinner(self, c: wx.C, home: M.Home) -> None:
        x, y, w, h = 688, 124, 600, 520
        P.card(c, x, y, w, h, "Dinner today", level="unknown" if home.state or home.dinner_error else "ok")
        today, tomorrow = home.dinner
        mid = x + w / 2
        _plate(c, mid, y + 128, 56)
        lines = _wrap(c, today.dish, 64, w - 60) if today.dish else []
        for k, line in enumerate(lines):
            c.text(mid, y + 270 + k * 70, line, 64, wx.SOFT if home.state else wx.TXT, anchor="ms", bold=True)
        if not lines:
            c.text(mid, y + 270, "Nothing planned", 40, wx.LABEL, anchor="ms")
        yy = y + 270 + max(0, len(lines) - 1) * 70 + 62
        line = M.cooks_line(today, self.hour_format)
        if today.dish and line:
            discs = 44 * len(today.cooks)
            room = w - 70 - discs
            size = 32.0
            while size > 24 and c.tw(line, size) > room:
                size -= 1
            line = P.fit(c, line, size, room)
            left = mid - (discs + c.tw(line, size)) / 2
            for k, (who, i) in enumerate(today.cooks):
                _disc(c, left + 20 + k * 44, yy - 10, 20, who, i)
            c.text(left + discs + (4 if discs else 0), yy - 10, line, size, wx.SOFT, anchor="lm")
        if home.dinner_error:
            self._warn(c, x + 30, y + h - 96, w - 60, home.dinner_error)
        c.line([(x + 30, y + h - 76), (x + w - 30, y + h - 76)], wx.CARD_EDGE, width=2, round_cap=False)
        used = c.text(x + 30, y + h - 30, "Tomorrow", 26, wx.LABEL)
        c.text(x + w - 30, y + h - 30, P.fit(c, tomorrow.dish or "nothing planned", 28, w - 90 - used), 28, wx.SOFT,
               anchor="rs")

    # ---- turns
    def _turns(self, c: wx.C, home: M.Home) -> None:
        x, y, w, h = 1304, 124, 584, 520
        P.card(c, x, y, w, h, "Whose turn today", level="unknown" if home.state else "ok")
        if not home.turns:
            c.text(x + w / 2, y + 260, "No turns in the source", 34, wx.LABEL, anchor="ms")
            return
        fits = 8
        shown = home.turns if len(home.turns) <= fits else home.turns[:fits - 1]
        rows = len(shown) + (len(shown) < len(home.turns))
        rh = min(112.0, (h - 70) / rows)
        size = min(38.0, rh * 0.52)
        for k, t in enumerate(shown):
            ry = y + 60 + k * rh
            if k:
                c.line([(x + 26, ry), (x + w - 26, ry)], wx.CARD_EDGE, width=2, round_cap=False)
            cy = ry + rh / 2
            right = x + w - 30
            tint = wx.DIM if t.done else colour(t.i)
            if t.done:
                _tick(c, right - 14, cy, 28, wx.LABEL)
                right -= 44
            if t.who:
                names = home.level == "names"
                used = 0.0
                if names:
                    who = P.fit(c, t.who, size, 190, True)
                    c.text(right, cy, who, size, tint, anchor="rm", bold=True)
                    used = c.tw(who, size, True) + 14
                r = min(24.0, rh * 0.34)
                _disc(c, right - used - r, cy, r, t.who, t.i, dim=t.done, whole=not names)
                right -= used + 2 * r + 18
            c.text(x + 30, cy, P.fit(c, t.task, size, right - x - 40), size, wx.LABEL if t.done else wx.TXT,
                   anchor="lm")
        if len(shown) < len(home.turns):
            c.text(x + 30, y + 60 + len(shown) * rh + rh / 2, f"+{len(home.turns) - len(shown)} more", 24, wx.LABEL,
                   anchor="lm")

    # ---- coming up
    def _events(self, c: wx.C, home: M.Home) -> None:
        x, y, w, h = 32, 660, 800, 380
        P.card(c, x, y, w, h, "Coming up", level="unknown" if home.state or home.events_error else "ok")
        shown = home.events[:4]
        if not shown:
            words = ("Nothing in the next two weeks" if home.has_events else "No family calendar")
            c.text(x + w / 2, y + 200, words, 34, wx.LABEL, anchor="ms")
        times = [M.clock_of(e, home.tz, self.hour_format) for e in shown]
        tsize = 28 if self.hour_format == "12h" else 34
        tw = max((c.tw(t, tsize) for t in times), default=0)
        dw = max((c.tw(e.day, 34, True) for e in shown), default=0)
        room = h - 70 - (40 if home.events_error else 0)
        er = room / 4
        for k, (e, at) in enumerate(zip(shown, times)):
            cy = y + 58 + k * er + er / 2
            c.text(x + 30, cy, e.day, 34, wx.COLD, anchor="lm", bold=True)
            tx = x + 30 + dw + 20
            c.text(tx, cy, at, tsize, wx.SOFT, anchor="lm")
            right = x + w - 30
            left = tx + tw + 22
            # the name stands beside the disc only where the title keeps all its room
            named = (home.level == "names" and len(e.people) == 1
                     and c.tw(e.title, 36) <= right - 62 - c.tw(e.people[0][0], 30) - left)
            for who, i in reversed(e.people):
                if named:
                    name = P.fit(c, who, 30, 150)
                    c.text(right, cy, name, 30, wx.TXT, anchor="rm")
                    right -= c.tw(name, 30) + 12
                _disc(c, right - 20, cy, 20, who, i, whole=home.level != "names")
                right -= 50
            c.text(left, cy, P.fit(c, e.title, 36, right - left - 6), 36, wx.TXT, anchor="lm")
        if home.events_error:
            self._warn(c, x + 30, y + h - 22, w - 60, home.events_error)

    # ---- the next marked date
    def _mark(self, c: wx.C, home: M.Home) -> None:
        x, y, w, h = 848, 660, 420, 380
        P.card(c, x, y, w, h, "Marked date", level="unknown" if home.state else "ok")
        m = home.mark
        if m is None:
            c.text(x + w / 2, y + 200, "No date marked", 34, wx.LABEL, anchor="ms")
            return
        if m.days == 0:
            c.text(x + 30, y + 180, "Today", 110, wx.TXT, bold=True)
        else:
            used = c.text(x + 30, y + 186, str(m.days), c.fit(str(m.days), 150, 200, True), wx.TXT, bold=True)
            c.text(x + 50 + used, y + 140, "day" if m.days == 1 else "days", 54, wx.TXT)
            c.text(x + 50 + used, y + 186, "to go", 36, wx.SOFT)
        for k in range(min(m.days, 21)):                # a dot for every day left
            c.circle(x + 46 + (k % 7) * 55, y + 232 + (k // 7) * 34, 13, fill=wx.mix(wx.SUN, wx.CARD, 0.45))
        day = f"{m.date:%a} {m.date.day} {m.date:%b}"
        c.text(x + 30, y + h - 30, P.fit(c, f"{m.name}, {day}", 26, w - 60), 26, wx.LABEL)

    # ---- leaving
    def _leave(self, c: wx.C, home: M.Home, leave: Any, hint: tuple | None) -> None:
        x, y, w, h = 1284, 660, 604, 380
        bus, state = leave if leave else (None, "")
        P.card(c, x, y, w, h, "Next bus" if self.has_transit else "Weather", level="unknown" if state else "ok")
        if self.has_transit:
            if bus is None:
                words = state.capitalize() or "No departure to walk to"
                c.text(x + 30, y + 150, P.fit(c, words, 36, w - 60), 36, wx.SOFT)
            else:
                at, dep, route, stop = bus
                c.text(x + 30, y + 98, "Leave by", 38, wx.SOFT)
                size = 118 if self.hour_format != "12h" else 96
                c.text(x + 30, y + 208, self._clock(at, home.tz), size, wx.TXT, bold=True)
                used = 0.0
                if route:
                    used = max(84.0, c.tw(route, 30, True) + 30)
                    c.rect(x + 30, y + 236, used, 50, wx.TRACK, r=10, outline=wx.CARD_EDGE, width=2)
                    c.text(x + 30 + used / 2, y + 261, route, 30, wx.TXT, anchor="mm", bold=True)
                    used += 18
                line = f"at {self._clock(dep, home.tz)}" + (f" from {stop}" if stop else "")
                c.text(x + 30 + used, y + 272, P.fit(c, line, 30, w - 60 - used), 30, wx.TXT)
        if hint:
            icon, words = hint
            yy = y + 336 if self.has_transit else y + 190
            wx.icon(c, icon, x + 60, yy - 4, 58)
            c.text(x + 118, yy + 6, P.fit(c, words, 28, w - 148), 28, wx.SOFT)
        elif not self.has_transit:
            c.text(x + 30, y + 150, "No current forecast" if self.has_weather else "No weather source", 36, wx.LABEL)


# ---------------------------------------------------------------- drawing


def _wrap(c: wx.C, s: str, size: float, room: float) -> list[str]:
    """At most two lines; the second is cut with an ellipsis."""
    words = s.split()
    first: list[str] = []
    while words and (not first or c.tw(" ".join((*first, words[0])), size, True) <= room):
        first.append(words.pop(0))
    return [P.fit(c, line, size, room, True) for line in (" ".join(first), " ".join(words)) if line]


def _disc(c: wx.C, cx: float, cy: float, r: float, who: str, i: int, *, dim: bool = False, whole: bool = False) -> None:
    """A person: their colour with the first letter, or (``whole``) their initials."""
    c.circle(cx, cy, r, fill=wx.mix(colour(i), wx.CARD, 0.55) if dim else colour(i))
    s = who[:3] if whole else who[:1].upper()
    size = r * (1.1 if len(s) < 2 else 0.9 if len(s) < 3 else 0.72)
    c.text(cx, cy + 1, s, size, P.INK, anchor="mm", bold=True)


def _tick(c: wx.C, cx: float, cy: float, s: float, col: tuple) -> None:
    r = s / 2
    c.line([(cx - r * 0.9, cy), (cx - r * 0.25, cy + r * 0.65), (cx + r * 0.95, cy - r * 0.65)], col, width=4)


def _wheelie(c: wx.C, x: float, y: float, h: float, col: tuple, icon: str) -> None:
    """A wheelie bin of height ``h`` with its top left corner at (x, y); about 0.72 h wide."""
    w = h * 0.62
    dark, light = wx.mix(col, (0, 0, 0), 0.32), wx.mix(col, (255, 255, 255), 0.22)
    top, bot = y + h * 0.17, y + h * 0.95
    c.poly([(x + w * 0.04, top), (x + w * 0.96, top), (x + w * 0.86, bot), (x + w * 0.14, bot)], col)
    c.rect(x - w * 0.03, y + h * 0.07, w * 1.06, h * 0.11, light, r=h * 0.03)
    c.rect(x + w * 0.9, y + h * 0.02, w * 0.2, h * 0.07, dark, r=h * 0.02)
    c.rect(x + w * 0.06, top, w * 0.88, h * 0.035, dark)
    _emblem(c, x + w * 0.5, y + h * 0.52, h * 0.15, icon, wx.mix(col, (255, 255, 255), 0.7), col)
    c.circle(x + w * 0.8, y + h * 0.92, h * 0.085, fill=wx.CARD)
    c.circle(x + w * 0.8, y + h * 0.92, h * 0.07, fill=(70, 78, 92))
    c.circle(x + w * 0.8, y + h * 0.92, h * 0.026, fill=(150, 158, 172))


def _emblem(c: wx.C, cx: float, cy: float, r: float, icon: str, ink: tuple, bg: tuple) -> None:
    """The sign on the bin's front; ``general`` has ribs instead."""
    lw = max(2.0, r * 0.16)
    if icon == "paper":
        c.rect(cx - r * 0.6, cy - r * 0.8, r * 1.2, r * 1.6, ink, r=r * 0.1)
        for k in (-0.4, 0.0, 0.4):
            c.line([(cx - r * 0.36, cy + r * k), (cx + r * 0.36, cy + r * k)], bg, width=lw * 0.6, round_cap=False)
    elif icon == "glass":
        c.rect(cx - r * 0.2, cy - r, r * 0.4, r * 0.6, ink, r=r * 0.08)
        c.rect(cx - r * 0.45, cy - r * 0.5, r * 0.9, r * 1.5, ink, r=r * 0.3)
    elif icon == "organic":
        c.poly([(cx - r * 0.8, cy + r * 0.6), (cx - r * 0.6, cy - r * 0.3), (cx, cy - r * 0.75), (cx + r * 0.9, cy - r * 0.8),
                (cx + r * 0.75, cy + r * 0.1), (cx + r * 0.2, cy + r * 0.65)], ink)
        c.line([(cx - r * 0.9, cy + r * 0.85), (cx + r * 0.4, cy - r * 0.35)], bg, width=lw * 0.7)
    elif icon == "garden":
        c.line([(cx, cy + r), (cx, cy - r * 0.2)], ink, width=lw)
        c.circle(cx, cy - r * 0.45, r * 0.5, fill=ink)
        c.circle(cx - r * 0.45, cy - r * 0.05, r * 0.38, fill=ink)
        c.circle(cx + r * 0.45, cy - r * 0.05, r * 0.38, fill=ink)
    elif icon == "recycling":
        pts = [(cx, cy - r * 0.85), (cx + r * 0.8, cy + r * 0.55), (cx - r * 0.8, cy + r * 0.55)]
        for k, a in enumerate(pts):                      # three arrows round a triangle
            b = pts[(k + 1) % 3]
            mx, my = a[0] + (b[0] - a[0]) * 0.75, a[1] + (b[1] - a[1]) * 0.75
            c.line([(a[0] + (b[0] - a[0]) * 0.15, a[1] + (b[1] - a[1]) * 0.15), (mx, my)], ink, width=lw)
            dx, dy = (b[0] - a[0]) / (r * 1.6), (b[1] - a[1]) / (r * 1.6)
            c.poly([(mx + dx * r * 0.34, my + dy * r * 0.34), (mx - dy * r * 0.26, my + dx * r * 0.26),
                    (mx + dy * r * 0.26, my - dx * r * 0.26)], ink)
    else:
        for k in (-0.6, 0.0, 0.6):
            c.line([(cx + r * k, cy - r * 0.7), (cx + r * k * 0.9, cy + r * 1.3)], wx.mix(bg, (0, 0, 0), 0.32),
                   width=lw)


def _plate(c: wx.C, cx: float, cy: float, r: float) -> None:
    c.circle(cx, cy, r, fill=PLATE)
    c.circle(cx, cy, r * 0.68, fill=PLATE_IN)
    fx, kx = cx - r * 1.42, cx + r * 1.42
    for dx in (-0.12, 0, 0.12):
        c.line([(fx + dx * r, cy - r * 0.9), (fx + dx * r, cy - r * 0.35)], wx.SOFT, width=r * 0.07)
    c.line([(fx - r * 0.12, cy - r * 0.35), (fx + r * 0.12, cy - r * 0.35)], wx.SOFT, width=r * 0.07)
    c.line([(fx, cy - r * 0.35), (fx, cy + r * 0.9)], wx.SOFT, width=r * 0.09)
    c.line([(kx, cy - r * 0.9), (kx, cy + r * 0.9)], wx.SOFT, width=r * 0.09)
    c.poly([(kx, cy - r * 0.92), (kx + r * 0.2, cy - r * 0.6), (kx + r * 0.2, cy), (kx, cy + r * 0.05)], wx.SOFT)
