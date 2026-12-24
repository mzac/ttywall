"""The picture of the ``hazards.space`` box (#898): the planetary Kp index with its 0-9 scale (the meter of the HF
propagation page), the NOAA G/R/S levels in force as three badges, and the recent SWPC alerts. Values come from
``render/spacemodel.py``. Pillow only, no I/O.

Amber and red fills, state marks and number colours appear only at the severity the text version has. A level above
zero without a threshold is tinted with its colour on the scale."""
from __future__ import annotations

from PIL import Image

from ttywall.render import spacemodel as SM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.hfprop import K_COL, K_WORD, MISSING, k_scale, k_word

NAMES = {"G": ("geomagnetic",), "R": ("radio blackout", "radio"), "S": ("radiation",)}     # longest that fits
CREDIT = "NOAA SWPC"
ROW = 20            # pitch of an alert line


def _alarm(level: str) -> bool:
    return level in ("warn", "crit")


def _kp(c: wx.C, x: float, y: float, w: float, m: SM.Model) -> None:
    """Caps label, big value, its word and the meter; 122 units high."""
    cw = c.tw(CREDIT, 13)
    c.text(x + w, y + 14, CREDIT, 13, wx.LABEL, anchor="rs")
    for label in ("Planetary Kp · 3 h", "Planetary Kp", "Kp"):      # the longest that leaves room for the credit
        if c.tw(label.upper(), 14, True) + 0.14 * 14 * (len(label) - 1) + cw + 12 <= w:    # as ``C.caps`` spaces it
            break
    c.caps(x, y + 14, label, 14, wx.LABEL)
    value = MISSING if m.kp is None else f"{m.kp:.1f}"
    col = wx.UNKNOWN if m.kp is None else P.level_colour(m.kp_level) if _alarm(m.kp_level) else wx.TXT
    nw = c.text(x, y + 66, value, 58, col)
    tx = x + nw + 14
    room = x + w - tx
    # the feed gives thirds (4.67 = "5-", which NOAA counts as 5), so the word and the segment go by the nearest
    k = None if m.kp is None else round(m.kp)
    if k is None:
        c.text(tx, y + 50, P.fit(c, m.kp_note, 22, room, True), 22, wx.UNKNOWN, bold=True)
    else:
        word = k_word(k)
        left = tx
        if _alarm(m.kp_level):
            P.sev_glyph(c, tx + 10, y + 36, 20, m.kp_level)
            left += 28
        c.text(left, y + 44, P.fit(c, word, 24, x + w - left, True), 24, col, bold=True)
        sub = K_WORD[k].lower() if k >= 5 else "geomagnetic field"
        c.text(tx, y + 66, P.fit(c, sub, 16, room), 16, wx.SOFT)
    k_scale(c, x, y + 88, w, k, h=14)


def _badge_colours(s: SM.Scale) -> tuple:
    """(fill, edge, ink) of a level badge."""
    if s.level is None:
        return wx.mix(wx.CARD, wx.BG, 0.5), wx.CARD_EDGE, wx.UNKNOWN
    if _alarm(s.severity):
        col = P.level_colour(s.severity)
        return wx.mix(col, wx.CARD, 0.72), col, col
    if s.level:
        col = K_COL[4 + s.level]                # G1 is Kp 5, and so on up the meter
        return wx.mix(col, wx.CARD, 0.86), wx.mix(col, wx.CARD, 0.45), wx.mix(col, wx.TXT, 0.25)
    return wx.TRACK, wx.TRACK, wx.SOFT


def _code(s: SM.Scale) -> str:
    return s.letter + (MISSING if s.level is None else str(s.level))


def _word(s: SM.Scale) -> str:
    return "no value" if s.level is None else s.text.capitalize() or f"Level {s.level}"


def _badge_row(c: wx.C, x: float, y: float, w: float, h: float, s: SM.Scale) -> None:
    """One level as a wide badge: the code, NOAA's word, the scale's name."""
    fill, edge, ink = _badge_colours(s)
    c.rect(x, y, w, h, fill, r=8, outline=edge, width=2 if _alarm(s.severity) else 1)
    cy = y + h / 2
    c.text(x + 12, cy + 9, _code(s), 26, ink, bold=True)
    left = x + 62
    if _alarm(s.severity):
        P.sev_glyph(c, left + 9, cy, 18, s.severity, fill)
        left += 26
    word = P.fit(c, _word(s), 18, x + w - 10 - left, True)
    ww = c.text(left, cy + 6, word, 18, wx.TXT if s.level else wx.SOFT, bold=True)
    room = x + w - 10 - (left + ww + 12)
    name = next((n for n in NAMES[s.letter] if c.tw(n, 14) <= room), "")
    if name:
        c.text(x + w - 10, cy + 5, name, 14, wx.SOFT if s.level else wx.LABEL, anchor="rs")


def _badge_col(c: wx.C, x: float, y: float, w: float, h: float, s: SM.Scale) -> None:
    """One level as a tall badge of a row of three."""
    fill, edge, ink = _badge_colours(s)
    c.rect(x, y, w, h, fill, r=8, outline=edge, width=2 if _alarm(s.severity) else 1)
    cx = x + w / 2
    c.text(cx, y + 32, _code(s), 30, ink, anchor="ms", bold=True)
    if _alarm(s.severity):
        P.sev_glyph(c, x + w - 14, y + 14, 16, s.severity, fill)
    c.text(cx, y + 53, P.fit(c, _word(s), 17, w - 8, True), 17, wx.TXT if s.level else wx.SOFT, anchor="ms",
           bold=True)
    c.text(cx, y + 71, P.fit(c, NAMES[s.letter][0], 13, w - 6), 13, wx.SOFT if s.level else wx.LABEL, anchor="ms")


def _alerts(c: wx.C, x: float, y: float, w: float, bottom: float, cols: int, m: SM.Model) -> None:
    """The alert lines between ``y`` and ``bottom`` in ``cols`` columns, newest first; the last line ends with the
    number not shown."""
    rows = max(0, int((bottom - y) // ROW))
    if not rows:
        return
    if not m.alerts:
        c.text(x, y + 16, P.fit(c, m.alerts_note, 17, w), 17, wx.LABEL)
        return
    shown = m.alerts[:rows * cols]
    hidden = len(m.alerts) - len(shown) + m.more
    cw = (w - (cols - 1) * 24) / cols
    for i, a in enumerate(shown):
        cx = x + (i // rows) * (cw + 24)
        base = y + (i % rows) * ROW + 16
        room = cw
        if hidden and i == len(shown) - 1:
            more = f"+{hidden} more"
            c.text(cx + cw, base, more, 14, wx.LABEL, anchor="rs")
            room -= c.tw(more, 14) + 12
        c.text(cx + 34, base, a.age, 15, wx.LABEL, anchor="rs")
        left = cx + 46
        if a.severity != "ok":
            P.sev_glyph(c, left + 7, base - 6, 14, a.severity)
            left += 20
        if a.tag:
            col = P.level_colour(a.severity) if a.severity != "ok" else wx.SOFT
            left += c.text(left, base, a.tag, 17, col, bold=True) + 8
        c.text(left, base, P.fit(c, a.text, 17, cx + room - left), 17, wx.TXT)


def box_picture(m: SM.Model, w: int, h: int) -> Image.Image:
    """The picture of a ``hazards.space`` box of ``w`` x ``h`` pixels. A wide box has the Kp meter left and the three
    levels right, a narrow or tall one has the levels in a row under the meter; the alerts take what is left."""
    w, h = max(1, w), max(1, h)
    stacked = w < h * 1.2
    # a much taller box than the usual gets more alert lines rather than ever larger text
    scale = min(w / 400, h / 360) if stacked else min(w / 560, h / 200, max(1.25, h / 300))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    if m.reason:
        c.rect(4, 4, rw - 8, rh - 8, wx.CARD, r=12, outline=wx.mix(wx.UNKNOWN, wx.CARD, 0.3), width=2)
        P.sev_glyph(c, rw / 2, rh / 2 - 30, 44, "unknown")
        c.text(rw / 2, rh / 2 + 22, P.fit(c, "No current space weather", 26, rw - 24, True), 26, wx.TXT, anchor="ms",
               bold=True)
        c.text(rw / 2, rh / 2 + 50, P.fit(c, f"{m.reason} · NOAA SWPC", 17, rw - 24), 17, wx.LABEL, anchor="ms")
        return c.done(w, h)
    level = P.worst([m.kp_level, *(s.severity for s in m.scales if _alarm(s.severity))])
    P.card(c, 4, 4, rw - 8, rh - 8, level=level if _alarm(level) else "ok", r=12)
    if stacked:
        _kp(c, 16, 12, rw - 32, m)
        bw = (rw - 32 - 16) / 3
        for i, s in enumerate(m.scales):
            _badge_col(c, 16 + i * (bw + 8), 142, bw, 80, s)
        top, cols = 232.0, 1
    else:
        left = min(rw * 0.52, 440.0)
        _kp(c, 16, 8, left - 16, m)
        bx = left + 16
        for i, s in enumerate(m.scales):
            _badge_row(c, bx, 11 + i * 41, rw - 14 - bx, 36, s)
        top, cols = 132.0, 2 if rw >= 960 else 1
    _alerts(c, 16, top, rw - 32, rh - 6, cols, m)
    return c.done(w, h)
