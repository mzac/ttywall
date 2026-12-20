"""Text drawing of a game page (#604). Plain ASCII in the field, so the stock Pi console font, the web mirror and
``/view`` all show the same: ``@@`` head, ``oo`` body, ``**`` food (a game cell is two columns wide, so it is
roughly square). The frame is the normal box frame, its title carries the score."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import widgets as W
from ttywall.render.cells import Canvas

CELL_W = 2
MAX_FIELD = (60, 30)  # game cells; a bigger screen gets the field in the middle


def field_size(cols: int, rows: int) -> tuple[int, int] | None:
    """The field (game cells) for a screen of ``cols`` x ``rows``: the area between header and footer, minus the frame.
    None when it is too small to play."""
    from ttywall.core.games.snake import MIN_SIZE

    w, h = (cols - 2) // CELL_W, rows - 2 - 2
    if w < MIN_SIZE[0] or h < MIN_SIZE[1]:
        return None
    return min(w, MAX_FIELD[0]), min(h, MAX_FIELD[1])


def _centre(c: Canvas, y: int, s: str, fg: int, bold: bool = False) -> None:
    if 0 <= y < c.h:
        c.text(max(0, (c.w - len(s)) // 2), y, s[: c.w], fg, bold=bold)


def draw_game(area: Canvas, frame: Any, opts: Mapping[str, Any], cols: int, rows: int) -> None:
    """``frame``: a ``SnakeFrame`` or None (keyboard off, or a preview). ``area``: between the header and the footer."""
    size = field_size(cols, rows)
    if size is None:
        area.text_ellipsis(0, 0, "Snake needs a bigger screen", area.w, W.C_AMBER)
        return
    fw, fh = size
    bw, bh = fw * CELL_W + 2, fh + 2
    ox, oy = max(0, (area.w - bw) // 2), max(0, (area.h - bh) // 2)
    walls = bool(opts.get("walls", True))
    score = frame.score if frame is not None else 0
    best = frame.high if frame is not None else 0
    inner = area.sub(ox, oy, bw, bh).box("single" if walls else "dashed", "SNAKE", f"score {score}  best {best}",
                                         W.C_GREEN, 0, False, title_bold=True)
    if frame is None:
        _centre(inner, inner.h // 2 - 1, "Played with the display's keyboard", W.C_AMBER)
        _centre(inner, inner.h // 2, "(keyboard mode navigate or operate)", W.C_DIM)
        return
    if frame.food is not None:
        fx, fy = frame.food
        inner.text(fx * CELL_W, fy, "**", W.C_RED, bold=True)
    for i, (x, y) in enumerate(reversed(frame.body)):
        head = i == len(frame.body) - 1
        inner.text(x * CELL_W, y, "@@" if head else "oo", W.C_WHITE if head else W.C_LIGHTGREEN, bold=head)
    lines: list[tuple[str, int, bool]] = []
    if frame.state == "ready":
        lines = [("SNAKE", W.C_WHITE, True), ("", 0, False), ("Press Space to start", W.C_LIGHTGREEN, True),
                 (next((t for t in ("arrows or WASD steer, p pauses, Esc leaves", "arrows/WASD steer, p pause, Esc back",
                                                  "WASD steers, Esc back") if len(t) <= inner.w), ""), W.C_DIM, False)]
    elif frame.state == "paused":
        why = {"problem": "a problem needs attention", "message": "a message is showing"}.get(frame.why, "")
        lines = [("PAUSED", W.C_AMBER, True), (why or "Space or p to go on", W.C_DIM, False)]
        if why:
            lines.append(("Space or p to go on", W.C_DIM, False))
    elif frame.state == "over":
        lines = [("YOU WIN" if frame.won else "GAME OVER", W.C_RED if not frame.won else W.C_LIGHTGREEN, True),
                 (f"score {frame.score}" + ("  NEW BEST" if frame.new_high else ""), W.C_WHITE, False),
                 ("Space to play again, Esc to stop", W.C_DIM, False)]
    if lines:
        top = max(0, inner.h // 2 - len(lines) // 2)
        for j, (txt, fg, bold) in enumerate(lines):
            if txt:
                # a blank strip behind the line so the snake does not show through the words
                pad = len(txt) + 2
                inner.fill(max(0, (inner.w - pad) // 2), top + j, min(pad, inner.w), 1, " ")
            _centre(inner, top + j, txt, fg, bold)
