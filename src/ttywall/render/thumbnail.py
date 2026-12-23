"""Half-block pictures of cameras in text cells (``graphics.thumbnail``, docs/plugins/camera.md "Thumbnails on text
displays", #283): two square pixels per cell, drawn with ``▀`` in the 16 console colours. Only for profiles whose font
has half blocks. The cells carry ``ATTR_PICTURE``, so the web text mirror and ``/view`` can leave the picture out."""
from __future__ import annotations

from typing import Any

from ttywall.render.cells import ATTR_BOLD, ATTR_PICTURE, Canvas
from ttywall.render.term import DARK16_PALETTE

MAX_W, MAX_H = 64, 18          # cells: a thumbnail, not the whole screen (and at most about 10 kB to redraw)
GREY_CHROMA = 70               # less difference between a pixel's strongest and weakest channel: drawn grey


def _palette_image() -> Any:
    from PIL import Image

    img = Image.new("P", (1, 1))
    rgb = [int(c[i:i + 2], 16) for c in DARK16_PALETTE for i in (0, 2, 4)]
    img.putpalette(rgb + rgb[:3] * 240)
    return img


def _indices(img: Any) -> bytes:
    """One console colour per pixel. Nearest RGB alone paints a grey road purple and green, so only a clearly
    coloured pixel gets a colour; the rest goes by brightness to black, dark grey, grey or white."""
    from PIL import Image, ImageChops

    r, g, b = img.split()
    chroma = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b),
                                 ImageChops.darker(ImageChops.darker(r, g), b))
    grey = img.convert("L").point([0 if v < 48 else 8 if v < 134 else 7 if v < 215 else 15 for v in range(256)])
    colour = img.quantize(palette=_palette_image(), dither=Image.Dither.NONE)
    colour = Image.frombytes("L", img.size, colour.tobytes())
    return Image.composite(colour, grey, chroma.point([255 if v >= GREY_CHROMA else 0 for v in range(256)])).tobytes()


def cells(frame: Any, w: int, h: int, fit: str, rotate: int, crop: Any) -> list[tuple[str, int, int]]:
    """``w * h`` cells (char, fg, bg) of a ``CameraFrame``, cached on the frame. The console has 8 background
    colours only, so the brighter of a cell's two pixels is the foreground (``▀`` or ``▄``)."""
    key = (w, h, fit, rotate, crop)
    out = frame.thumbs.get(key)
    if out is not None:
        return out
    from ttywall.render.gfx.camview import fit_image, prepare

    img = fit_image(prepare(frame.image, rotate, crop), w, 2 * h, fit)
    px = _indices(img)
    out = []
    for y in range(h):
        for x in range(w):
            top, bot = (i if i < 16 else 0 for i in (px[2 * y * w + x], px[(2 * y + 1) * w + x]))
            if top == bot:
                out.append((" ", 7, top) if top < 8 else ("█", top, 0))
            elif bot > top:
                out.append(("▄", bot, top & 7))
            else:
                out.append(("▀", top, bot & 7))
    frame.thumbs[key] = out
    return out


def draw(area: Canvas, frame: Any, *, fit: str = "fit", rotate: int = 0, crop: Any = None) -> None:
    """The picture centred in ``area``, at most ``MAX_W`` x ``MAX_H`` cells, 16:9 where there is room."""
    w, h = min(area.w, MAX_W), min(area.h, MAX_H)
    w, h = min(w, h * 32 // 9), min(h, max(1, w * 9 // 32))
    if w < 4 or h < 2:
        return
    x0, y0 = (area.w - w) // 2, (area.h - h) // 2
    for i, (ch, fg, bg) in enumerate(cells(frame, w, h, fit, rotate, crop)):
        area.put_picture(x0 + i % w, y0 + i // w, ch, fg, bg)
