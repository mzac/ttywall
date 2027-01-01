"""The Icinga page (#832): ``graphics: {scene: icinga}`` (``IcingaScene``) and the picture of an ``icinga.status``
pixel box (``box_picture``). What needs attention and in how many causes, the causes, the newest one, what is handled,
Icinga's own health and the open problems of the last hours. All values come from ``render/monitormodel.py``. Pillow
only, no I/O."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Hashable

from PIL import Image

from ttywall.render import monitormodel as MM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import zone

STEPS = (2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000)
RANK_LEVEL = {1: "unknown", 2: "warn", 3: "crit"}
TICK_HOURS = {6: 2, 12: 3, 24: 6}


def _fill(col: tuple[int, int, int]) -> tuple[int, int, int]:
    return wx.mix(col, wx.CARD, 0.62)


def _handled_line() -> tuple[int, int, int]:
    return wx.mix(wx.UNKNOWN, wx.TXT, 0.45)


def _chip(c: wx.C, x: float, y: float, text: str, size: float = 15) -> float:
    w = c.tw(text, size, True) + size * 1.3
    c.rect(x, y - size * 0.85, w, size * 1.7, wx.TRACK, r=size * 0.85)
    c.text(x + size * 0.65, y, text, size, wx.SOFT, anchor="lm", bold=True)
    return w


def _new_pill(c: wx.C, xr: float, y: float, size: float = 14) -> float:
    w = c.tw("NEW", size, True) + size * 1.4
    c.rect(xr - w, y - size * 0.9, w, size * 1.8, wx.TXT, r=size * 0.9)
    c.text(xr - w / 2, y, "NEW", size, P.INK, anchor="mm", bold=True)
    return w


def _word_colour(level: str) -> tuple[int, int, int]:
    return wx.SOFT if level == "unknown" else P.level_colour(level)


def _rule(c: wx.C, x: float, y: float, w: float) -> None:
    c.line([(x, y), (x + w, y)], wx.GRID, width=1, round_cap=False)


def cause_row(c: wx.C, x: float, y: float, w: float, k: MM.Cause, big: bool) -> None:
    """One cause: two lines (88 units high) or one (50)."""
    chip = f"{MM.num(k.n)} problems" if k.n > 1 else ""
    if big:
        P.sev_glyph(c, x + 30, y + 40, 40, k.level)
        c.text(x + w, y + 40, k.age, 32, wx.TXT, anchor="rs", bold=True)
        xr = x + w - c.tw(k.age, 32, True) - 14
        if k.new:
            xr -= _new_pill(c, xr, y + 29) + 10
        tx = x + 66
        room = xr - tx - (c.tw(chip, 15, True) + 34 if chip else 0)
        title = P.fit(c, k.title, 32, room, True)
        c.text(tx, y + 40, title, 32, wx.TXT, bold=True)
        if chip:
            _chip(c, tx + c.tw(title, 32, True) + 14, y + 29, chip)
        ww = c.caps(tx, y + 70, k.word, 15, _word_colour(k.level))
        rest = f"{k.tag}  ·  {k.detail}" if k.tag else k.detail
        c.text(tx + ww + 14, y + 70, P.fit(c, rest, 20, x + w - tx - ww - 14), 20, wx.SOFT)
        return
    P.sev_glyph(c, x + 30, y + 24, 28, k.level)
    c.text(x + w, y + 33, k.age, 24, wx.SOFT, anchor="rs", bold=True)
    end = x + w - c.tw(k.age, 24, True) - 14
    if k.new:
        end -= _new_pill(c, end, y + 24, 13) + 10
    tx = x + 66
    chip_w = c.tw(chip, 13, True) + 29 if chip else 0
    title = P.fit(c, k.title, 25, min(max(420.0, w * 0.5), end - tx - chip_w), True)
    c.text(tx, y + 33, title, 25, wx.TXT, bold=True)
    xx = tx + c.tw(title, 25, True) + 12
    if chip:
        xx += _chip(c, xx, y + 24, chip, 13) + 10
    rest = f"{k.tag}  ·  {k.detail}" if k.tag else k.detail
    if end - xx > 120:
        c.text(xx, y + 32, P.fit(c, rest, 18, end - xx), 18, wx.LABEL)


def cause_list(c: wx.C, x: float, y: float, w: float, m: MM.Model, rows: list[bool], big_h: float, small_h: float
               ) -> None:
    yy = y
    for i, big in enumerate(rows):
        if i:
            _rule(c, x, yy - 2, w)
        cause_row(c, x, yy, w, m.causes[i], big)
        yy += big_h if big else small_h
    rest = MM.rest_line(m, len(rows))
    if rest:
        _rule(c, x, yy - 2, w)
        c.text(x + 66, yy + 28, P.fit(c, rest, 20, w - 66), 20, wx.LABEL)


def split(c: wx.C, x: float, y: float, w: float, m: MM.Model, size: float = 19, gap: float = 14) -> None:
    """Glyph, count and word of each level, in a row of at most ``w``."""
    parts = [(k, f"{MM.num(n)} {MM.LEVEL_WORD[k]}")
             for k, n in (("crit", m.crit), ("warn", m.warn), ("unknown", m.unknown)) if n]
    need = sum(size * 1.25 + c.tw(s, size, True) for _, s in parts) + gap * max(0, len(parts) - 1)
    if need > w > 0:
        size, gap = max(13.0, size * w / need), gap * w / need
    for level, s in parts:
        P.sev_glyph(c, x + size * 0.5, y - size * 0.32, size, level)
        c.text(x + size * 1.25, y, s, size, wx.TXT, bold=True)
        x += size * 1.25 + c.tw(s, size, True) + gap


def _empty(c: wx.C, x: float, y: float, w: float, h: float, text: str) -> None:
    P.sev_glyph(c, x + w / 2, y + h / 2 - 24, 36, "unknown")
    c.text(x + w / 2, y + h / 2 + 28, P.fit(c, text, 22, w - 40), 22, wx.LABEL, anchor="mm")


# ---------------------------------------------------------------- the chart
def _runs(vals: list) -> list[tuple[int, list]]:
    """``(first index, values)`` of every stretch without a gap."""
    out: list[tuple[int, list]] = []
    for i, v in enumerate(vals):
        if v is None:
            continue
        if out and out[-1][0] + len(out[-1][1]) == i:
            out[-1][1].append(v)
        else:
            out.append((i, [v]))
    return out


def timeline(c: wx.C, x: float, y: float, w: float, h: float, m: MM.Model, *, labels: bool = True,
             night: bool = False) -> None:
    """Open problems in steps: critical at the bottom, warning and unknown above, handled as a dashed outline on top;
    now at the right. A bucket that was not recorded stays empty."""
    n = max(1, len(m.history))
    top = max([b[1] + b[2] + b[3] for b in m.history if b] + [8])
    step = next((s for s in STEPS if top / s <= 4.2), STEPS[-1])
    ymax = (top // step + 1) * step
    px = lambda i: x + w * i / n  # noqa: E731
    py = lambda v: y + h - h * min(v, ymax) / ymax  # noqa: E731
    v = step
    while v <= ymax:
        c.line([(x, py(v)), (x + w, py(v))], wx.GRID, width=1, round_cap=False)
        if labels:
            c.text(x - 10, py(v), MM.num(v), 14, wx.DIM, anchor="rm")
        v += step
    for hh in range(0, m.hours + 1, TICK_HOURS.get(m.hours, 3)):
        xx = x + w - w * hh / m.hours
        c.line([(xx, y + h), (xx, y + h + 6)], wx.DIM, width=1, round_cap=False)
        if labels:
            c.text(xx, y + h + 24, "now" if hh == 0 else f"−{hh} h", 15, wx.SOFT if hh == 0 else wx.DIM,
                   anchor="rs" if hh == 0 else "ms", bold=hh == 0)

    for start, run in _runs(list(m.history)):
        def steps(vals: list) -> list:
            pts = []
            for i, val in enumerate(vals, start):
                pts += [(px(i), py(val)), (px(i + 1), py(val))]
            return pts

        crit = [b[1] for b in run]
        warn = [b[1] + b[2] for b in run]
        for hi, lo, col, extra, dashed in ((crit, [0] * len(run), wx.RED, crit, False),
                                           (warn, crit, wx.AMBER, [b[2] for b in run], night)):
            if not any(extra):
                continue
            up = steps(hi)
            c.poly(up + steps(lo)[::-1], _fill(col))
            if dashed:
                P.dashed(c, up, col, width=2, dash=5, gap=3)
            else:
                c.line(up, col, width=2, round_cap=False)
        P.dashed(c, steps([a + b[3] for a, b in zip(warn, run)]), _handled_line(), width=2, dash=7, gap=5)
    c.line([(x, y + h), (x + w, y + h)], wx.DIM, width=1, round_cap=False)
    if not labels:
        return
    for i, b in enumerate(m.history):
        if not b:
            continue
        xx = px(i + 0.5)
        level = RANK_LEVEL.get(b[4])
        if level:
            c.line([(xx, y - 6), (xx, y + h)], wx.mix(P.level_colour(level), wx.CARD, 0.55), width=1, round_cap=False)
            P.sev_glyph(c, xx, y - 16, 15, level)
        if b[5]:
            c.circle(xx + (13 if level else 0), y - 16, 5, fill=None, outline=wx.GOOD, width=2)


def legend(c: wx.C, x: float, y: float, night: bool = False, size: float = 15) -> None:
    for kind, word in (("c", "critical"), ("w", "warning and unknown"), ("h", "handled on top (acknowledged, downtime)"),
                       ("n", "a problem began"), ("r", "recovered")):
        if kind == "c":
            c.rect(x, y - 7, 18, 12, _fill(wx.RED), outline=wx.RED, width=1.5)
        elif kind == "w":
            c.rect(x, y - 7, 18, 12, _fill(wx.AMBER), outline=None if night else wx.AMBER, width=1.5)
            if night:
                P.dashed(c, [(x, y - 7), (x + 18, y - 7)], wx.AMBER, width=2, dash=5, gap=3)
        elif kind == "h":
            P.dashed(c, [(x, y - 1), (x + 18, y - 1)], _handled_line(), width=2, dash=5, gap=3)
        elif kind == "n":
            P.sev_glyph(c, x + 9, y - 1, 14, "crit")
        else:
            c.circle(x + 9, y - 1, 5, fill=None, outline=wx.GOOD, width=2)
        c.text(x + 26, y + 4, word, size, wx.LABEL)
        x += 26 + c.tw(word, size) + 26


# ---------------------------------------------------------------- the cards
def attention_card(c: wx.C, x: float, y: float, w: float, h: float, m: MM.Model) -> None:
    if m.reason:
        P.card(c, x, y, w, h, "Needs attention", level="unknown")
        _empty(c, x, y, w, h, m.reason)
        return
    if not m.total:
        P.card(c, x, y, w, h, "Monitored")
        counts = (MM.num(m.hosts_up), MM.num(m.services[0]))
        size = min(76.0, *(76 * room / max(1.0, c.tw(val, 76, True)) for val, room in zip(counts, (180, 250))))
        for i, (val, lab) in enumerate(zip(counts, ("hosts up", "services OK"))):
            xx = x + 28 + i * 200
            c.text(xx, y + 150, val, size, wx.TXT, bold=True)
            c.text(xx, y + 186, lab, 22, wx.LABEL)
        _rule(c, x + 24, y + 226, w - 48)
        hc, hw, hu = m.handled_levels
        words = " and ".join(f"{n} {k}" for n, k in ((hc, "critical"), (hw, "warning"), (hu, "unknown")) if n)
        line = f"{m.hosts_down} down  ·  " + (f"{words}, all handled" if words else "nothing handled")
        c.text(x + 28, y + 262, P.fit(c, line, 18, w - 56), 18, wx.LABEL)
        c.text(x + 28, y + 292, f"{MM.num(m.soft)} soft (retrying)  ·  {m.long_open} open over a week", 18, wx.LABEL)
        return
    P.card(c, x, y, w, h, "Needs attention", "unhandled problems", m.level)
    P.sev_glyph(c, x + 62, y + 118, 68, m.level)
    s = MM.num(m.total)
    size = min(140.0, 140 * (w - 136) / max(1.0, c.tw(s, 140, True)))
    c.text(x + 112, y + 168, s, size, P.level_colour(m.level), bold=True)
    word = "problem" if m.total == 1 else "problems"
    ww = c.text(x + 28, y + 216, word, 28, wx.TXT)
    c.text(x + 28 + ww + c.tw(" ", 28), y + 216, f"in {MM.plural(m.n_causes, 'cause')}", 28, wx.SOFT)
    split(c, x + 28, y + 258, w - 52, m)
    _rule(c, x + 24, y + 280, w - 48)
    line = f"{m.n_handled} handled  ·  {m.long_open} open over a week  ·  {MM.num(m.soft)} soft (retrying)"
    c.text(x + 28, y + 310, P.fit(c, line, 17, w - 48), 17, wx.LABEL)


def _wrap(s: str, chars: int, lines: int) -> list[str]:
    """``s`` in at most ``lines`` lines of ``chars`` characters, broken at spaces where there are some."""
    out: list[str] = []
    while s and len(out) < lines:
        if len(s) <= chars:
            out.append(s)
            return out
        cut = s.rfind(" ", 0, chars + 1)
        cut = cut if cut > chars // 2 else chars
        out.append(s[:cut].rstrip())
        s = s[cut:].lstrip()
    if s and out:
        out[-1] = out[-1][:chars - 1].rstrip() + "…"
    return out


def newest_card(c: wx.C, x: float, y: float, w: float, h: float, m: MM.Model) -> None:
    k = m.newest
    if m.reason or k is None:
        if m.reason:
            P.card(c, x, y, w, h, "Newest", level="unknown")
            _empty(c, x, y, w, h, "–")
            return
        P.card(c, x, y, w, h, "Last problem", "recovered" if m.last_recovered else None)
        if not m.last_recovered:
            c.text(x + 28, y + 106, "none recorded yet", 26, wx.LABEL)
            return
        title, word, ago, lasted = m.last_recovered
        c.circle(x + 40, y + 96, 12, fill=None, outline=wx.GOOD, width=3)
        c.text(x + 66, y + 106, f"recovered {ago} ago", 28, wx.TXT, bold=True)
        c.text(x + 28, y + 160, P.fit(c, title, 26, w - 56, True), 26, wx.SOFT, bold=True)
        c.text(x + 28, y + 200, f"was {word} for {lasted}", 21, wx.LABEL)
        return
    P.card(c, x, y, w, h, "Biggest cause" if m.biggest else "Newest", level=k.level)
    ago = f"{k.age} ago"
    c.text(x + w - 24, y + 40, ago, 26, wx.TXT, anchor="rs", bold=True)
    if k.new and not m.biggest:
        _new_pill(c, x + w - 36 - c.tw(ago, 26, True), y + 31)
    P.sev_glyph(c, x + 50, y + 104, 46, k.level)
    size = next((z for z in (44, 38, 32, 28) if c.tw(k.title, z, True) <= w - 110), 28)   # step down, then cut
    c.text(x + 86, y + 104 + size * 0.32, P.fit(c, k.title, size, w - 110, True), size, wx.TXT, bold=True)
    c.caps(x + 28, y + 160, k.word, 17, _word_colour(k.level))
    behind = k.tag.removeprefix("host down · ")
    yy = y + 196
    if behind:
        c.text(x + 28, yy, P.fit(c, behind, 21, w - 56), 21, wx.SOFT)
        yy += 30
    chars = max(8, int((w - 56) / max(1.0, c.mono_width("x", 17))))
    for i, line in enumerate(_wrap(k.detail, chars, 1 if behind else 2)):
        c.mono(x + 28, yy + 2 + i * 26, line, 17, wx.LABEL)


def causes_card(c: wx.C, x: float, y: float, w: float, h: float, m: MM.Model) -> None:
    P.card(c, x, y, w, h, "Causes", "most severe first, then newest  ·  age at the right" if m.total else None)
    if m.reason:
        _empty(c, x, y, w, h, m.reason)
        return
    if not m.total:
        P.sev_glyph(c, x + w / 2, y + 200, 150, "ok")
        c.text(x + w / 2, y + 350, "All clear", 104, wx.TXT, anchor="mm", bold=True)
        c.text(x + w / 2, y + 440, "nothing needs attention", 34, wx.SOFT, anchor="mm")
        c.text(x + w / 2, y + h - 44, "a new problem appears here, grouped by its cause", 19, wx.DIM, anchor="mm")
        return
    rows = MM.row_plan(m.causes, h - 56, hidden=m.more[0])
    cause_list(c, x + 22, y + 52, w - 46, m, rows, 92, 52)


def handled_card(c: wx.C, x: float, y: float, w: float, h: float, m: MM.Model) -> None:
    P.card(c, x, y, w, h, "Handled", None if m.reason else f"{MM.plural(m.n_handled, 'problem')}  ·  not alarming")
    if m.reason:
        _empty(c, x, y, w, h, "–")
        return
    if not m.handled:
        c.text(x + 24, y + 90, "nothing is acknowledged or in a downtime", 18, wx.LABEL)
    shown = m.handled if len(m.handled) <= 6 else m.handled[:5]
    for i, r in enumerate(shown):
        yy = y + 66 + i * 74
        if i:
            _rule(c, x + 24, yy - 6, w - 48)
        P.handled_glyph(c, x + 40, yy + 22, 26, r.level)
        c.text(x + 68, yy + 28, P.fit(c, r.title, 22, w - 92, True), 22, wx.SOFT, bold=True)
        ww = c.caps(x + 68, yy + 52, r.how, 13, wx.LABEL)
        c.text(x + 78 + ww, yy + 55, P.fit(c, r.note, 17, w - 102 - ww), 17, wx.LABEL)
    left = m.n_handled - sum(r.n for r in shown)
    if left > 0:
        yy = y + 66 + len(shown) * 74
        _rule(c, x + 24, yy - 6, w - 48)
        c.text(x + 68, yy + 28, f"+ {MM.num(left)} more", 20, wx.LABEL)
    _rule(c, x + 24, y + h - 68, w - 48)
    c.text(x + 24, y + h - 38, "outlined shape = someone has it, in Icinga", 16, wx.DIM)


def health_card(c: wx.C, x: float, y: float, w: float, h: float, m: MM.Model) -> None:
    bad = any(r.level == "warn" for r in m.health)
    P.card(c, x, y, w, h, "Icinga itself", None if m.reason else "check Icinga" if bad else "healthy",
           "unknown" if m.reason else "warn" if bad else "ok")
    if m.reason:
        _empty(c, x, y, w, h, "–")
        return
    for i, r in enumerate(m.health[:6]):
        xx, yy = x + 26, y + 84 + i * 37
        if r.level == "ok":
            c.circle(xx + 8, yy - 6, 5, fill=wx.mix(wx.GOOD, wx.CARD, 0.35))
        else:
            P.sev_glyph(c, xx + 8, yy - 6, 18, r.level)
        c.text(xx + 28, yy, r.label, 19, wx.LABEL)
        c.text(xx + 190, yy, r.value, 22, wx.AMBER if r.level == "warn" else wx.TXT, bold=True)
        if r.note:
            vw = c.tw(r.value, 22, True)
            c.text(xx + 202 + vw, yy, P.fit(c, r.note, 16, w - 250 - vw), 16, wx.DIM)


def timeline_card(c: wx.C, x: float, y: float, w: float, h: float, m: MM.Model, night: bool = False) -> None:
    P.card(c, x, y, w, h, f"Last {m.hours} hours",
           None if m.reason else "open problems  ·  5 min steps  ·  now at the right")
    if m.reason:
        _empty(c, x, y, w, h, m.reason)
        return
    rw = 270
    timeline(c, x + 70, y + 92, w - 70 - rw - 40, h - 92 - 76, m, night=night)
    legend(c, x + 70, y + h - 22, night)
    rx = x + w - rw
    c.line([(rx - 16, y + 60), (rx - 16, y + h - 50)], wx.GRID, width=1, round_cap=False)
    for i, (val, lab) in enumerate(((m.new_hour, "new in the last hour"), (m.rec_hour, "recovered in the last hour"))):
        yy = y + 112 + i * 78
        c.text(rx + 6, yy, MM.num(val), 46, wx.TXT, bold=True)
        c.text(rx + 6, yy + 26, lab, 17, wx.LABEL)


# ---------------------------------------------------------------- the page
def _strip(m: MM.Model) -> str:
    if m.reason:
        return m.reason.upper()
    ok, warn, crit, unk = (MM.num(n) for n in m.services)
    s = (f"HOSTS {MM.num(m.hosts_up)} up {MM.num(m.hosts_down)} down   "
         f"SERVICES {ok} ok {warn} warning {crit} critical {unk} unknown   UNHANDLED {MM.num(m.total)}"
         + (f" in {MM.plural(m.n_causes, 'cause')}" if m.total else "") + f"   HANDLED {MM.num(m.n_handled)}")
    return s + (f"   SOFT {MM.num(m.soft)}" if m.soft else "")


def _alarms(m: MM.Model) -> list[tuple[str, str]]:
    if m.reason:
        return [("unknown", m.reason)]
    out = []
    if m.outage:        # only the outage and the critical count, so that the strip stays readable
        out.append(("crit", f"outage · {MM.plural(m.hosts_down, 'host')} down" if m.hosts_down else "outage"))
    if m.crit:
        out.append(("crit", f"{MM.num(m.crit)} critical"))
    if m.outage:
        return out
    if m.warn:
        out.append(("warn", f"{MM.num(m.warn)} warning"))
    if m.unknown:
        out.append(("unknown", f"{MM.num(m.unknown)} unknown"))
    return out


def footer_text(m: MM.Model) -> str:
    s = "read-only: ttywall never acknowledges or reschedules in Icinga  ·  timeline kept by ttywall"
    if m.since:
        s += " (nothing recorded yet)" if m.since == "none yet" else f" (since {m.since})"
    return s + "  ·  ages count from the last state change"


class IcingaScene(P.PartsScene):
    """``graphics: {scene: icinga, source, title, ...}`` (``core/icingaopts.py``)."""

    def __init__(self, w: int, h: int, *, title: str = "", tz: str = "UTC", hour_format: str = "24h",
                 hours: int = 12, group_checks: int = 3, outage_hosts: int = 10, outage_problems: int = 50,
                 comments: bool = True, agent_checks: int = 3, **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.tz, self.hour_format = title, tz, hour_format
        self.options = {"tz": tz, "hour_format": hour_format, "hours": hours, "group_checks": group_checks,
                        "outage_hosts": outage_hosts, "outage_problems": outage_problems, "comments": comments,
                        "agent_checks": agent_checks}
        self._cache: tuple[Any, int, MM.Model] | None = None

    def model(self, view: Any, t: float) -> tuple[MM.Model, str, str, str, bool]:
        now = datetime.fromtimestamp(t, zone(self.tz))
        minute = int(t // 60)
        if self._cache is None or self._cache[0] is not view or self._cache[1] != minute:
            self._cache = view, minute, MM.model(view, t, **self.options)    # an outage is thousands of items
        return (self._cache[2], P.clock_label(now, self.hour_format), now.strftime("%A"),
                f"{now.day} {now.strftime('%B %Y')}", self.night)

    def parts(self, model: tuple[MM.Model, str, str, str, bool]
              ) -> list[tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]]:
        m, clock, weekday, date, night = model
        word = "" if not m.reason else "Stale" if m.reason == "data is stale" else m.reason
        head = (self.title or "Icinga", clock, weekday, date, word, m.info, _strip(m), tuple(_alarms(m)))

        def draw_head(c: wx.C) -> None:
            P.header(c, head[0], clock, weekday, date, live=not word, live_word=word, info=m.info, strip=head[6],
                     alarms=head[7])

        def part(name: str, rect: tuple[int, int, int, int], key: Hashable, draw: Callable):
            return name, rect, key, lambda c: draw(c, *rect, m)

        return [
            ("head", (0, 0, 1920, 112), head, draw_head),
            part("attention", (32, 124, 500, 330),
                 (m.reason, m.total, m.n_causes, m.crit, m.warn, m.unknown, m.n_handled, m.handled_levels,
                  m.long_open, m.soft, m.hosts_up, m.hosts_down, m.services[0]), attention_card),
            part("newest", (32, 470, 500, 256), (m.reason, m.newest, m.biggest, m.last_recovered), newest_card),
            part("health", (32, 742, 500, 298), (m.reason, m.health), health_card),
            part("causes", (548, 124, 880, 602), (m.reason, m.causes, m.more), causes_card),
            part("handled", (1444, 124, 444, 602), (m.reason, m.handled, m.n_handled), handled_card),
            ("timeline", (548, 742, 1340, 298), (m.reason, m.history, m.hours, m.new_hour, m.rec_hour, night),
             lambda c: timeline_card(c, 548, 742, 1340, 298, m, night)),
            ("foot", (0, 1046, 1920, 34), footer_text(m), lambda c: P.footer(c, footer_text(m))),
        ]


# ---------------------------------------------------------------- the box
def box_picture(m: MM.Model, w: int, h: int) -> Image.Image:
    """The picture of an ``icinga.status`` box of ``w`` x ``h`` pixels. The design is 960 x 540: the count, the first
    causes, the chart. A small box drops the chart, then rows."""
    w, h = max(1, w), max(1, h)
    scale = max(min(w / 960, h / 540), min(0.55, w / 560, h / 270))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    P.card(c, 4, 4, rw - 8, rh - 8, level=m.level)
    c.caps(24, 38, "Icinga", 17, wx.SOFT)
    if not m.reason and rw >= 620:
        c.caps(rw - 24, 38, f"{MM.num(m.hosts_up)} up  {MM.num(m.hosts_down)} down  ·  {MM.num(m.n_handled)} handled",
               13, wx.DIM, anchor="r", bold=False)
    if m.reason:
        _empty(c, 0, 0, rw, rh, m.reason)
        return c.done(w, h)
    if not m.total:
        P.sev_glyph(c, rw / 2, rh * 0.34, min(120.0, rh * 0.25), "ok")
        c.text(rw / 2, rh * 0.62, "All clear", min(72.0, rh * 0.16), wx.TXT, anchor="mm", bold=True)
        c.text(rw / 2, rh * 0.8, P.fit(c, f"{MM.num(m.hosts_up)} hosts up · {MM.num(m.services[0])} services OK", 22,
                                       rw - 40), 22, wx.LABEL, anchor="mm")
        return c.done(w, h)
    P.sev_glyph(c, 58, 112, 52, m.level)
    s = MM.num(m.total)
    size = min(104.0, 104 * 260 / max(1.0, c.tw(s, 104, True)))
    nw = c.text(98, 146, s, size, P.level_colour(m.level), bold=True)
    nx = 98 + nw + 16
    c.text(nx, 112, "problem" if m.total == 1 else "problems", 26, wx.TXT)
    c.text(nx, 144, f"in {MM.plural(m.n_causes, 'cause')}", 22, wx.SOFT)
    y = 172.0
    if rw >= 900:
        split(c, 520, 106, rw - 544, m, 18, 12)
        if m.newest is not None:
            what = "biggest" if m.biggest else "newest"
            c.text(520, 144, P.fit(c, f"{what}: {m.newest.title} · {m.newest.age}", 19, rw - 544), 19, wx.LABEL)
    else:
        split(c, 24, 188, rw - 48, m, 20, 14)
        y = 208.0
    _rule(c, 24, y, rw - 48)
    chart = rh >= 420
    bottom = rh - 112 if chart else rh - 12
    rows = MM.row_plan(m.causes, bottom - y - 10, 50, 50, 40, 0, m.more[0])
    cause_list(c, 24, y + 10, rw - 48, m, rows, 50, 50)
    if chart:
        _rule(c, 24, rh - 108, rw - 48)
        c.caps(24, rh - 82, f"{m.hours} h", 13, wx.DIM)
        timeline(c, 80, rh - 88, rw - 104, 62, m, labels=False)
    return c.done(w, h)
