"""Drawing of the message board (#130, docs/messages.md): the banner across the top of a page and the ``messages``
widget. Text comes from posters (untrusted) and passes ``Canvas.text``'s filter like all other text."""
from __future__ import annotations

import textwrap
from typing import Any, Sequence

from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize

# (text, background) of the banner per severity; the flash phase B is the inverse: severity colour on black
BANNER = {"info": (W.C_WHITE, W.C_BLUE, W.C_LIGHTBLUE), "warn": (W.C_BLACK, W.C_AMBER, W.C_AMBER),
          "crit": (W.C_WHITE, W.C_DARKRED, W.C_RED)}
SEV_FG = {"info": W.C_LIGHTBLUE, "warn": W.C_AMBER, "crit": W.C_RED}
SEV_WORD = {"info": "INFO", "warn": "WARN", "crit": "CRIT"}


def banner_height(banner: tuple, cols: int, area_h: int) -> int:
    """Rows the banner takes from a page area of ``area_h`` rows: 0 when there is no room (the page keeps all of it).
    A title is a row of its own; the text wraps over at most three rows (one on a small screen)."""
    if not banner or cols < 20 or area_h < 5:
        return 0
    _sev, title, text, _fl, _more, *_ = banner
    most = max(1, min(3, area_h // 4))
    rows = len(_wrap(text, cols - 2)) if text else 0
    rows = min(rows, most)
    if title and most >= 2:
        rows = min(most, rows + 1)
    return max(1, rows)


def _wrap(text: str, width: int) -> list[str]:
    return textwrap.wrap(sanitize(text), max(1, width), break_long_words=True) or [""]


def draw_banner(canvas: Canvas, banner: tuple, phase: int) -> None:
    """The banner fills ``canvas`` (``banner_height`` rows): bold title, then the wrapped text; ``+N`` right when
    others wait. Flashing alternates the colours between the two phases (never above the 1 Hz of the page)."""
    sev, title, text, flash, more, *_ = banner
    fg, bg, alt = BANNER.get(sev, BANNER["info"])
    if flash and phase % 2:
        fg, bg = alt, W.C_BLACK
    canvas.fill(0, 0, canvas.w, canvas.h, " ", fg, bg, False)
    tag = f" +{more} more" if more else ""
    lines: list[tuple[str, bool]] = []
    one = canvas.h == 1
    if title and not one:
        lines.append((title, True))
    body = f"{title}: {text}" if (title and one and text) else (title if title and one else text)
    avail = canvas.h - len(lines)
    wrapped = _wrap(body, canvas.w - 2) if body else []
    if len(wrapped) > avail:
        wrapped = wrapped[:avail]
        if wrapped:
            wrapped[-1] = wrapped[-1][: max(0, canvas.w - 3)] + canvas.glyphs.ellipsis
    lines += [(ln, one) for ln in wrapped]
    for i, (ln, bold) in enumerate(lines[: canvas.h]):
        room = canvas.w - 2 - (len(tag) if i == 0 else 0)
        canvas.text_ellipsis(1, i, ln, max(1, room), fg, bg, bold)
    if tag:
        canvas.text(max(0, canvas.w - len(tag) - 1), 0, tag, fg, bg, True)


def draw_widget(canvas: Canvas, messages: Sequence[Any], tz: str, time_format: str, limit: int = 20) -> None:
    """The ``messages`` widget: newest first, one entry per row (``HH:MM SEV title: text``); a message whose text does
    not fit continues on the next rows (indented) while there is room."""
    if not messages:
        canvas.text_ellipsis(1, 0, "no messages", canvas.w - 1, W.C_DIM)
        return
    y = 0
    for m in list(messages)[: max(1, limit)]:
        if y >= canvas.h:
            break
        when = W.format_hhmm(m.created, tz, time_format)
        head = f"{when} {SEV_WORD[m.severity]} "
        body = f"{m.title}: {m.text}" if m.title else m.text
        lines = _wrap(body, max(1, canvas.w - len(head) - 1))
        for i, ln in enumerate(lines):
            if y >= canvas.h:
                break
            if i == 0:
                canvas.text(0, y, f"{when} ", W.C_DIM)
                canvas.text(len(when) + 1, y, SEV_WORD[m.severity], SEV_FG[m.severity], W.C_BLACK, True)
            canvas.text_ellipsis(len(head), y, ln, max(1, canvas.w - len(head)), W.C_TEXT)
            y += 1


def picture_line(banner: tuple, fits: Any) -> str:
    """The one line a graphics scene draws for a banner (radar, cameras): ``title  text`` cut with an ellipsis so that
    ``fits(line)`` holds, the ``+N more`` tag always kept at the end."""
    _sev, title, text, _fl, more, *_ = banner
    body = sanitize((f"{title}  " if title else "") + text)
    tag = f"   +{more} more" if more else ""
    if fits(body + tag):
        return body + tag
    lo, hi = 0, len(body)
    while lo < hi:                       # the longest cut that fits
        mid = (lo + hi + 1) // 2
        if fits(body[:mid].rstrip() + "\u2026" + tag):
            lo = mid
        else:
            hi = mid - 1
    return body[:lo].rstrip() + "\u2026" + tag
