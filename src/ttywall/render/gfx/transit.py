"""The transit departure board (#742, docs/design/new-graphics.md): the graphics page ``graphics: {scene: transit}``
(``TransitScene``) and the picture of a ``transit.board`` pixel box (``box_picture``). One card per stop, minutes to
departure as the main number, delays, cancellations and a band of service alerts. Pillow only, no I/O; all values come
from ``render/transitmodel.py``."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

from PIL import Image

from ttywall.render import transitmodel as TM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

FIRST_BAND = (23, 29, 40)          # behind the first row of a stop
ROW_LINE = (26, 32, 43)
MAX_CARDS = 6
ALERT_H = 152
UNKNOWN_DEST = "Line "             # without static names the feed gives no destination


def _cancel_colour(level: str) -> P.RGB:
    return P.level_colour("unknown" if level == "ok" else level)


def route_badge(c: wx.C, x: float, y: float, w: float, h: float, route: str, size: float, dim: bool = False) -> None:
    """Neutral route badge (the plugin does not publish route colours); ``y`` = vertical centre."""
    c.rect(x, y - h / 2, w, h, wx.mix(wx.TRACK, wx.CARD, 0.5) if dim else wx.TRACK, r=h * 0.22,
           outline=wx.mix(wx.SOFT, wx.CARD, 0.82 if dim else 0.55), width=2)
    if c.tw(route, size, True) > w - 12:
        size = max(size * 0.6, size * (w - 12) / c.tw(route, size, True))
    c.text(x + w / 2, y + size * 0.03, P.fit(c, route, size, w - 10, True), size, wx.DIM if dim else wx.TXT,
           anchor="mm", bold=True)


def _late_width(c: wx.C, text: str, size: float) -> float:
    return c.tw(text, size, True) + size * 1.1 + size * 1.45


def late_mark(c: wx.C, x: float, y: float, text: str, size: float) -> float:
    """LATE pill: a clock face (shape), amber and the word; ``y`` = vertical centre. Returns its width."""
    h = size * 1.7
    g = size * 1.1
    w = _late_width(c, text, size)
    c.rect(x, y - h / 2, w, h, wx.AMBER, r=h / 2)
    gx = x + size * 0.5 + g / 2
    c.circle(gx, y, g / 2, outline=P.INK, width=max(1.5, size * 0.13))
    c.line([(gx, y - g * 0.26), (gx, y), (gx + g * 0.2, y + g * 0.1)], P.INK, width=max(1.5, size * 0.13))
    c.text(x + size * 0.8 + g, y, text, size, P.INK, anchor="lm", bold=True)
    return w


def cancelled_tag(c: wx.C, xr: float, y: float, size: float, level: str) -> float:
    """CANCELLED tag right-aligned at ``xr``, in the colour and shape of the item's severity. Returns its width."""
    txt = "CANCELLED"
    col = _cancel_colour(level)
    h = size * 1.9
    g = size * 1.25
    w = c.tw(txt, size, True) + g + size * 1.7
    x = xr - w
    c.rect(x, y - h / 2, w, h, wx.mix(col, wx.CARD, 0.8), r=h * 0.22, outline=col, width=max(2, size * 0.09))
    # a cancelled departure whose severity is mapped to ok keeps the cross: a tick would say the opposite
    P.sev_glyph(c, x + size * 0.6 + g / 2, y, g, "crit" if level == "ok" else level, col=col)
    c.text(x + size * 0.95 + g, y + size * 0.03, txt, size, col, anchor="lm", bold=True)
    return w


def _on_time(c: wx.C, x: float, y: float, ts: float) -> None:
    c.line([(x - ts * 0.3, y - ts * 0.32), (x - ts * 0.08, y - ts * 0.1), (x + ts * 0.34, y - ts * 0.6)], wx.GOOD,
           width=max(2, ts * 0.11))
    c.text(x + ts * 0.72, y, "on time", ts * 0.86, wx.LABEL)


def _time_line(c: wx.C, x: float, y: float, room: float, d: TM.Dep, ts: float, stop: str) -> None:
    """The predicted time, the scheduled one struck through when they differ, and the delay in words."""
    xx = x
    end = x + room
    if stop:
        s = P.fit(c, stop, ts * 0.86, room * 0.4)
        xx += c.text(xx, y, s, ts * 0.86, wx.LABEL) + ts * 0.6
    if d.cancelled:
        if d.time:
            w = c.text(xx, y, d.time, ts, wx.DIM)
            P.strike(c, xx, y, w, ts, wx.DIM)
            xx += w + ts * 0.64
        c.text(xx, y, P.fit(c, "does not run", ts * 0.86, end - xx), ts * 0.86, wx.LABEL)
        return
    if not d.time:
        c.text(xx, y, P.fit(c, "no time in the feed", ts * 0.86, end - xx), ts * 0.86, wx.DIM)
        return
    if d.delay is None:
        w = c.text(xx, y, d.time, ts, wx.SOFT)
        if d.late:
            return
        xx += w + ts * 0.64
        if c.tw("no delay information", ts * 0.8) <= end - xx:
            c.text(xx, y, "no delay information", ts * 0.8, wx.DIM)
        return
    if d.delay == 0:
        w = c.text(xx, y, d.time, ts, wx.SOFT)
        if xx + w + ts * 1.1 + ts * 0.72 + c.tw("on time", ts * 0.86) <= end:
            _on_time(c, xx + w + ts * 1.1, y, ts)
        return
    mark = f"LATE +{d.delay} MIN"
    note = f"{d.delay:+d} min" if d.delay > 0 else f"{-d.delay} min early"
    msize = ts * 0.62
    tail = _late_width(c, mark, msize) if d.late else c.tw(note, ts * 0.86)
    gap = ts * 0.56
    sched_w = c.tw(d.scheduled, ts) + gap if d.scheduled and d.scheduled != d.time else 0.0
    now_w = c.tw(d.time, ts, d.late)
    if sched_w and sched_w + now_w + ts * 0.72 + tail > end - xx:
        sched_w = 0.0                                   # narrow: the old time goes first
    if sched_w:
        w = c.text(xx, y, d.scheduled, ts, wx.LABEL)
        P.strike(c, xx, y, w, ts, wx.LABEL)
        xx += sched_w
    w = c.text(xx, y, d.time, ts, wx.AMBER if d.late else wx.TXT, bold=d.late)
    xx += w + ts * 0.72
    if d.late:
        if tail > end - xx:
            mark = f"+{d.delay}"
        if _late_width(c, mark, msize) <= end - xx:
            late_mark(c, xx, y - ts * 0.36, mark, msize)
    elif tail <= end - xx:
        c.text(xx, y, note, ts * 0.86, wx.SOFT)


def dep_row(c: wx.C, x: float, y: float, w: float, h: float, d: TM.Dep, hero: bool, badge_w: float, k: float = 1.0,
            show_stop: bool = False) -> None:
    """One departure in the row (x, y, w, h); ``hero`` = the stop's first row; ``k`` scales the type."""
    cy = y + h / 2
    ds = (56 if hero else 42) * k          # destination
    ts = (30 if hero else 25) * k          # time line
    ms = (132 if hero else 80) * k         # minutes
    bh = (92 if hero else 66) * k
    bs = (50 if hero else 36) * k
    route_badge(c, x, cy, badge_w, bh, d.route, bs, dim=d.cancelled)
    tx = x + badge_w + 26 * k
    xr = x + w
    if d.cancelled:
        size = (34 if hero else 24) * k
        rw = cancelled_tag(c, xr, cy, size, d.level)
    elif d.mins is None:
        rw = c.text(xr, cy + ms * 0.3, "-", ms * 0.72, wx.DIM, anchor="rs")
    else:
        col = wx.AMBER if d.late else wx.TXT
        if d.mins <= 0:
            rw = c.text(xr, cy + ms * 0.3, "now", ms * 0.72, col, anchor="rs")
        else:
            us = max(20 * min(1.0, k * 1.2), ms * 0.26)
            uw = c.tw("min", us)
            c.text(xr, cy + ms * 0.36, "min", us, wx.LABEL, anchor="rs")
            rw = uw + ms * 0.1 + c.tw(str(d.mins), ms)
            c.text(xr - uw - ms * 0.1, cy + ms * 0.36, str(d.mins), ms, col, anchor="rs")
    room = max(0.0, xr - rw - 30 * k - tx)
    dest = d.dest or (UNKNOWN_DEST + d.route)
    full = c.tw(dest, ds)
    if full > room:          # a long destination: first a smaller size, then an ellipsis
        ds = max(ds * 0.82, ds * room / full)
    dy = cy - (2 if hero else 1) * k
    dw = c.text(tx, dy, P.fit(c, dest, ds, room), ds, wx.LABEL if d.cancelled else wx.TXT)
    if d.cancelled:
        P.strike(c, tx, dy, dw, ds, wx.LABEL)
    _time_line(c, tx, cy + ts * 1.42, room, d, ts, d.stop_name if show_stop else "")


def _accent(d: TM.Dep) -> P.RGB:
    if d.cancelled:
        return _cancel_colour(d.level)
    return wx.AMBER if d.late else wx.GOOD


def _message(c: wx.C, cx: float, cy: float, level: str, text: str, size: float, room: float) -> None:
    text = P.fit(c, text, size, room - size * 2)
    w = size * 2 + c.tw(text, size)
    P.sev_glyph(c, cx - w / 2 + size * 0.7, cy, size * 1.4, level)
    c.text(cx - w / 2 + size * 2, cy + size * 0.36, text, size, wx.SOFT)


def stop_card(c: wx.C, x: float, y: float, w: float, h: float, stop: TM.Stop, board: TM.Board) -> None:
    k = max(0.62, min(1.0, w / 920, h / 560))
    rows = stop.rows
    first = rows[0] if rows else None
    canc = first is not None and first.cancelled
    level = "unknown" if board.state else first.level if first is not None and first.level in ("warn", "crit") else "ok"
    P.card(c, x, y, w, h, level=level)
    head_h = max(72, 98 * k)
    base = y + head_h - 22 * k
    # the badge or note at the right of the stop header
    right = x + w - 28 * k
    bsize = max(13, 15 * k)
    badge = None
    note = ""
    if board.state:
        badge = ("unknown", board.state)
    elif first is not None and canc:
        nxt = stop.next_running
        if nxt is None:
            badge = (first.level, "no running departure")
        else:
            badge = (first.level, f"next running departure in {nxt} min")
            if P.badge_width(c, badge[1], bsize) > w * 0.46:
                badge = (first.level, f"next in {nxt} min")
    elif first is not None and first.late and first.delay:
        level_ = first.level if first.level != "ok" else "info"
        badge = (level_, f"next departure {first.delay} min late")
        if P.badge_width(c, badge[1], bsize) > w * 0.46:
            badge = (level_, f"{first.delay} min late")
    elif rows:
        note = f"{len(rows)} departure{'s' if len(rows) != 1 else ''} · {TM.ahead_text(board.look_ahead)}"
    used = 0.0
    if badge:
        lv = "info" if badge[0] == "ok" else badge[0]
        used = P.badge(c, right, y + head_h * 0.59, lv, badge[1], bsize, anchor="r", solid=False)
    elif note and w >= 700:
        used = c.caps(right, y + head_h - 36 * k, note, 13, wx.DIM, anchor="r", bold=False)
    c.caps(x + 28 * k, y + 34 * k + 2, "Stop", max(12, 14 * k), wx.LABEL)
    ns = 40 * k
    name = P.fit(c, stop.name, ns, w - 56 * k - used - 20, True)
    nw = c.text(x + 28 * k, base, name, ns, wx.TXT, bold=True)
    if stop.name != stop.id:
        room = w - 56 * k - used - 36 - nw
        sid = f"stop {stop.id}"
        if c.tw(sid, max(13, 18 * k)) <= room:
            c.text(x + 28 * k + nw + 16 * k, base, sid, max(13, 18 * k), wx.DIM)
    top = y + head_h
    c.line([(x + 1, top), (x + w - 1, top)], wx.CARD_EDGE, width=1, round_cap=False)
    if not rows:
        _message(c, x + w / 2, top + (h - head_h) / 2, "unknown" if board.state else "info",
                 "no current departures" if board.state else f"no departures in the {TM.ahead_text(board.look_ahead)}",
                 28 * k, w - 40)
        return
    badge_w = min(200 * k, max(104 * k, max(c.tw(r.route, 50 * k, True) for r in rows) + 44 * k))
    avail = y + h - 10 - top
    hero_h = min(196 * k, avail)
    more = min(len(rows) - 1, int((avail - hero_h) // (100 * k)))
    c.rect(x + 2, top + 1, w - 4, hero_h - 1, FIRST_BAND)
    c.rect(x + 2, top + 1, 6, hero_h - 1, _accent(rows[0]))
    dep_row(c, x + 28 * k, top, w - 56 * k, hero_h, rows[0], True, badge_w, k)
    if more <= 0:
        return
    rest = min((avail - hero_h) / more, 160 * k)
    yy = top + hero_h
    for d in rows[1:1 + more]:
        c.line([(x + 28 * k, yy), (x + w - 28 * k, yy)], ROW_LINE, width=1, round_cap=False)
        dep_row(c, x + 28 * k, yy, w - 56 * k, rest, d, False, badge_w, k)
        yy += rest


def _chips(c: wx.C, routes: Sequence[str], size: float) -> list[tuple[str, float]]:
    out = []
    for r in routes[:4]:
        t = P.fit(c, r, size, 130, True)
        out.append((t, max(size * 2.1, c.tw(t, size, True) + size)))
    return out


def _chips_width(chips: list[tuple[str, float]]) -> float:
    return sum(w + 8 for _, w in chips) - 8 if chips else 0.0


def route_chips(c: wx.C, x: float, y: float, chips: list[tuple[str, float]], size: float) -> None:
    for r, w in chips:
        c.rect(x, y - size * 0.9, w, size * 1.8, wx.TRACK, r=size * 0.4, outline=wx.mix(wx.SOFT, wx.CARD, 0.6), width=1.5)
        c.text(x + w / 2, y + 1, r, size, wx.TXT, anchor="mm", bold=True)
        x += w + 8


def alerts_band(c: wx.C, x: float, y: float, w: float, h: float, board: TM.Board) -> None:
    alerts = board.alerts
    level = P.worst(a.level for a in alerts)
    P.card(c, x, y, w, h, "Service alerts",
           "your stops and routes · worst first" + (f" · +{len(alerts) - 2} more" if len(alerts) > 2 else ""),
           level="unknown" if board.state else level if level in ("warn", "crit") else "ok")
    if board.state or not alerts:
        lv = "unknown" if board.state else "ok"
        P.sev_glyph(c, x + 42, y + 88, 36, lv)
        c.text(x + 74, y + 97, f"Alerts unknown: {board.state}" if board.state
               else "No service alerts on your stops and routes", 26, wx.SOFT)
        return
    rows = alerts[:2]
    step = (h - 52) / max(2, len(rows))
    chips = [_chips(c, a.routes, 17) for a in rows]
    cols = (max(c.tw(a.effect.upper(), 15, True) + 0.14 * 15 * (len(a.effect) - 1) for a in rows),
            max(_chips_width(ch) for ch in chips))
    for i, (a, ch) in enumerate(zip(rows, chips)):
        cy = y + 50 + step * (i + 0.5) - 2
        xx = x + 22
        P.sev_glyph(c, xx + 20, cy, 36, a.level)
        xx += 52
        c.caps(xx, cy + 6, a.effect, 15, P.level_colour(a.level))
        xx += cols[0] + 18
        route_chips(c, xx, cy, ch, 17)
        xx += cols[1] + 18 if cols[1] else 0
        end = x + w - 22
        hw = c.text(xx, cy + 9, P.fit(c, a.head, 26, min(end - xx, w * 0.5), True), 26, wx.TXT, bold=True)
        xx += hw + 18
        if a.detail and end - xx > 120:
            c.text(xx, cy + 9, P.fit(c, a.detail, 20, end - xx), 20, wx.LABEL)


def _strip(board: TM.Board) -> str:
    out = []
    for s in board.stops:
        r = next((r for r in s.rows if not r.cancelled and r.mins is not None), None)
        if r:
            m = "now" if r.mins <= 0 else f"{r.mins} min"
            out.append(f"{s.name.upper()}  {r.route} {r.dest}".rstrip() + f"  {m}")
    return "   ·   ".join(out)


def _alarms(board: TM.Board) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for a in board.alerts:
        if a.level in ("warn", "crit"):
            lines = ", ".join(a.routes[:3])
            text = f"{a.effect}: line {lines}" if lines else a.effect
            out.append((a.level, text[:44]))
    for s in board.stops:
        if not s.rows:
            continue
        first = s.rows[0]
        if first.cancelled and first.level in ("warn", "crit"):
            out.append((first.level, f"{s.name[:24]}: next cancelled"))
        elif first.late and first.delay:
            out.append((first.level if first.level != "ok" else "info", f"{first.route[:12]} {first.delay} min late"))
    order = {"crit": 0, "unknown": 1, "warn": 2, "info": 3, "ok": 4}
    out = sorted(dict.fromkeys(out), key=lambda a: order.get(a[0], 5))
    return out[:4]


def _grid(n: int) -> tuple[int, int]:
    return (1, 1) if n <= 1 else (2, 1) if n == 2 else (3, 1) if n == 3 else (2, 2) if n == 4 else (3, 2)


class TransitScene(P.PageScene):
    """``graphics: {scene: transit, source, title, stops, ...}`` (``core/transitopts.py``)."""

    def __init__(self, w: int, h: int, *, title: str = "", tz: str = "UTC", hour_format: str = "24h",
                 stops: Sequence[str] = (), **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.tz, self.hour_format, self.stops = title, tz, hour_format, tuple(stops)

    def model(self, view: Any, t: float) -> tuple[TM.Board, str, str, str]:
        board = TM.board(view, t, tz=self.tz, hour_format=self.hour_format, stops=self.stops)
        now = datetime.fromtimestamp(t, TM.zone(self.tz))
        return board, TM.clock_text(now, self.hour_format), now.strftime("%A"), f"{now.day} {now.strftime('%B %Y')}"

    def draw(self, c: wx.C, model: tuple[TM.Board, str, str, str]) -> None:
        board, clock, weekday, date = model
        shown = board.stops[:MAX_CARDS]
        n = len(board.stops)
        parts = [f"{n} stop{'s' if n != 1 else ''}"]
        if not board.state:
            parts.append(f"{board.departures} departure{'s' if board.departures != 1 else ''}")
        if board.feed_age is not None and not board.state:
            parts.append(f"feed {board.feed_age} s old")
        if not board.state:
            parts.append("names from the static GTFS" if board.static_names else "ids only (no static GTFS)")
        P.header(c, self.title or "Departures", clock, weekday, date, live=not board.state,
                 live_word=board.state or "", info="  ·  ".join(parts), strip=_strip(board), alarms=_alarms(board),
                 quiet="alarms unknown" if board.state else "no alarms")
        top, bot = 124, 1040
        ch = bot - top - ALERT_H - 16
        cols, rows = _grid(len(shown))
        cw = (1856 - 16 * (cols - 1)) / cols
        rh = (ch - 16 * (rows - 1)) / rows
        for i, stop in enumerate(shown):
            stop_card(c, 32 + (i % cols) * (cw + 16), top + (i // cols) * (rh + 16), cw, rh, stop, board)
        if not shown:
            P.card(c, 32, top, 1856, ch, level="unknown" if board.state else "ok")
            _message(c, 960, top + ch / 2, "unknown" if board.state else "info",
                     board.state or "no departures", 34, 1700)
        alerts_band(c, 32, bot - ALERT_H, 1856, ALERT_H, board)
        level = P.worst([d.level for s in board.stops for d in s.rows] + [a.level for a in board.alerts])
        word = "UNKNOWN" if board.state else "OK" if level == "info" else level.upper()
        text = (f"TRANSIT {word}  ·  predicted times from the agency's GTFS-realtime TripUpdates  ·  the board is what "
                f"the agency predicts, not the timetable")
        if not board.state:
            text += f"  ·  {board.cancelled} cancelled  ·  {board.n_alerts} alerts"
        if n > MAX_CARDS:
            text = f"+{n - MAX_CARDS} more stops not shown  ·  " + text
        P.footer(c, text)


# ---------------------------------------------------------------- the box
def box_picture(board: TM.Board, w: int, h: int, max_rows: int | None = None) -> Image.Image:
    """The picture of a ``transit.board`` box of ``w`` x ``h`` pixels. The design is 960 x 540; a wider or taller box
    gets more room, a small one a smaller layout with fewer rows."""
    w, h = max(1, w), max(1, h)
    scale = max(min(w / 960, h / 540), min(0.55, w / 560, h / 230))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    multi = len(board.stops) > 1
    deps = [d for s in board.stops for d in s.rows]
    if multi:
        deps.sort(key=lambda d: (d.mins is None, d.mins or 0))
    running = next((d.mins for d in deps if not d.cancelled and d.mins is not None), None)
    if max_rows:
        deps = deps[:max_rows]
    first = deps[0] if deps else None
    canc = first is not None and first.cancelled
    level = "unknown" if board.state else first.level if canc and first.level in ("warn", "crit") else "ok"  # type: ignore[union-attr]
    P.card(c, 4, 4, rw - 8, rh - 8, level=level)
    top = 58.0 if rh >= 250 else 6.0
    if top > 10:
        used = 24.0
        if board.feed_age is not None and not board.state and rw >= 560:
            used += c.caps(rw - 24, 38, f"feed {board.feed_age} s old", 13, wx.DIM, anchor="r", bold=False) + 20
        if canc:
            text = "no running departure" if running is None else f"next in {running} min"
            lv = "info" if first.level == "ok" else first.level  # type: ignore[union-attr]
            used += P.badge(c, rw - used, 31, lv, text, 13, anchor="r", solid=False) + 20
        title = "Transit" if multi or not board.stops else f"Transit · {board.stops[0].name}"
        room = rw - used - 24
        title = title.upper()
        while len(title) > 4 and sum(c.tw(ch, 17, True) + 2.4 for ch in title) > room:
            title = title[:-2] + "…"
        c.caps(24, 38, title, 17, wx.SOFT)
        c.line([(5, top), (rw - 5, top)], wx.CARD_EDGE, width=1, round_cap=False)
    foot = 44.0 if rh >= 300 else 0.0
    bottom = rh - 8 - foot
    if not deps:
        _message(c, rw / 2, (top + bottom) / 2, "unknown" if board.state else "info",
                 board.state or f"no departures in the {TM.ahead_text(board.look_ahead)}", 26, rw - 40)
    else:
        # narrow boxes scale the rows down; rows that do not fit are left out
        kx = min(1.0, rw / 900)
        hero_h = min(142.0, bottom - top)
        more = max(0, min(len(deps) - 1, int((bottom - top - hero_h) // 80)))
        rest = min((bottom - top - hero_h) / more, 130.0) if more else 0.0
        if not more:
            hero_h = bottom - top
        bw = min(170.0, max(84.0, max(c.tw(d.route, 40, True) for d in deps) + 36)) * max(0.75, kx)
        hk = min(0.8 * max(0.7, kx), hero_h / 170)
        c.rect(6, top + 1, rw - 12, hero_h - 1, FIRST_BAND)
        c.rect(6, top + 1, 6, hero_h - 1, _accent(deps[0]))
        dep_row(c, 28, top, rw - 56, hero_h, deps[0], True, bw, hk, show_stop=multi)
        yy = top + hero_h
        for d in deps[1:1 + more]:
            c.line([(24, yy), (rw - 24, yy)], ROW_LINE, width=1, round_cap=False)
            dep_row(c, 28, yy, rw - 56, rest, d, False, bw, 0.88 * max(0.75, kx), show_stop=multi)
            yy += rest
    if foot:
        yy = bottom
        c.line([(5, yy), (rw - 5, yy)], wx.CARD_EDGE, width=1, round_cap=False)
        ay = yy + foot / 2 - 1
        if board.state:
            P.sev_glyph(c, 40, ay, 24, "unknown")
            c.text(62, ay + 7, P.fit(c, board.state, 19, rw - 90), 19, wx.SOFT)
        elif board.alerts:
            a = board.alerts[0]
            P.sev_glyph(c, 40, ay, 26, a.level)
            xx = 62 + c.caps(62, ay + 5, a.effect, 13, P.level_colour(a.level)) + 12
            chips = _chips(c, a.routes[:2], 14)
            route_chips(c, xx, ay, chips, 14)
            xx += _chips_width(chips) + 12 if chips else 0
            c.text(xx, ay + 7, P.fit(c, a.head, 19, rw - 28 - xx, True), 19, wx.TXT, bold=True)
        else:
            P.sev_glyph(c, 40, ay, 24, "ok")
            c.text(62, ay + 7, "No service alerts", 19, wx.SOFT)
    return c.done(w, h)
