"""The sample page of docs/design/style-guide.md (#904): every part and state of ``render/gfx/pagekit.py`` on one
1920 x 1080 page, drawn with the kit's own functions and constants so that guide and code cannot drift apart. It is not
a page of the product: ``scripts/gfx-screenshots.py`` renders it to ``docs/images/style-sample.webp`` and
``tests/render/gfx/test_style.py`` checks it. Synthetic data only. Copy it as the start of a new page."""
from __future__ import annotations

import math
from typing import Any

from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

# (name in the guide, colour): the swatches of the picture and the colour table of the guide (the test compares them)
SURFACES = (("BG", wx.BG), ("CARD", wx.CARD), ("CARD_EDGE", wx.CARD_EDGE), ("TRACK", wx.TRACK), ("GRID", wx.GRID))
TEXT_LEVELS = (("TXT", wx.TXT), ("SOFT", wx.SOFT), ("LABEL", wx.LABEL), ("DIM", wx.DIM))
STATUS = (("GOOD", wx.GOOD), ("CYAN", P.CYAN), ("AMBER", wx.AMBER), ("RED", wx.RED), ("UNKNOWN", wx.UNKNOWN),
          ("LIVE", wx.LIVE), ("INK", P.INK))
DATA = (("HOT", wx.HOT), ("COLD", wx.COLD), ("FEELS", wx.FEELS), ("PRESS", wx.PRESS), ("HUMID", wx.HUMID),
        ("RAIN", wx.RAIN), ("SUN", wx.SUN))

# (role, size, bold, sample) of the type scale
TYPE = (("hero number", 124, False, "21.4"), ("big value", 72, False, "1016"), ("page title", 40, True, "Page title"),
        ("value / row", 28, False, "Northfield  08:14"), ("body", 20, False, "a line of detail"),
        ("note", 16, False, "secondary detail"), ("smallest", 13, False, "axis 0 · 50 · 100"))

WORDS = {"ok": "ok", "info": "info", "warn": "warning", "crit": "critical", "unknown": "unknown"}


def _swatches(c: wx.C, x: float, y: float, title: str, items: tuple) -> None:
    c.caps(x, y, title, 13)
    for i, (name, col) in enumerate(items):
        sx = x + i * 112
        c.rect(sx, y + 8, 96, 28, col, r=6, outline=wx.DIM, width=1)
        c.text(sx, y + 53, name, 13, wx.SOFT)
        c.text(sx, y + 70, "#%02x%02x%02x" % col, 13, wx.DIM)


def _curve() -> P.Curve:
    """A synthetic day of solar on wind: measured until 14:00, the forecast after it, one hole in the data."""
    day = 1781308800.0                                      # 2026-06-13 00:00 UTC
    solar = [(day + h * 3600, round(max(0.0, 9.0 * math.sin(math.pi * (h - 5) / 15)), 2) if 5 < h < 20 else 0.0)
             for h in range(25)]
    wind = [(day + h * 3600, None if h == 5 else round(5.0 + 1.5 * math.sin(h / 3.0), 2)) for h in range(25)]
    return P.Curve((P.Series(tuple(wind[:15]), wx.COLD, "Wind", tuple(wind[14:])),
                    P.Series(tuple(solar[:15]), wx.SUN, "Solar", tuple(solar[14:]))),
                   day, day + 86400, unit="GW", now=day + 14 * 3600, stacked=True)


def _empty_card(c: wx.C, x: float, y: float, w: float, h: float, label: str, level: str, title: str, how: str) -> None:
    """A card with nothing to show: the mark, what is wrong in words and what to do. Never a zero."""
    P.card(c, x, y, w, h, label, level=level)
    up = (152 - h) / 2                                      # a low card moves the mark and the words up
    P.sev_glyph(c, x + 44, y + 76 - up, 36, level)
    c.text(x + 74, y + 86 - up, P.fit(c, title, 26, w - 96), 26, wx.TXT)
    c.text(x + 24, y + 122 - up * 1.3, P.fit(c, how, 18, w - 48), 18, wx.LABEL)


class SampleScene(P.PageScene):
    def model(self, view: Any, t: float) -> str:
        return "sample"

    def draw(self, c: wx.C, model: str) -> None:
        P.header(c, "Style sample", "14:27", "Saturday", "13 June 2026", live=True,
                 info="source example1  ·  updated 4 s ago", strip="ONE LINE  value 21.4 °C   ·   the page in one line",
                 alarms=[("crit", "UPS on battery"), ("warn", "Disk 91 %"), ("unknown", "node1 no data")])

        # type scale
        P.card(c, 32, 124, 620, 532, "Type by role", "size in units = px at 1080p")
        y = 180.0
        for role, size, bold, sample in TYPE:
            y += size * 0.95
            c.text(56, y, sample, size, wx.TXT if size >= 20 else wx.LABEL, bold=bold)
            c.text(628, y, f"{role} {size}", 14, wx.DIM, anchor="rs")
            y += 16

        # levels
        P.card(c, 668, 124, 600, 300, "Levels: colour + shape + word", "badge · glyphs")
        for i, level in enumerate(P.LEVELS):
            yy = 190 + i * 46
            P.sev_glyph(c, 708, yy, 32, level)
            P.badge(c, 744, yy, level, WORDS[level], 16)
            P.badge(c, 920, yy, level, WORDS[level], 16, solid=False)
            c.text(1096, yy + 6, f'"{level}"', 18, wx.LABEL)
            if level in ("warn", "unknown", "crit"):
                P.handled_glyph(c, 1228, yy, 30, level)         # somebody has it: the same shape, outlined

        # values, missing values, cut text, struck text, lines
        P.card(c, 668, 440, 600, 216, "Values and words")
        x = 692 + c.value(692, 540, "21.4", "°C", 64)
        x = x + 40 + c.value(x + 40, 540, "−2.4", "kW", 64)
        c.value(x + 40, 540, "–", "kW", 64, fill=wx.DIM)
        c.text(692, 586, P.fit(c, "A very long name from a source is cut with an ellipsis, never spilled", 20, 552), 20,
               wx.SOFT)
        w = c.text(692, 628, "08:10", 24, wx.DIM)
        P.strike(c, 692, 628, w, 24, wx.DIM)
        c.text(692 + w + 16, 628, "08:14  +4 min", 24, wx.TXT)
        P.dashed(c, [(960, 620), (1150, 620)], wx.LABEL, width=2)
        P.arrow_head(c, 1176, 620, 90, 18, wx.LABEL)
        c.text(1196, 628, "est.", 18, wx.LABEL)

        # states of a card
        _empty_card(c, 1284, 124, 604, 128, "Old data", "unknown", "Stale: last update 3 h ago",
                    "Old values are blanked or marked, never shown as current.")
        _empty_card(c, 1284, 264, 604, 128, "Failed", "unknown", "The feed cannot be read",
                    "The same words in the header, the strip and the card.")
        _empty_card(c, 1284, 404, 604, 128, "Nothing to show", "info", "No departures in the next hour",
                    "Nothing wrong: say what there is none of.")
        c.circle(62, 626, 7, fill=wx.LIVE)
        lw = c.caps(78, 633, "Live", 16, wx.LIVE)
        x = 78 + lw + 40
        c.circle(x, 626, 7, fill=wx.UNKNOWN)
        c.circle(x, 626, 3.5, fill=wx.BG)
        c.caps(x + 15, 633, "Stale / no data", 16, wx.UNKNOWN)

        # the curve card (#806)
        P.curve_card(c, 1284, 544, 604, 248, "Curve card", _curve(), note="stacked · forecast")

        # card edges by level
        for i, level in enumerate(("ok", "warn", "crit", "unknown")):
            x = 32 + i * 222
            P.card(c, x, 672, 206, 120, f"card {level}", level=level)
            c.value(x + 22, 768, "–" if level == "unknown" else str((42, 88, 97)[min(i, 2)]), "%", 46,
                    fill=wx.DIM if level == "unknown" else wx.TXT)

        # problem on the page
        level = P.worst(("warn", "crit"))                       # a card takes the worst level in it
        P.card(c, 920, 672, 348, 120, "Problem on the page", level=level)
        c.line([(942, 782), (1052, 782)], P.level_colour(level), width=4)
        P.badge(c, 942, 732, "crit", "UPS on battery", 16)
        c.text(942, 766, "header pill, card edge, mark", 16, wx.LABEL)

        # colours
        P.card(c, 32, 808, 1856, 232, "Colours", "from wxcanvas and pagekit only")
        _swatches(c, 54, 860, "surfaces", SURFACES)
        _swatches(c, 944, 860, "text levels", TEXT_LEVELS)
        _swatches(c, 54, 954, "status (state only)", STATUS)
        _swatches(c, 944, 954, "data (identity)", DATA)

        P.footer(c, "Data: example.com (the credit of the source comes first)  ·  one note about how to read the page")


def picture(w: int = 1920, h: int = 1080):
    """The sample with a warning on the server (border) and the key bar, as a display shows a page."""
    sc = SampleScene(w, h, fmt="xrgb8888")
    sc.set_alert(0, 1, False)
    sc.set_hints((("?", "help", 0), ("n", "next page", 1), ("m", "mute", 2)))
    return sc.render(0.0)
