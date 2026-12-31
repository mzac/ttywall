"""Text drawing of a game page (#604). Plain ASCII in the field, so the stock Pi console font, the web mirror and
``/view`` all show the same: ``@@`` head, ``oo`` body, ``**`` food (a game cell is two columns wide, so it is
roughly square). The frame is the normal box frame, its title carries the score."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import widgets as W
from ttywall.render.cells import Canvas

GAMES_OFF = "off"  # what the page is given instead of a frame when the display's ``games`` switch is off
CELL_W = 2
MAX_FIELD = (60, 30)  # game cells; a bigger screen gets the field in the middle


def field_size(cols: int, rows: int, game: str = "snake") -> tuple[int, int] | None:
    """The field (game cells) for a screen of ``cols`` x ``rows``: the area between header and footer, minus the frame.
    None when it is too small to play."""
    if game == "paddle":
        from ttywall.core.games.paddle import MIN_SIZE
    elif game == "maze":
        from ttywall.core.games.maze import MIN_SIZE
    else:
        from ttywall.core.games.snake import MIN_SIZE

    w, h = (cols - 2) // CELL_W, rows - 2 - 2
    if w < MIN_SIZE[0] or h < MIN_SIZE[1]:
        return None
    return min(w, MAX_FIELD[0]), min(h, MAX_FIELD[1])


def _centre(c: Canvas, y: int, s: str, fg: int, bold: bool = False) -> None:
    if 0 <= y < c.h:
        c.text(max(0, (c.w - len(s)) // 2), y, s[: c.w], fg, bold=bold)


WHY = {"problem": "a problem needs attention", "message": "a message is showing"}


def overlay_lines(name: str, frame: Any, width: int) -> list[tuple[str, int, bool]]:
    """The words over the field (start screen, pause, game over) as (text, colour, bold); none while it runs.
    ``width``: cells inside the frame. The text drawing and the pixel drawing say the same."""
    def fit(*texts: str) -> str:
        return next((t for t in texts if len(t) <= width), "")

    if frame.state == "paused":
        why = WHY.get(frame.why, "")
        lines = [("PAUSED", W.C_AMBER, True), (why or "Space or p to go on", W.C_DIM, False)]
        if why:
            lines.append(("Space or p to go on", W.C_DIM, False))
        return lines
    if frame.state == "over":
        again = ("Space to play again, Esc to stop", W.C_DIM, False)
        if name == "paddle":
            two, sc = frame.players == 2, frame.score
            who = ("P1 WINS" if frame.winner == 1 else "P2 WINS") if two else ("YOU WIN" if frame.winner == 1 else "CPU WINS")
            return [(who, W.C_LIGHTGREEN if (two or frame.winner == 1) else W.C_RED, True),
                    (f"{sc[0]} : {sc[1]}" + ("  NEW BEST RALLY" if frame.new_high else ""), W.C_WHITE, False), again]
        best = "  NEW BEST" if frame.new_high else ""
        if name == "maze":
            return [("CAUGHT", W.C_RED, True), (f"score {frame.score}  level {frame.level}" + best, W.C_WHITE, False), again]
        return [("YOU WIN" if frame.won else "GAME OVER", W.C_RED if not frame.won else W.C_LIGHTGREEN, True),
                (f"score {frame.score}" + best, W.C_WHITE, False), again]
    if frame.state != "ready":
        return []
    if name == "paddle":
        title = "PADDLE BALL"
        if frame.players == 2:
            keys = fit("P1 W/S, P2 Up/Down, p pauses, Esc leaves", "P1 W/S  P2 Up/Down  Esc back", "W/S, Esc back")
        else:
            keys = fit("W/S or Up/Down move, p pauses, Esc leaves", "W/S Up/Down, p pause, Esc back", "W/S, Esc back")
    elif name == "maze":
        title = "MAZE CHASE"
        keys = fit("collect all :: then reach [], dodge XX", "all ::, then [], dodge XX", "Esc back")
    else:
        title = "SNAKE"
        keys = fit("arrows or WASD steer, p pauses, Esc leaves", "arrows/WASD steer, p pause, Esc back",
                   "WASD steers, Esc back")
    return [(title, W.C_WHITE, True), ("", 0, False), ("Press Space to start", W.C_LIGHTGREEN, True), (keys, W.C_DIM, False)]


class GamePixels:
    """The inside of a game's frame as a pixel box on a graphics display (``render/gfx/games.py`` draws it in the
    pump's thread; the text above stays what text displays and the mirror get). ``pixel_live``: the pump runs at the
    display's picture rate, not the 10 a second of data boxes."""

    pixel_live = True

    def __init__(self, name: str, frame: Any, size: tuple[int, int]) -> None:
        self.name, self.frame, self.size = name, frame, size  # size: the cells inside the frame

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.games import draw

        lines = overlay_lines(self.name, self.frame, self.size[0])
        if lines and self.name == "maze" and self.frame.state == "ready":  # pictures, not the text version's signs
            lines[-1] = ("collect the gems, take the door, dodge the sentries", W.C_DIM, False)
        return draw(self.name, self.frame, env, w, h, self.size, lines)


def _pixels(inner: Canvas, name: str, frame: Any, env: Any, marks: list) -> None:
    """Leave the inside of the frame blank and list it as a pixel box."""
    from ttywall.render.layout import PixelMark

    inner.fill()
    # the token is all the picture depends on: an equal one is not drawn or sent again
    token = (name, frame, inner.w, inner.h, env.fg, env.bg, env.accent, env.colours)
    marks.append(PixelMark(-1, GamePixels(name, frame, (inner.w, inner.h)), None, env, token,
                           inner.x, inner.y, inner.w, inner.h))


def draw_game(area: Canvas, frame: Any, opts: Mapping[str, Any], cols: int, rows: int, pixels: Any = None,
              marks: list | None = None) -> None:
    """``frame``: a ``SnakeFrame``/``PaddleFrame``/``MazeFrame``, None (keyboard off, or a preview) or ``GAMES_OFF``.
    ``area``: between the header and the footer. ``pixels`` (a ``PixelEnv``): the display draws the field as pixels."""
    if frame == GAMES_OFF:
        _centre(area, max(0, area.h // 2 - 1), "Games are switched off on this display", W.C_AMBER)
        _centre(area, max(0, area.h // 2 - 1) + 1, "(web: Displays, settings, Keyboard)", W.C_DIM)
        return
    paddle = opts.get("name") == "paddle"
    maze = opts.get("name") == "maze"
    size = field_size(cols, rows, "paddle" if paddle else "maze" if maze else "snake")
    if size is None:
        area.text_ellipsis(0, 0, ("Paddle ball" if paddle else "Maze chase" if maze else "Snake") + " needs a bigger screen",
                           area.w, W.C_AMBER)
        return
    if maze:
        _draw_maze(area, frame, opts, size, pixels, marks)
        return
    if paddle:
        _draw_paddle(area, frame, opts, size, pixels, marks)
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
    if pixels is not None and marks is not None:
        _pixels(inner, "snake", frame, pixels, marks)
        return
    if frame.food is not None:
        fx, fy = frame.food
        inner.text(fx * CELL_W, fy, "**", W.C_RED, bold=True)
    for i, (x, y) in enumerate(reversed(frame.body)):
        head = i == len(frame.body) - 1
        inner.text(x * CELL_W, y, "@@" if head else "oo", W.C_WHITE if head else W.C_LIGHTGREEN, bold=head)
    _overlay(inner, overlay_lines("snake", frame, inner.w))


def _overlay(inner: Canvas, lines: list[tuple[str, int, bool]]) -> None:
    top = max(0, inner.h // 2 - len(lines) // 2)
    for j, (txt, fg, bold) in enumerate(lines):
        if txt:
            pad = len(txt) + 2
            inner.fill(max(0, (inner.w - pad) // 2), top + j, min(pad, inner.w), 1, " ")
        _centre(inner, top + j, txt, fg, bold)


def _draw_paddle(area: Canvas, frame: Any, opts: Mapping[str, Any], size: tuple[int, int], pixels: Any = None,
                 marks: list | None = None) -> None:
    """Paddle ball: ``##`` paddles, ``OO`` ball, a dotted net (ASCII only, a game cell is two columns)."""
    fw, fh = size
    bw, bh = fw * CELL_W + 2, fh + 2
    ox, oy = max(0, (area.w - bw) // 2), max(0, (area.h - bh) // 2)
    two = opts.get("players", 1) == 2
    points = int(opts.get("points", 7))
    a, b = ("P1", "P2") if two else ("you", "cpu")
    sc = frame.score if frame is not None else (0, 0)
    sub = f"{a} {sc[0]} : {sc[1]} {b}  first to {points}"
    if frame is not None:
        sub += f"  best rally {frame.high}"
    inner = area.sub(ox, oy, bw, bh).box("single", "PADDLE", sub, W.C_GREEN, 0, False, title_bold=True)
    if frame is None:
        _centre(inner, inner.h // 2 - 1, "Played with the display's keyboard", W.C_AMBER)
        _centre(inner, inner.h // 2, "(keyboard mode navigate or operate)", W.C_DIM)
        return
    if pixels is not None and marks is not None:
        _pixels(inner, "paddle", frame, pixels, marks)
        return
    for y in range(0, fh, 2):
        inner.text((fw // 2) * CELL_W, y, ":", W.C_DIM)
    for y in range(frame.plen):
        inner.text(0, frame.left + y, "##", W.C_LIGHTGREEN, bold=True)
        inner.text((fw - 1) * CELL_W, frame.right + y, "##", W.C_LIGHTBLUE, bold=True)
    bx, by = frame.ball
    inner.text(bx * CELL_W, by, "OO", W.C_WHITE, bold=True)
    _overlay(inner, overlay_lines("paddle", frame, inner.w))


def _draw_maze(area: Canvas, frame: Any, opts: Mapping[str, Any], size: tuple[int, int], pixels: Any = None,
               marks: list | None = None) -> None:
    """Maze chase: ``##`` walls, ``<>`` you, ``XX`` guards, ``::`` crystals, ``[]`` the exit (bold green once open)."""
    # the frame is the maze's outer wall: game cells 1..w-2 of the grid are drawn inside it
    fw, fh = (frame.w - 2, frame.h - 2) if frame is not None else size
    fw, fh = min(fw, size[0]), min(fh, size[1])
    bw, bh = fw * CELL_W + 2, fh + 2
    ox, oy = max(0, (area.w - bw) // 2), max(0, (area.h - bh) // 2)
    if frame is not None:
        sub = f"score {frame.score}  best {frame.high}  lives {frame.lives}  level {frame.level}  left {len(frame.crystals)}"
    else:
        sub = ""
    inner = area.sub(ox, oy, bw, bh).box("single", "MAZE CHASE", sub, W.C_GREEN, 0, False, title_bold=True)
    if frame is None:
        _centre(inner, inner.h // 2 - 1, "Played with the display's keyboard", W.C_AMBER)
        _centre(inner, inner.h // 2, "(keyboard mode navigate or operate)", W.C_DIM)
        return
    if pixels is not None and marks is not None:
        _pixels(inner, "maze", frame, pixels, marks)
        return

    def put(c: tuple[int, int], s: str, fg: int, bold: bool = False) -> None:
        if 1 <= c[0] <= fw and 1 <= c[1] <= fh:
            inner.text((c[0] - 1) * CELL_W, c[1] - 1, s, fg, bold=bold)

    for y, row in enumerate(frame.walls[1:fh + 1], 1):
        for x, ch in enumerate(row[1:fw + 1], 1):
            if ch == "#":
                put((x, y), "##", W.C_BLUE)
    for c in frame.crystals:
        put(c, "::", W.C_AMBER, True)
    put(frame.exit, "[]", W.C_LIGHTGREEN if frame.exit_open else W.C_DIM, frame.exit_open)
    for c in frame.guards:
        put(c, "XX", W.C_RED, True)
    put(frame.player, "<>", W.C_WHITE, True)
    _overlay(inner, overlay_lines("maze", frame, inner.w))
