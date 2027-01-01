"""The text widgets of a board of kind counter (#818): ``numbers`` (ready and preparing, the newest ready number in
block digits when there is room) and ``specials`` (today's specials and the opening hours)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREEN, C_GREY, C_WHITE, draw_big, notice
from ttywall.render import countermodel as M

_BOARD = {"type": "string", "title": "Board", "description": "Id of the counter (default: the first one)"}


def _numbers(canvas: Canvas, y: int, label: str, values: tuple[str, ...], fg: int) -> None:
    head = f"{label}: "
    canvas.text_ellipsis(0, y, head, canvas.w, C_GREY)
    room = canvas.w - len(head)
    shown = list(values)
    while shown and len("  ".join(shown)) + (6 if len(shown) < len(values) else 0) > room:
        shown.pop()
    text = "  ".join(shown) or "-"
    if len(shown) < len(values):
        text += f"  +{len(values) - len(shown)}"
    canvas.text_ellipsis(len(head), y, text, max(0, room), fg, bold=True)


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False,
                                      "properties": {"board": _BOARD}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.board = str((options or {}).get("board") or "")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        row = M.board_row(view.facts, self.board)
        if row is None:
            notice(canvas, view, "no counter")
            return
        self.draw(M.counter_of(row, view.now), canvas)

    def draw(self, m: M.Counter, canvas: Canvas) -> None:
        raise NotImplementedError


class NumbersWidget(_Widget):
    size_hints = SizeHints((40, 4), (80, 16), None, "both")

    def draw(self, m: M.Counter, canvas: Canvas) -> None:
        ready = tuple(m.show(n) for n in m.ready)
        preparing = tuple(m.show(n) for n in m.preparing)
        y = 0
        if canvas.h >= 12 and ready:
            canvas.text_ellipsis(0, y, "JUST READY" if m.just else "READY", canvas.w, C_GREEN, bold=True)
            colour = C_GREEN if m.just else C_WHITE
            big = draw_big(canvas, 0, y + 1, ready[0], colour, canvas.w, min(8, canvas.h - 5))
            if not big:
                canvas.text_ellipsis(0, y + 1, ready[0], canvas.w, colour, bold=True)
            y += 2 + (big[1] if big else 1)
            _numbers(canvas, y, "Also ready", ready[1:], C_WHITE)
        else:
            _numbers(canvas, y, "Ready", ready, C_GREEN)
        _numbers(canvas, y + 1, "Preparing", preparing, C_WHITE)


class SpecialsWidget(_Widget):
    size_hints = SizeHints((40, 4), (80, 10), None, "both")

    def draw(self, m: M.Counter, canvas: Canvas) -> None:
        opening = "  ·  ".join(t for t in (m.status.capitalize(), m.hours, *m.notes) if t)
        room = canvas.h - (1 if opening else 0)          # the hours keep the last line
        shown = m.specials[:max(0, room - 1)]
        head = "Today's specials" if m.specials else "No specials today"
        if len(shown) < len(m.specials):
            head += f" ({len(shown)} of {len(m.specials)})"
        canvas.text_ellipsis(0, 0, head, canvas.w, C_GREY, bold=bool(m.specials))
        for y, (name, note, price) in enumerate(shown, 1):
            price = price[:canvas.w // 2]                # a sentence as the price leaves room for the name
            width = canvas.w - len(price) - 1 if price else canvas.w
            used = min(len(name), max(0, width))
            canvas.text_ellipsis(0, y, name, width, C_WHITE)
            if note and width - used > 6:
                canvas.text_ellipsis(used + 2, y, note, width - used - 2, C_DIM)
            if price:
                canvas.text_ellipsis(max(0, canvas.w - len(price)), y, price, len(price), C_WHITE, bold=True)
        if opening and canvas.h > 1:
            canvas.text_ellipsis(0, min(canvas.h - 1, len(m.specials) + 2), opening, canvas.w, C_GREY)
