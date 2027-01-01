"""The "Rocket launches" page (#820): ``graphics: {scene: launches, source}``. The next launch with its countdown as
the large number, a plain drawn rocket (the same for every vehicle: no logos, no photographs), the count as a rail in
the hour around liftoff, the launches after it and a world map of the sites. It reads ``render/launchesmodel.py`` only.
A list that is not fresh shows no countdown. Pillow only, no I/O."""
from __future__ import annotations

from typing import Any, Hashable

from ttywall.render import launchesmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.worldmap import WorldMap
from ttywall.render.transitmodel import zone

ACCENT = wx.HUMID           # the page's own colour: never a state
BODY, SHADE, STEEL = wx.MOON, wx.mix(wx.MOON, wx.CARD, 0.3), wx.mix(wx.LABEL, wx.CARD, 0.45)
ROW_BG = wx.mix(wx.CARD, wx.CARD_EDGE, 0.3)
HERO = (32, 124, 1856, 476)
LIST = (32, 616, 1040, 424)
SITES = (1088, 616, 800, 424)
COUNT_SIZE, COUNT_ROOM = 196, 1260
RAIL_X = (352, 1856)
RAIL_Y = 526
LABEL_GAP = 170             # the least distance of two named points of the rail
# timeline words of Launch Library 2 -> the word on the rail, most wanted first
MILESTONES = (("Prop Load", "Fuelling"), ("Engine Chill", "Engine chill"), ("SECO-1", "Orbit"),
              ("GO for Prop Load", "Go / no-go poll"), ("MECO", "Engine cutoff"), ("Startup", "Terminal count"),
              ("GO for Launch", "Go for launch"), ("Fairing Separation", "Fairing off"), ("Max-Q", "Max-Q"))
SHORT = {"go": "Go", "tbc": "TBC", "tbd": "TBD", "hold": "Hold", "inflight": "In flight", "success": "Success",
         "deployed": "Deployed", "partial": "Partial", "failure": "Failure", "unknown": "?"}


def rocket(c: wx.C, cx: float, base: float, h: float) -> None:
    """A plain rocket with two boosters on its pad, flat shapes only (no real vehicle)."""
    w = h * 0.13
    top = base - h
    tx = cx - w * 2.7
    c.rect(tx - 5, top + h * 0.12, 10, h * 0.88, STEEL)
    step = h * 0.88 / 9
    for i in range(9):
        y0 = top + h * 0.12 + i * step
        c.line([(tx - 16, y0), (tx + 16, y0 + step)], STEEL, width=2, round_cap=False)
        c.line([(tx + 16, y0), (tx - 16, y0 + step)], STEEL, width=2, round_cap=False)
    c.rect(tx - 17, top + h * 0.12, 3, h * 0.88, STEEL)
    c.rect(tx + 14, top + h * 0.12, 3, h * 0.88, STEEL)
    for f in (0.3, 0.62):
        c.rect(tx, top + h * f, cx - tx, 6, STEEL)
    for s in (-1, 1):
        bx = cx + s * w * 0.95
        c.poly([(bx - w * 0.3, base - h * 0.42), (bx, base - h * 0.5), (bx + w * 0.3, base - h * 0.42)], SHADE)
        c.rect(bx - w * 0.3, base - h * 0.42, w * 0.6, h * 0.40, SHADE)
        c.poly([(bx - w * 0.22, base - h * 0.02), (bx + w * 0.22, base - h * 0.02), (bx + w * 0.34, base + 8),
                (bx - w * 0.34, base + 8)], STEEL)
    c.poly([(cx - w / 2, top + h * 0.16), (cx - w * 0.3, top + h * 0.05), (cx, top), (cx + w * 0.3, top + h * 0.05),
            (cx + w / 2, top + h * 0.16)], BODY)
    c.rect(cx - w / 2, top + h * 0.16, w, h * 0.82, BODY)
    c.rect(cx, top + h * 0.16, w / 2, h * 0.82, wx.mix(BODY, SHADE, 0.45))
    c.rect(cx - w / 2, top + h * 0.40, w, h * 0.022, ACCENT)
    c.rect(cx - w / 2, top + h * 0.165, w, h * 0.012, STEEL)
    c.poly([(cx - w * 0.36, base - h * 0.02), (cx + w * 0.36, base - h * 0.02), (cx + w * 0.5, base + 8),
            (cx - w * 0.5, base + 8)], STEEL)
    c.rect(cx - 140, base + 8, 264, 12, STEEL, r=3)
    c.rect(cx - 150, base + 20, 284, 5, wx.mix(STEEL, wx.CARD, 0.4), r=2)


def tag(at: int) -> str:
    sign = "−" if at <= 0 else "+"
    return f"T{sign}{abs(at)}s" if 0 < abs(at) < 60 else f"T{sign}{round(abs(at) / 60)}"


def rail_points(x: M.Launch, at: Any) -> list[tuple[int, str, bool]]:
    """``(seconds from liftoff, word, is liftoff)`` of the named points: liftoff, then the source's timeline as far
    as the words have room (``at``: seconds -> x). Without a timeline: the end of the window and liftoff only."""
    lo, hi = M.RAIL
    chosen = [(0, "LIFTOFF", True)]
    found = []
    for name, word in MILESTONES:
        found += [(t, word, False) for t, w in x.timeline if w == name][:1]
    if not x.timeline and x.window_end is not None and 0 < x.window_end - x.net <= hi:
        found.append((int(x.window_end - x.net), "Window closes", False))
    for p in found:
        if lo < p[0] <= hi and all(abs(at(p[0]) - at(q[0])) >= LABEL_GAP for q in chosen):
            chosen.append(p)
    return sorted(chosen)


def in_rail(x: M.Launch, now: float) -> bool:
    left = x.net - now
    return x.precision == "minute" and x.status not in ("hold", "failure") and -M.RAIL[1] <= left <= -M.RAIL[0] \
        and not (left <= 0 and x.status in ("tbc", "tbd", "unknown"))


class LaunchesScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "",
                 hour_format: str = "inherit", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Rocket launches"
        self.tz, self.hour_format = str(tz), hour_format

    def model(self, view: Any, t: float) -> Hashable:
        m = M.model(view, t)
        tz = self.tz or m.tz
        hf = m.hour_format if self.hour_format == "inherit" else self.hour_format
        count, rail = ("", "", ""), None
        if m.launches:
            x = m.launches[0]
            if not m.old:
                count = M.countdown(x, t)
                if in_rail(x, t):
                    rail = int(t) // 5 * 5
        return m, tz, hf, count, rail, int(t // 60), int(t // 300)

    def parts(self, model: Any) -> list:
        m, tz, hf, count, rail, minute, bucket = model
        now = minute * 60.0
        out = [("head", (0, 0, 1920, 116), (m, tz, hf, minute), lambda c: self._head(c, m, tz, hf, now)),
               ("foot", (0, 1048, 1920, 32), (), lambda c: P.footer(
                   c, "NET = no earlier than; launch times slip often  ·  the countdown runs on this server's clock"))]
        if not m.launches:
            out.append(("empty", (32, 124, 1856, 916), m.reason, lambda c: self._empty(c, m)))
            return out
        x = m.launches[0]
        level = "unknown" if m.old else M.STATUS[x.status][0]

        def hero(c: wx.C) -> None:
            P.card(c, *HERO, level=level)

        def pad(c: wx.C) -> None:
            hero(c)
            rocket(c, 206, 548, 372)

        def top(c: wx.C) -> None:
            hero(c)
            what = "last known list, no countdown" if m.old else count[2]
            c.caps(352, 166, P.fit(c, f"Next launch  ·  {M.STATUS[x.status][1]}  ·  {what}".upper(), 19, 1040, True),
                   17, wx.LABEL)

        def number(c: wx.C) -> None:
            hero(c)
            if m.old:
                c.mono(338, 338, "T−--:--:--", COUNT_SIZE, wx.DIM, bold=True)
                return
            s = count[0] + count[1]
            size = min(COUNT_SIZE, COUNT_SIZE * COUNT_ROOM / max(1.0, c.mono_width(s, COUNT_SIZE, True)))
            c.mono(338, 338, s, size, wx.TXT, bold=True)

        out += [("pad", (32, 124, 298, 476), level, pad),
                ("top", (330, 124, 1290, 62), (level, x.status, count[2], m.old), top),
                ("count", (330, 186, 1290, 160), (level, count[:2], m.old), number),
                ("name", (330, 346, 1290, 124), (level, x), lambda c: self._name(c, hero, x)),
                ("when", (1620, 124, 268, 346), (level, x, tz, hf, M.local(now, tz).date(), m.old),
                 lambda c: self._when(c, hero, m, x, tz, hf, now)),
                ("rail", (330, 470, 1558, 130), (level, x, rail, m.old), lambda c: self._rail(c, hero, x, rail)),
                ("list", LIST, (m.launches[1:], tz, hf, minute, m.old), lambda c: self._list(c, m, tz, hf, now)),
                ("sites", SITES, (tuple((v.lat, v.lon, v.site) for v in m.launches), tz, hf, bucket, m.old),
                 lambda c: self._sites(c, m, tz, hf, bucket * 300.0))]
        return out

    # ---- parts
    def _head(self, c: wx.C, m: M.Model, tz: str, hf: str, now: float) -> None:
        when = M.local(now, tz)
        info, strip, alarms = "", "", []
        if m.launches:
            x = m.launches[0]
            parts = ["Launch Library 2"]
            if m.fetched:
                age = max(0, int(now - m.fetched) // 60)
                parts.append("updated just now" if age < 1 else f"updated {age} min ago" if age < 120
                             else f"updated {age // 60} h ago")
            parts.append(f"times {when:%Z}" if when.tzname() else "")
            if m.filtered:
                parts.append(f"only {m.filtered}")
            info = "  ·  ".join(p for p in parts if p)
            bits = [f"NEXT {x.rocket} {x.mission}".upper()]
            left = x.net - now - 1           # the whole minutes the countdown shows during this minute
            if not m.old and x.precision == "minute" and x.status != "hold" and 0 <= left < 86400:
                bits.append(f"T−{int(left) // 3600:02d}:{int(left) // 60 % 60:02d}")
            exact = x.precision in ("minute", "hour")
            if exact and M.local(x.net, tz).date() == when.date():
                bits.append(f"NET {M.clock(x.net, tz, hf)}")
            else:
                bits.append(("NET " if exact else "") + M.when_text(x, tz, hf).upper())
            bits.append(SHORT[x.status].upper())
            if exact and x.window_end is not None and x.window_end - x.net >= 60:
                bits.append(f"WINDOW {M.clock(x.net, tz, hf)}-{M.clock(x.window_end, tz, hf)}")
            later = m.launches[1:]
            if later:
                days = max(1, round((later[-1].net - now) / 86400))
                bits.append(f"THEN {len(later)} IN {days} DAY{'' if days == 1 else 'S'}")
            strip = "    ".join(bits)
            if not m.old:
                if x.status == "hold":
                    alarms = [("warn", "Launch on hold")]
                elif x.status in ("failure", "partial"):
                    alarms = [(M.STATUS[x.status][0], M.STATUS[x.status][1])]
                elif x.precision == "minute" and x.status not in M.FINAL and 0 < left <= M.SOON:
                    alarms = [("info", f"Launch in {max(1, int(left) // 60)} min")]
        bad = bool(m.old or (m.reason and not m.filtered))
        word = "Live" if not bad else "Stale" if m.old else "No data"
        if bad:
            alarms = [("unknown", m.old or m.reason)]
        P.header(c, self.title, P.clock_label(when, hf), f"{when:%A}", f"{when.day} {when:%B} {when.year}",
                 live=not bad, live_word=word, info=info, strip=strip, alarms=alarms, quiet="")

    def _empty(self, c: wx.C, m: M.Model) -> None:
        calm = bool(m.filtered) and not m.old
        P.card(c, 32, 124, 1856, 916, "Next launch", level="ok" if calm else "unknown")
        P.sev_glyph(c, 960, 500, 60, "info" if calm else "unknown")
        c.text(960, 600, P.fit(c, (m.reason or "waiting for data").capitalize(), 40, 1600, True), 40, wx.TXT,
               anchor="ms", bold=True)
        if calm:
            c.text(960, 652, P.fit(c, f"filter: {m.filtered}", 24, 1600), 24, wx.SOFT, anchor="ms")

    def _name(self, c: wx.C, hero: Any, x: M.Launch) -> None:
        hero(c)
        size = 56.0
        whole = c.tw(x.rocket, size, True) + (26 + c.tw(x.mission, size) if x.mission else 0)
        size = max(44.0, min(size, size * 1250 / max(1.0, whole)))
        rocket_name = P.fit(c, x.rocket, size, 700, True)
        w = c.text(352, 412, rocket_name, size, wx.TXT, bold=True)
        if x.mission:
            c.text(352 + w + 26, 412, P.fit(c, x.mission, size, 1250 - w - 26), size, wx.SOFT)
        what = x.kind + (f" to {x.orbit}" if x.orbit else "") if x.kind else x.orbit
        line = "   ·   ".join(v for v in (what, ", ".join(v for v in (x.pad, x.site) if v)) if v)
        c.text(352, 456, P.fit(c, line, 25, 1260), 25, wx.LABEL)

    def _when(self, c: wx.C, hero: Any, m: M.Model, x: M.Launch, tz: str, hf: str, now: float) -> None:
        hero(c)
        level = "unknown" if m.old else M.STATUS[x.status][0]
        if not m.old:
            P.badge(c, 1856, 178, level, SHORT[x.status], 30, anchor="r")
        exact = x.precision in ("minute", "hour")
        c.caps(1856, 262, "no earlier than" if exact else "planned", 15, wx.LABEL, anchor="r")
        day = M.launch_day(x, tz)
        if exact:
            big = ("~" if x.precision == "hour" else "") + M.clock(x.net, tz, hf)
        else:
            big = M.period_text(x) if x.undated else f"{day.day} {day:%b}"
        c.text(1856, 322, big, c.fit(big, 60, 224, True), wx.SOFT if m.old else wx.TXT, anchor="rs", bold=True)
        lines: list[tuple[str, bool]] = []
        if exact and day.date() != M.local(now, tz).date():
            lines.append((M.day_text(x.net, tz), False))
        if x.precision == "day":
            lines.append(("time open", False))
        if x.was is not None:
            old = M.clock(x.was, tz, hf)
            if x.undated or M.local(x.was, tz).date() != day.date():
                old = f"{M.day_text(x.was, tz)} {old}"
            lines.append((old, True))
        if exact and x.window_end is not None and x.window_end - x.net >= 60:
            lines.append((f"window to {M.clock(x.window_end, tz, hf)}", False))
        if x.probability is not None:
            lines.append((f"weather {x.probability} % go", False))
        for i, (text, was) in enumerate(lines[:4]):
            y = 362 + i * 33
            if was:
                size = c.fit(text, 22, 176)             # the word "was" has to fit in front
                w = c.tw(text, size)
                c.text(1856, y, text, size, wx.DIM, anchor="rs")
                P.strike(c, 1856 - w, y, w, size, wx.SOFT)
                c.text(1856 - w - 14, y, "was", 18, wx.DIM, anchor="rs")
            else:
                size = c.fit(text, 24, 226)             # smaller before it is cut
                c.text(1856, y, P.fit(c, text, size, 228), size, wx.SOFT, anchor="rs")

    def _rail(self, c: wx.C, hero: Any, x: M.Launch, rail: int | None) -> None:
        hero(c)
        if rail is None:
            # far from liftoff: what the mission is, in the source's words
            words, lines, cur = x.about.split(), [], ""
            for word in words:
                t = f"{cur} {word}".strip()
                if cur and c.tw(t, 22) > 1480:
                    lines.append(cur)
                    cur = word
                else:
                    cur = t
            lines = [*lines, cur] if cur else lines
            if len(lines) > 2:
                lines = [lines[0], P.fit(c, " ".join(lines[1:]), 22, 1480)]
            for i, line in enumerate(lines):
                c.text(352, 516 + i * 34, line, 22, wx.SOFT)
            return
        x0, x1 = RAIL_X
        ry = RAIL_Y
        lo, hi = M.RAIL

        def at(t: float) -> float:
            return x0 + (x1 - x0) * (min(hi, max(lo, t)) - lo) / (hi - lo)

        now = rail - x.net              # seconds from liftoff
        c.rect(x0, ry - 4, x1 - x0, 8, wx.TRACK, r=4)
        c.rect(x0, ry - 4, at(now) - x0, 8, wx.mix(ACCENT, wx.CARD, 0.4), r=4)
        for t, word, big in rail_points(x, at):
            done = t < now
            col = wx.mix(ACCENT, wx.CARD, 0.2) if done else (wx.TXT if big else wx.SOFT)
            c.circle(at(t), ry, 13 if big else 8, fill=col if (done or big) else wx.CARD, outline=col, width=3)
            size = 22 if big else 19
            half = c.tw(word, size, big) / 2
            cx = min(max(at(t), x0 + half), x1 - half)
            c.text(cx, ry + 40, word, size, wx.TXT if big else (wx.LABEL if done else wx.SOFT), anchor="ms", bold=big)
            c.mono(at(t), ry - 20, tag(t), 15, wx.SOFT if big else wx.LABEL, anchor="ms")
        px = at(now)
        c.rect(px - 2, ry - 26, 4, 52, wx.TXT, r=2)
        c.rect(px - 32, ry - 55, 64, 22, wx.TXT, r=11)
        c.text(px, ry - 44, "NOW", 14, P.INK, anchor="mm", bold=True)

    def _list(self, c: wx.C, m: M.Model, tz: str, hf: str, now: float) -> None:
        rows = m.launches[1:6]
        x, y, w, h = LIST
        more = len(m.launches) - 1 - len(rows)
        P.card(c, x, y, w, h, "Then", f"next {len(rows)}" + (f", {more} more" if more > 0 else "") if rows else None,
               level="unknown" if m.old else "ok")
        if not rows:
            c.text(x + 24, y + 100, "No further launch in the list", 22, wx.DIM)
            return
        twelve = hf == "12h"
        rocket_x = 470 if twelve else 440
        for cx, word, anchor in ((112, "when", "l"), (420 if twelve else 400, "in", "r"), (rocket_x, "rocket", "l"),
                                 (660, "mission", "l"), (1050, "status", "r")):
            c.caps(cx, 676, word, 13, wx.DIM, anchor=anchor)
        top = 692
        for i, v in enumerate(rows):
            if i % 2 == 0:
                c.rect(44, top, 1016, 66, ROW_BG, r=8)
            mid = top + 33
            c.circle(74, mid, 15, outline=wx.LABEL, width=2)
            c.text(74, mid, str(i + 2), 18, wx.SOFT, anchor="mm", bold=True)
            base = mid + (0 if v.was is not None else 10)
            d = M.launch_day(v, tz)
            if v.undated:
                c.text(112, base, M.period_text(v), 24, wx.SOFT)
            else:
                today = M.local(now, tz)
                far = (d.year, d.month) != (today.year, today.month)
                day = f"{d:%a} {d.day} {d:%b}" if far else f"{d:%a} {d.day}"
                if v.precision == "day":
                    used = c.text(112, base, day, 24, wx.SOFT)
                    c.text(112 + used + 14, base, "time open", 18, wx.DIM)
                else:
                    clock = ("~" if v.precision == "hour" else "") + M.clock(v.net, tz, hf)
                    size = 22 if far or twelve else 26
                    used = c.text(112, base, day, size, wx.SOFT)
                    c.text(112 + max(used, 86) + 12, base, clock, size + 2, wx.TXT, bold=True)
            if v.was is not None:
                old = M.clock(v.was, tz, hf)
                if v.undated or M.local(v.was, tz).date() != d.date():
                    old = f"{M.day_text(v.was, tz)} {old}"
                c.text(112, mid + 23, "was", 16, wx.DIM)
                ow = c.text(150, mid + 23, old, 16, wx.DIM)
                P.strike(c, 150, mid + 23, ow, 16, wx.SOFT)
            if not m.old:
                c.text(420 if twelve else 400, mid + 10, M.until_text(v, now), 24, wx.LABEL, anchor="rs")
            size = max(18, c.fit(v.rocket, 28, 640 - rocket_x, True))        # "Long March 12B" stays whole
            c.text(rocket_x, mid + 10, P.fit(c, v.rocket, size, 646 - rocket_x, True), size, wx.TXT, bold=True)
            level = "unknown" if m.old else M.STATUS[v.status][0]
            used = P.badge(c, 1050, mid, level, SHORT[v.status], 15, anchor="r", solid=False,
                           bg=ROW_BG if i % 2 == 0 else wx.CARD)
            room = 1050 - used - 14 - 660
            mission = v.mission or "mission not named"
            size = max(18, c.fit(mission, 23, room - 6))
            c.text(660, mid - 2, P.fit(c, mission, size, room), size, wx.TXT)
            c.text(660, mid + 25, P.fit(c, "  ·  ".join(s for s in (v.kind.lower(), v.site) if s), 16, room + 8), 16, wx.LABEL)
            top += 66

    def _sites(self, c: wx.C, m: M.Model, tz: str, hf: str, when: float) -> None:
        x, y, w, h = SITES
        P.card(c, x, y, w, h, "Launch sites", f"day and night at {M.clock(when, tz, hf)}",
               level="unknown" if m.old else "ok")
        mp = WorldMap(c, 1104, 664, 768, 330, lon0=-20)
        mp.base(when)
        marks: list[tuple[float, float, list[int]]] = []
        for n, v in enumerate(m.launches[:6], start=1):
            if v.lat is None or v.lon is None or not mp.inside(v.lat, v.lon):
                continue
            px, py = mp.xy(v.lat, v.lon)
            for mx, my, nums in marks:
                if abs(mx - px) < 30 and abs(my - py) < 30:
                    nums.append(n)
                    break
            else:
                marks.append((px, py, [n]))
        for px, py, nums in reversed(marks):            # the next launch's mark on top
            first = nums[0] == 1
            if first:
                c.circle(px, py, 26, outline=ACCENT, width=2.5)
            c.circle(px, py, 15, fill=wx.TXT if first else wx.CARD_EDGE, outline=ACCENT if first else wx.SOFT, width=2)
            c.text(px, py, str(nums[0]), 18, P.INK if first else wx.TXT, anchor="mm", bold=True)
            if len(nums) > 1:
                more = "+ " + " ".join(str(k) for k in nums[1:])
                right = px + 32 + c.tw(more, 16) < 1866
                c.text(px + (32 if right else -32), py, more, 16, wx.SOFT, anchor="lm" if right else "rm")
        site = m.launches[0].site or "site not named"
        c.circle(1116, 1016, 9, fill=wx.TXT, outline=ACCENT, width=2)
        c.text(1134, 1022, P.fit(c, f"1  next launch: {site}", 17, 520), 17, wx.SOFT)
        c.text(1872, 1022, "numbers as in the list", 15, wx.DIM, anchor="rs")
