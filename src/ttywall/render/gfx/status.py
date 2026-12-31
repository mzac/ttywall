"""The status line of a page shown as screensaver (#905), drawn into its picture: the time and "all clear since", or how
many problems are open (17.7: the time stays on screen). A small plate in the middle of the top or bottom edge, so that
the corners of a photo page (its "new" mark, caption and notes) stay free."""
from __future__ import annotations

from PIL import Image, ImageDraw

from ttywall.render.gfx.scene import font

_PLATE, _TEXT, _ALERT = (0, 0, 0), (225, 225, 225), (255, 190, 0)


def _ink(img: Image.Image, rgb: tuple[int, int, int]) -> "int | tuple[int, int, int]":
    """``rgb`` as ``img`` takes it: an indexed picture (the radar) gets the nearest colour of its own palette."""
    if img.mode != "P":
        return rgb
    pal = img.getpalette() or []
    return min(range(len(pal) // 3), key=lambda i: sum((a - b) ** 2 for a, b in zip(pal[3 * i:3 * i + 3], rgb)))


def draw_status(img: Image.Image, text: str, alert: bool, top: bool, shift: int) -> Image.Image:
    """A copy of ``img`` with the line; ``shift`` moves it sideways a little (against burn-in)."""
    out = img.copy()
    w, h = out.size
    size = max(10, min(w, h) // 34)
    face = font(size, True)
    draw = ImageDraw.Draw(out)
    tw = round(draw.textlength(text, font=face))
    pw, ph = min(w, tw + size * 2), round(size * 1.8)
    x = max(0, min(w - pw, (w - pw) // 2 + (shift - 4) * max(1, size // 2)))
    margin = max(3, h // 100)
    y = margin if top else h - ph - margin
    draw.rectangle([x, y, x + pw - 1, y + ph - 1], fill=_ink(out, _PLATE))
    draw.text((x + pw // 2, y + ph // 2), text, font=face, fill=_ink(out, _ALERT if alert else _TEXT), anchor="mm")
    return out
