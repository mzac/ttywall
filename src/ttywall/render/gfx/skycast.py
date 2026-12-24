"""The pictures of the ``skycast.now``, ``hours`` and ``outlook`` boxes (#896), in the family of the Tonight page: the
same hourly cells (brighter = better, amber past a limit). Values from ``render/skycastmodel.py``. At scale 1 a unit
is a pixel. Pillow only, no I/O."""
from __future__ import annotations

from PIL import Image

from ttywall.render import skycastmodel as S
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import tonight as T
from ttywall.render.gfx import wxcanvas as wx

LABELS = {"cloud": "Cloud", "seeing": "Seeing", "transparency": "Transp.", "jet": "Jet", "wind": "Wind",
          "dew": "Dew gap"}
ORDER = ("cloud", "wind", "dew", "seeing", "transparency", "jet")       # the first to be kept when rows are short
ROW_MIN, CELL_MIN, HEAD = 24, 31, 24
NIGHT_HOURS = 12


def _unit(key: str, unit: str) -> str:
    if "best" in unit:
        return unit.split(", ")[-1].replace(" = ", " ")      # "1-8, 1 = best" -> "1 best"
    return "arcsec" if key == "seeing" and unit.startswith("arcsec") else unit


def _stamp(c: wx.C, stamp: S.Stamp, rw: float, y: float, size: float = 14) -> float:
    """Age and credit at the right end of the top line, never cut: smaller instead. Returns the width taken."""
    age = f"OLD: {stamp.age}" if stamp.old else stamp.age
    text = f"  ·  {stamp.credit}" if stamp.credit else ""
    width = c.tw(age, size, stamp.old) + c.tw(text, size)
    if width > rw - 12:
        size *= (rw - 12) / width
    c.text(rw - 6, y, text, size, wx.LABEL, anchor="rs")
    c.text(rw - 6 - c.tw(text, size), y, age, size, wx.AMBER if stamp.old else wx.SOFT, anchor="rs", bold=stamp.old)
    return c.tw(age, size, stamp.old) + c.tw(text, size) + 6


def _legend(c: wx.C, text: str, room: float) -> None:
    """The words at the left of the top line, when the whole of one fits."""
    for s in (text, text.split("  ·  ")[0]):
        if c.tw(s, 14) <= room:
            c.text(8, 17, s, 14, wx.DIM)
            return


def hours_picture(m: S.Hours, w: int, h: int) -> Image.Image:
    """The hours as columns, the conditions as rows: fewer rows and hours in a small box, never smaller text."""
    w, h = max(1, w), max(1, h)
    scale = max(0.8, min(2.0, w / 900, h / 180))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    taken = _stamp(c, m.stamp, rw, 17)
    _legend(c, "brighter = better  ·  amber = past your limit", rw - taken - 24)
    label_w = 138.0 if rw >= 700 else 92.0
    top, foot = HEAD + 22, 3
    room = max(1, int((rh - top - foot) // ROW_MIN))
    by_key = {key: (unit, cells) for key, unit, cells in m.rows}
    keep = [k for k in ORDER if k in by_key][:room]
    rows = [r for r in m.rows if r[0] in keep]
    count = max(1, min(len(m.labels), int((rw - label_w - 6) // CELL_MIN)))
    cw = (rw - label_w - 6) / count
    rowh = min(52.0, (rh - top - foot) / max(1, len(rows)))
    # hour labels: every one that fits, else every second or third; the running hour always
    widest = max((c.tw(t, 15, True) for t in m.labels[:count]), default=0)
    every = 1
    while widest + 6 > cw * every and every < count:
        every += 1
    for i in range(0, count, every):
        x = label_w + (i + 0.5) * cw
        if i == 0:
            pill = max(cw - 2, c.tw(m.labels[0], 15, True) + 8)
            c.rect(x - pill / 2, HEAD + 2, pill, 19, wx.TXT, r=5)
            c.text(x, HEAD + 12, m.labels[0], 15, wx.BG, anchor="mm", bold=True)
        else:
            c.text(x, HEAD + 12, m.labels[i], 15, wx.LABEL, anchor="mm")
    for n, (key, unit, cells) in enumerate(rows):
        y = top + n * rowh
        mid = y + rowh / 2
        c.text(8, mid, LABELS[key], 16, wx.SOFT, anchor="lm", bold=True)
        unit = _unit(key, unit)
        room_u = label_w - 18 - c.tw(LABELS[key], 16, True)
        if c.tw(unit, 11) <= room_u:
            c.text(label_w - 6, mid + 1, unit, 11, wx.DIM, anchor="rm")
        for i, cell in enumerate(cells[:count]):
            T.cond_cell(c, cell, label_w + i * cw + 1.5, y + 1.5, cw - 3, rowh - 3, 17, 14, floor=9)
    c.rect(label_w, top, cw, len(rows) * rowh, None, outline=wx.TXT, width=2, r=6)        # this hour
    return c.done(w, h)


def now_picture(m: S.Hours, w: int, h: int) -> Image.Image:
    """The running hour as tiles, one per condition; a narrow box puts them in two rows."""
    w, h = max(1, w), max(1, h)
    scale = max(0.8, min(2.0, w / 620, h / 140))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    taken = _stamp(c, m.stamp, rw, 17)
    _legend(c, "now", rw - taken - 24)
    by_key = {key: (unit, cells) for key, unit, cells in m.rows}
    notes = dict(m.notes)
    order = [k for k in ORDER if k in by_key]
    lines = 1 if rw / max(1, len(order)) >= 92 else 2
    lines = max(1, min(lines, int((rh - HEAD) // 52)))
    per = max(1, min(-(-len(order) // lines), int((rw - 4) // 80)))
    keep = order[:per * lines]
    keys = [key for key, _, _ in m.rows if key in keep]
    tw, th = (rw - 4) / per, (rh - HEAD - 2) / lines
    for n, key in enumerate(keys):
        unit, cells = by_key[key]
        cell = cells[0]
        x, y = 2 + n % per * tw, HEAD + n // per * th
        box = (x + 2, y + 2, tw - 4, th - 4)
        T.cond_cell(c, S.M.Cell(cell.t, "", cell.q, cell.warn), *box)
        ink = wx.AMBER if cell.warn else wx.LABEL if cell.q is None else wx.TXT
        mid = x + tw / 2
        head = f"{LABELS[key]} {_unit(key, unit)}"
        c.text(mid, y + 16, P.fit(c, head if c.tw(head, 13) <= tw - 10 else LABELS[key], 13, tw - 10), 13, wx.SOFT,
               anchor="ms")
        note = notes.get(key, "")
        note = note if th >= 76 and c.tw(note, 11) <= tw - 8 else ""
        value = "unknown" if cell.q is None else cell.text
        size = min(34.0, (th - 26 - (14 if note else 0)) * 0.9)
        width = c.tw(value, size, True)
        if width > tw - 14:
            size *= (tw - 14) / width
        c.text(mid, y + 20 + (th - 24 - (14 if note else 0)) / 2, value, size, ink, anchor="mm", bold=True)
        if note:
            c.text(mid, y + th - 9, note, 11, wx.SOFT, anchor="ms")
    return c.done(w, h)


def _lines(c: wx.C, parts: tuple[str, ...], room: float, most: int, size: float) -> list[str]:
    """The phrase on at most ``most`` lines: as many of its parts as fit whole, the first one in any case."""
    for n in range(len(parts), 0, -1):
        lines: list[str] = []
        line = ""
        for word in "; ".join(parts[:n]).split():
            if line and c.tw(f"{line} {word}", size) > room:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}" if line else word
        lines.append(line)
        if len(lines) <= most and all(c.tw(s, size) <= room for s in lines):
            return lines
    if not parts:
        return []
    # "clear until 04, then cloud", "cloud, clear from 23": the clear hours are what matters
    short = next((s for s in parts[0].split(", ") if s.startswith("clear ")), parts[0])
    return [P.fit(c, short, size, room)]


def _bar(c: wx.C, m: S.Outlook, night: S.Night, x: float, y: float, w: float, h: float, tonight: bool) -> None:
    """18:00 to 06:00, an hour a step: green within the limits, dark past one, an outline where unknown."""
    step = w / NIGHT_HOURS
    c.rect(x, y, w, h, T.ROW_BG, r=4)
    have = {at: (state, over) for at, state, over in night.hours if 0 <= at < NIGHT_HOURS}
    for at in range(NIGHT_HOURS):
        state, over = have.get(at, ("unknown", False))
        xa = x + at * step + 0.5
        if state == "good":
            c.rect(xa, y, step - 1, h, T.OLD_BAR if m.stamp.old or over else wx.GOOD, r=3)
        elif state == "bad":
            c.rect(xa, y, step - 1, h, T.CELL_BAD, r=3)
        else:
            c.rect(xa, y, step - 1, h, wx.CARD, r=3, outline=wx.CARD_EDGE, width=1)
            if step >= 8 and h >= 14:
                c.text(xa + step / 2, y + h / 2, "?", 11, wx.LABEL, anchor="mm")
    if tonight and m.now is not None and 0 <= m.now <= NIGHT_HOURS:
        c.line([(x + m.now * step, y - 4), (x + m.now * step, y + h + 3)], wx.TXT, width=2, round_cap=False)


def _ticks(c: wx.C, m: S.Outlook, x: float, y: float, w: float) -> None:
    for text, at, anchor in zip(m.ticks, (x, x + w / 2, x + w), ("ls", "ms", "rs")):
        c.text(at, y, text, 12, wx.LABEL, anchor=anchor)


def outlook_picture(m: S.Outlook, w: int, h: int) -> Image.Image:
    """The coming nights side by side; as rows in a box that is high for its width."""
    w, h = max(1, w), max(1, h)
    scale = max(0.8, min(2.0, w / 620, h / 140))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    taken = _stamp(c, m.stamp, rw, 15, 13)
    _legend(c, "green = good hours", rw - taken - 24)
    n = len(m.nights)
    if not n:
        c.text(rw / 2, rh / 2 + 8, "No forecast for these nights", 18, wx.LABEL, anchor="ms")
        return c.done(w, h)
    top = 22.0
    if rw < 2.6 * rh and (rh - top) / n >= 56:
        each = min(120.0, (rh - top) / n)
        top += max(0.0, (rh - top - n * each) / 2)
        for i, night in enumerate(m.nights):
            y = top + i * each
            name_w = max(c.tw(s.name, 17, True) for s in m.nights) + 16
            c.text(8, y + 20, night.name, 17, wx.TXT, bold=True)
            x, bw = 8 + name_w, rw - name_w - 16
            _bar(c, m, night, x, y + 6, bw, 18, i == 0)
            text_y = 43
            if each >= 80:
                _ticks(c, m, x, y + 37, bw)
                text_y = 57
            for k, line in enumerate(_lines(c, night.phrase, rw - 16, max(1, int((each - text_y + 14) // 19)), 16)):
                c.text(8, y + text_y + k * 19, line, 16, wx.SOFT)
        return c.done(w, h)
    cw = rw / n
    low = rh < 128          # a low box: no hour labels
    bar_h = 14.0 if low else max(18.0, min(34.0, rh * 0.16))
    for i, night in enumerate(m.nights):
        x = i * cw + 8
        bw = cw - 16
        if i:
            c.rect(i * cw, top + 4, 1, rh - top - 10, wx.CARD_EDGE)
        c.text(x, top + 18, P.fit(c, night.name, 18, bw, True), 18, wx.TXT, bold=True)
        unknown = any(state == "unknown" and not over for _, state, over in night.hours)
        good = f"{night.good} h good" if night.good else "" if unknown else "none good"
        if c.tw(night.name, 18, True) + c.tw(good, 13) + 8 <= bw:
            c.text(x + bw, top + 18, good, 13, wx.GOOD if night.good and not m.stamp.old else wx.LABEL, anchor="rs")
        y = top + 26
        _bar(c, m, night, x, y, bw, bar_h, i == 0)
        if not low:
            _ticks(c, m, x, y + bar_h + 14, bw)
        y += bar_h + (18 if low else 33)
        for k, line in enumerate(_lines(c, night.phrase, bw, max(1, int((rh - y + 13) // 19)), 16)):
            c.text(x, y + k * 19, line, 16, wx.SOFT)
    return c.done(w, h)
