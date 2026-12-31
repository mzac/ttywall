"""The field of a game page as pixels (#604): original art drawn with Pillow from the same frame the text version
draws. Runs in the gfx worker thread. A game cell is two text cells wide, one high, as in text, so the rules and the
field are the same. Everything is flat and aligned to the cells: a step changes a few cells, and only those tiles are
sent. The maze's walls (which do not change within a level) are drawn once and kept."""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Sequence

from PIL import Image, ImageDraw

from ttywall.render.gfx.clockface import mix
from ttywall.render.gfx.scene import font

RGB = tuple[int, int, int]


def _colours(env: Any) -> dict[str, RGB]:
    fg, bg = env.fg, env.bg
    return {"fg": fg, "bg": bg, "accent": env.accent, "good": env.role("state_ok", (0, 190, 90)),
            "warn": env.role("state_warn", (235, 190, 40)), "bad": env.role("state_crit", (230, 70, 60)),
            "dim": mix(bg, fg, 0.3)}


class _Cells:
    """Game cell (x, y) -> pixels of a picture whose frame holds ``cells`` text cells."""

    def __init__(self, w: int, h: int, cells: tuple[int, int]) -> None:
        self.cw, self.ch = 2 * w / max(1, cells[0]), h / max(1, cells[1])
        self.u = max(1.0, min(self.cw, self.ch))

    def box(self, x: int, y: int, inset: float = 0.0) -> list[float]:
        m = inset * self.u
        # whole pixels, so shapes that share an edge meet without a notch
        return [round(x * self.cw + m), round(y * self.ch + m), round((x + 1) * self.cw - m) - 1, round((y + 1) * self.ch - m) - 1]

    def mid(self, x: int, y: int) -> tuple[float, float]:
        return (x + 0.5) * self.cw, (y + 0.5) * self.ch


def _diamond(d: ImageDraw.ImageDraw, c: _Cells, x: int, y: int, r: float, fill: RGB, shine: RGB) -> None:
    cx, cy = c.mid(x, y)
    r *= c.u
    d.polygon([(cx, cy - r), (cx + r * 0.8, cy), (cx, cy + r), (cx - r * 0.8, cy)], fill=fill)
    d.polygon([(cx, cy - r), (cx, cy), (cx - r * 0.8, cy)], fill=shine)


def _snake(d: ImageDraw.ImageDraw, c: _Cells, f: Any, col: dict[str, RGB]) -> None:
    if f.food is not None:                                   # a berry with a leaf
        x, y = f.food
        cx, cy = c.mid(x, y)
        r = c.u * 0.34
        d.ellipse([cx - r, cy - r + c.u * 0.06, cx + r, cy + r + c.u * 0.06], fill=col["bad"])
        d.polygon([(cx, cy - r), (cx + r, cy - r - c.u * 0.14), (cx + r * 0.5, cy - r + c.u * 0.1)], fill=col["good"])
    body = list(f.body)
    light, dark = col["good"], mix(col["good"], col["bg"], 0.3)
    for i in range(len(body) - 1, -1, -1):
        x, y = body[i]
        fill = mix(col["good"], col["fg"], 0.45) if i == 0 else (light if i % 2 else dark)
        d.rounded_rectangle(c.box(x, y, 0.06), radius=c.u * 0.3, fill=fill)
        if i:                                                # joined to the segment ahead (not across a wrapped edge)
            px, py = body[i - 1]
            if abs(px - x) + abs(py - y) == 1:
                (ax, ay), (bx, by) = c.mid(x, y), c.mid(px, py)
                half = c.u * 0.28
                d.rectangle([min(ax, bx) - (half if px == x else 0), min(ay, by) - (half if py == y else 0),
                             max(ax, bx) + (half if px == x else 0), max(ay, by) + (half if py == y else 0)], fill=fill)
    hx, hy = body[0]
    nx, ny = body[1] if len(body) > 1 else (hx - 1, hy)
    dx, dy = hx - nx, hy - ny
    if abs(dx) + abs(dy) != 1:                               # came through an edge
        dx, dy = (-1 if dx > 0 else 1 if dx < 0 else 0), (-1 if dy > 0 else 1 if dy < 0 else 0)
    cx, cy = c.mid(hx, hy)
    for side in (-1, 1):                                     # two eyes, looking ahead
        ex, ey = cx + (dx * 0.14 - dy * side * 0.2) * c.u, cy + (dy * 0.14 + dx * side * 0.2) * c.u
        r = max(1.0, c.u * 0.11)
        d.ellipse([ex - r, ey - r, ex + r, ey + r], fill=col["bg"])


def _paddle(d: ImageDraw.ImageDraw, c: _Cells, f: Any, col: dict[str, RGB]) -> None:
    net = mix(col["bg"], col["fg"], 0.25)
    mid = f.w // 2
    for y in range(0, f.h, 2):
        cx, cy = c.mid(mid, y)
        d.rectangle([cx - c.u * 0.08, cy - c.ch * 0.3, cx + c.u * 0.08, cy + c.ch * 0.3], fill=net)
    for x, top, fill, edge in ((0, f.left, col["good"], 1), (f.w - 1, f.right, col["accent"], 0)):
        x0, y0, _x1, _y1 = c.box(x, top)
        x1, y1 = c.box(x, top + f.plen - 1)[2:]
        d.rounded_rectangle([x0 + 1, y0 + 1, x1 - 1, y1 - 1], radius=c.u * 0.35, fill=fill)
        sx = x1 - c.cw * 0.3 if edge else x0 + c.cw * 0.3    # a bright strip on the side that hits
        d.line([(sx, y0 + c.u * 0.35), (sx, y1 - c.u * 0.35)], fill=mix(fill, col["fg"], 0.6), width=max(1, int(c.u * 0.12)))
    cx, cy = c.mid(*f.ball)
    r = c.u * 0.45
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col["fg"])
    d.ellipse([cx - r * 0.55, cy - r * 0.55, cx - r * 0.05, cy - r * 0.05], fill=mix(col["fg"], col["accent"], 0.5))


@lru_cache(maxsize=8)
def _maze_walls(rows: tuple[str, ...], fw: int, fh: int, w: int, h: int, cells: tuple[int, int], wall: RGB, edge: RGB,
                bg: RGB) -> Image.Image:
    """The walls of one level as rounded blocks, joined to their neighbours. Read-only for the caller."""
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    c = _Cells(w, h, cells)

    def solid(x: int, y: int) -> bool:
        return 1 <= x <= fw and 1 <= y <= fh and rows[y][x] == "#"

    for grow, fill in ((0.08, edge), (0.2, wall)):
        for y in range(1, fh + 1):
            for x in range(1, fw + 1):
                if not solid(x, y):
                    continue
                x0, y0, x1, y1 = c.box(x - 1, y - 1, grow)
                d.rounded_rectangle([x0, y0, x1, y1], radius=int(c.u * 0.25), fill=fill)
                if solid(x + 1, y):                          # a bridge to the block at the right, the same height
                    nx0, _ny0, nx1, _ny1 = c.box(x, y - 1, grow)
                    d.rectangle([(x0 + x1) // 2, y0, (nx0 + nx1) // 2, y1], fill=fill)
                if solid(x, y + 1):                          # ... and to the one below, the same width
                    _nx0, ny0, _nx1, ny1 = c.box(x - 1, y, grow)
                    d.rectangle([x0, (y0 + y1) // 2, x1, (ny0 + ny1) // 2], fill=fill)
    return img


def _maze(img: Image.Image, f: Any, col: dict[str, RGB], cells: tuple[int, int]) -> Image.Image:
    fw, fh = min(f.w - 2, cells[0] // 2), min(f.h - 2, cells[1])
    bg = col["bg"]
    img = _maze_walls(f.walls, fw, fh, *img.size, cells, mix(bg, col["accent"], 0.35), mix(bg, col["accent"], 0.75), bg).copy()
    d = ImageDraw.Draw(img)
    c = _Cells(*img.size, cells)

    def inside(p: tuple[int, int]) -> bool:
        return 1 <= p[0] <= fw and 1 <= p[1] <= fh

    if inside(f.exit):                                       # a door: shut (dim) until the last gem is taken
        x, y = f.exit[0] - 1, f.exit[1] - 1
        x0, y0, x1, y1 = c.box(x, y, 0.08)
        frame = col["good"] if f.exit_open else col["dim"]
        d.rounded_rectangle([x0, y0, x1, y1], radius=c.u * 0.3, outline=frame, width=max(2, int(c.u * 0.14)))
        cx, _cy = c.mid(x, y)
        if f.exit_open:
            d.rectangle([cx - c.cw * 0.18, y0 + c.u * 0.25, cx + c.cw * 0.18, y1], fill=col["good"])
        else:
            d.line([(cx, y0), (cx, y1)], fill=frame, width=max(1, int(c.u * 0.1)))
    for p in f.crystals:
        if inside(p):
            _diamond(d, c, p[0] - 1, p[1] - 1, 0.36, col["warn"], mix(col["warn"], col["fg"], 0.6))
    for p in f.guards:                                       # a sentry: a square drone with one visor slit and an aerial
        if inside(p):
            cx, cy = c.mid(p[0] - 1, p[1] - 1)
            r = c.u * 0.38
            d.line([(cx, cy - r - c.u * 0.1), (cx, cy - r)], fill=col["bad"], width=max(1, int(c.u * 0.1)))
            d.rectangle([cx - r, cy - r + c.u * 0.04, cx + r, cy + r], fill=col["bad"])
            d.rectangle([cx - r * 0.7, cy - r * 0.2, cx + r * 0.7, cy + r * 0.2], fill=col["bg"])
            d.rectangle([cx - r * 0.2, cy - r * 0.15, cx + r * 0.2, cy + r * 0.15], fill=col["warn"])
    if inside(f.player):                                     # you: a lamp with a ring
        cx, cy = c.mid(f.player[0] - 1, f.player[1] - 1)
        r = c.u * 0.44
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=col["fg"], width=max(1, int(c.u * 0.12)))
        d.ellipse([cx - r * 0.45, cy - r * 0.45, cx + r * 0.45, cy + r * 0.45], fill=col["fg"])
    return img


def _words(d: ImageDraw.ImageDraw, w: int, h: int, cells: tuple[int, int], lines: Sequence[tuple[str, int, bool]],
           col: dict[str, RGB]) -> None:
    """The start screen, the pause and the end, on a panel in the middle. ``lines``: (text, console colour, bold)."""
    tint = {9: col["bad"], 1: col["bad"], 10: col["good"], 2: col["good"], 3: col["warn"], 11: col["warn"],
            15: col["fg"], 8: mix(col["bg"], col["fg"], 0.7)}
    ch = h / max(1, cells[1])
    size = max(8, int(ch * 1.1))
    widest = max((font(size, b).getlength(t) for t, _c, b in lines if t), default=0.0)
    if widest > w * 0.92:
        size = max(8, int(size * w * 0.92 / widest))
    if size * (1.45 * len(lines) + 1) > h:                   # a low field: no blank line, tighter, all of it inside
        lines = [ln for ln in lines if ln[0]]
        size = max(6, min(size, int(h / (1.2 * len(lines) + 1))))
    step = min(size * 1.45, (h - size) / max(1, len(lines)))
    widest = max((font(size, b).getlength(t) for t, _c, b in lines if t), default=0.0)
    pw, ph = min(w, widest + 3 * size), min(h, step * len(lines) + size)
    x0, y0 = (w - pw) / 2, (h - ph) / 2
    d.rounded_rectangle([x0, y0, x0 + pw - 1, y0 + ph - 1], radius=size * 0.6, fill=mix(col["bg"], col["fg"], 0.08),
                        outline=col["dim"])
    for i, (text, colour, bold) in enumerate(lines):
        if text:
            d.text((w / 2, y0 + size * 0.5 + step * (i + 0.5)), text, font=font(size, bold), anchor="mm",
                   fill=tint.get(colour, col["fg"]))


def draw(name: str, frame: Any, env: Any, w: int, h: int, cells: tuple[int, int],
         lines: Sequence[tuple[str, int, bool]] = ()) -> Image.Image:
    """The picture inside a game's frame: ``w`` x ``h`` pixels for ``cells`` text cells."""
    col = _colours(env)
    img = Image.new("RGB", (max(1, w), max(1, h)), col["bg"])
    if name == "maze":
        img = _maze(img, frame, col, cells)
    else:
        (_snake if name == "snake" else _paddle)(ImageDraw.Draw(img), _Cells(w, h, cells), frame, col)
    if lines:
        _words(ImageDraw.Draw(img), w, h, cells, lines, col)
    return img
