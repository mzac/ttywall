"""QR code pictures for pixel boxes (#367): the ``qr`` box on a graphics display. Every module is a square of whole
pixels, as large as the box allows (the text ``scale`` does not apply here), with a quiet zone of 4 modules (2 when
the box is small) and the caption under the code when there is room. Pillow only, no I/O; runs in the gfx worker
thread via ``QrPixels.render_pixels``. Any box size from 1x1 up draws something: a box too small for one pixel per
module says so in the picture."""
from __future__ import annotations

from PIL import Image, ImageDraw

from ttywall.render.gfx.clockface import font

LIGHT, DARK = (255, 255, 255), (0, 0, 0)   # full contrast scans best
BG = (0, 0, 0)                              # the box around the code
CAPTION = (200, 200, 200)
CAPTION_PX = 16                             # font size of the caption line


def _fit_text(text: str, w: int, size: int) -> str:
    f = font(size)
    if f.getlength(text) <= w:
        return text
    while text and f.getlength(text + "...") > w:
        text = text[:-1]
    return text + "..." if text else ""


def layout(size: int, w: int, h: int, caption: bool) -> tuple[int, int, int] | None:
    """``(pixels per module, quiet zone in modules, caption height in px)`` of the largest code that fits a
    ``w`` x ``h`` picture, or None. The code is preferred over the caption."""
    cap = CAPTION_PX + 6 if caption else 0
    for c in ((cap, 0) if cap else (0,)):
        for quiet in (4, 2):
            m = min(w, h - c) // (size + 2 * quiet)
            if m >= 1:
                return m, quiet, c
    return None


def draw(w: int, h: int, modules: tuple[tuple[bool, ...], ...], caption: str, invert: bool) -> Image.Image:
    img = Image.new("RGB", (max(1, w), max(1, h)), BG)
    d = ImageDraw.Draw(img)
    size = len(modules)
    fit = layout(size, w, h, bool(caption))
    if fit is None:
        d.text((w // 2, h // 2), _fit_text("qr: box too small", w, 11), font=font(11), fill=(235, 180, 60), anchor="mm")
        return img
    m, quiet, cap_h = fit
    light, dark = (DARK, LIGHT) if invert else (LIGHT, DARK)
    n = size + 2 * quiet
    code = Image.new("RGB", (n, n), light)
    px = code.load()
    for y, row in enumerate(modules):
        for x, on in enumerate(row):
            if on:
                px[x + quiet, y + quiet] = dark
    code = code.resize((n * m, n * m), Image.Resampling.NEAREST)
    x0, y0 = (w - n * m) // 2, max(0, (h - n * m - cap_h) // 2)
    img.paste(code, (x0, y0))
    if cap_h:
        d.text((w // 2, y0 + n * m + 4), _fit_text(caption, w, CAPTION_PX), font=font(CAPTION_PX), fill=CAPTION,
               anchor="mt")
    return img
