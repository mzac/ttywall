"""The photo page (scene ``photos``, #905, docs/photos.md): one photo whole or filling the screen, two photos side by
side (stacked on an upright screen), a photo beside a panel with the clock, the date and the weather, or several at
once: a collage, polaroid prints on a dark table, or a large photo with a strip of small ones. The pictures
come from the ``PhotoHub`` (memory only); this scene keeps nothing but the composed pictures it shows.

Sizes are those of the approved drawings at 1920 x 1080 and scale with ``u`` = short side / 1080. At night (two times
of day) the picture is dimmed here, the panel's text in its own quiet colours. For 16 bit framebuffers the blurred and
flat areas are dithered with a fixed 4 x 4 pattern, which hides the bands and compresses well (docs/photos.md)."""
from __future__ import annotations

import functools
import random
from datetime import datetime
from typing import Any, Hashable, Mapping
from zoneinfo import ZoneInfo

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

from ttywall.core.photos import CROP_MAX, is_panorama, lost_by_filling
from ttywall.core.photowall import GAP
from ttywall.core.state import SourceState
from ttywall.plugins._weather import daylight
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.pagekit import PageScene
from ttywall.render.gfx.scene import font
from ttywall.render.gfx.weatherdata import Metric, condition_of, night_kind

RGB = tuple[int, int, int]
Rect = tuple[int, int, int, int]

SMALL = 1000                        # a photo under this on its long side is enlarged at most GROW times
GROW = 1.5
#: mat: (the mat, the frame line, the cut edge of the card)
MATS: dict[str, tuple[RGB, RGB, RGB]] = {
    "mat": ((232, 228, 220), (176, 168, 154), (250, 249, 246)),
    "mat-dark": ((30, 31, 34), (92, 88, 80), (58, 58, 60)),
}
PANEL_SIDE = 0.25                   # frame: the panel's share of a wide screen; below the photo it is 300u high
NIGHT = (0.32, 0.27, 0.20)          # red, green, blue of the picture at night
INK, SOFT = (244, 243, 240), (206, 205, 202)
NIGHT_SYMBOL = (0.5, 0.42, 0.31)    # the weather symbol is dimmed less than the photo
NIGHT_INK, NIGHT_SOFT = (150, 128, 98), (112, 95, 72)
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_BAYER = (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)


# ---------------------------------------------------------------- pieces
def _unit(w: int, h: int) -> float:
    return min(w, h) / 1080


def _cover(img: Image.Image, w: int, h: int, top: float = 0.15) -> Image.Image:
    """Exactly w x h, filled: the overflow is cut, from the middle left to right; from top to bottom a wide photo
    loses a little more at the bottom and an upright one much more (faces, ears and gables are at the top). The part is
    cut out while it is scaled, so a very long strip costs no memory."""
    w, h = max(1, w), max(1, h)
    iw, ih = img.size
    s = max(w / iw, h / ih)
    cw, ch = min(iw, w / s), min(ih, h / s)
    x, y = (iw - cw) / 2, (ih - ch) * (top if ih > iw else 0.42)
    return img.resize((w, h), Image.Resampling.BICUBIC, box=(x, y, min(iw, x + cw), min(ih, y + ch)), reducing_gap=2.0)


def _grow(img: Image.Image) -> float:
    return GROW if max(img.size) < SMALL else float("inf")


def fills(img: Image.Image, w: int, h: int) -> bool:
    """May the photo fill a place of w x h: little enough is cut away, it is no panorama and it is not a small one
    that would be blown up."""
    iw, ih = img.size
    return (not is_panorama(iw, ih) and lost_by_filling(iw, ih, w, h) <= CROP_MAX
            and max(w / iw, h / ih) <= _grow(img))


def _inside(img: Image.Image, w: int, h: int) -> Image.Image:
    """The whole photo, as large as w x h allows."""
    k = min(w / img.size[0], h / img.size[1], _grow(img))
    size = (max(1, round(img.size[0] * k)), max(1, round(img.size[1] * k)))
    return img if img.size == size else img.resize(size, Image.Resampling.BICUBIC, reducing_gap=2.0)


def _blurred(img: Image.Image, w: int, h: int, light: float = 0.5, colour: float = 1.0,
             radius: float = 0.055) -> Image.Image:
    """The photo filling w x h, blurred and darkened (worked on at an eighth of the size)."""
    small = _cover(img, max(8, w // 8), max(8, h // 8))
    r = max(w, h) * radius / 8
    pad = round(r * 3)
    big = small.resize((small.width + 2 * pad, small.height + 2 * pad))       # the edges go on instead of darkening
    big.paste(small, (pad, pad))
    big = big.filter(ImageFilter.GaussianBlur(r)).crop((pad, pad, pad + small.width, pad + small.height))
    big = big.resize((w, h), Image.Resampling.BICUBIC)
    if colour != 1.0:
        big = ImageEnhance.Color(big).enhance(colour)
    return big.point(lambda v: round(v * light))


def _shadow(base: Image.Image, x: int, y: int, w: int, h: int, blur: float, dy: float, alpha: float) -> None:
    pad = max(1, round(blur * 3))
    mask = Image.new("L", (w + 2 * pad, h + 2 * pad), 0)
    mask.paste(255, (pad, pad, pad + w, pad + h))
    mask = mask.filter(ImageFilter.GaussianBlur(blur)).point(lambda v: round(v * alpha))
    base.paste((0, 0, 0), (x - pad, y - pad + round(dy)), mask)


def _mounted(out: Image.Image, photo: Image.Image, x: int, y: int, mat: str, u: float, gap: float = 26) -> None:
    """A photo on a mat: a thin frame line around it and the lighter cut edge of the card."""
    _bg, line, core = MATS[mat]
    d = ImageDraw.Draw(out)
    g, b, one = round(gap * u), round(5 * u), max(1, round(u))
    right, bottom = x + photo.width + b - 1, y + photo.height + b - 1
    d.rectangle([x - g - b, y - g - b, right + g, bottom + g], outline=line, width=max(1, round(1.5 * u)))
    d.rectangle([x - b, y - b, right, bottom], fill=core)
    d.line([x - b, y - b, right, y - b], fill=line, width=one)
    d.line([x - b, y - b, x - b, bottom], fill=line, width=one)
    out.paste(photo, (x, y))


def _whole(img: Image.Image, w: int, h: int, background: str) -> tuple[Image.Image, Rect]:
    u = _unit(w, h)
    if background in MATS:
        m = round(104 * u)
        p = _inside(img, max(1, w - 2 * m), max(1, h - 2 * m - round(16 * u)))
        x, y = (w - p.width) // 2, round((h - p.height) / 2 - 8 * u)
        out = Image.new("RGB", (w, h), MATS[background][0])
        _mounted(out, p, x, y, background, u)
    else:
        p = _inside(img, w, h)
        x, y = (w - p.width) // 2, (h - p.height) // 2
        if background == "blur" and (x > 1 or y > 1):
            out = _blurred(img, w, h)
            _shadow(out, x, y, p.width, p.height, 34 * u, 0, 0.55)
        else:
            out = Image.new("RGB", (w, h), (0, 0, 0))
        out.paste(p, (x, y))
    return out, (x, y, p.width, p.height)


def _pair(a: Image.Image, b: Image.Image, w: int, h: int, background: str,
          whole: bool = False) -> tuple[Image.Image, list[Rect]]:
    """Two photos side by side, stacked on an upright screen. Each fills its half when neither loses more than
    ``CROP_MAX``; else both are whole, side by side in the same height (stacked: the same width)."""
    u, up = _unit(w, h), h > w
    g = max(1, round(8 * u))
    sw, sh = (w, (h - g) // 2) if up else ((w - g) // 2, h)
    if not whole and fills(a, sw, sh) and fills(b, sw, sh):
        out = Image.new("RGB", (w, h), (0, 0, 0))
        second = (0, h - sh) if up else (w - sw, 0)
        out.paste(_cover(a, sw, sh), (0, 0))
        out.paste(_cover(b, sw, sh), second)
        return out, [(0, 0, sw, sh), (*second, sw, sh)]
    m = (104 if background in MATS else 60) * u
    gap = 60 * u
    ra, rb = a.width / a.height, b.width / b.height
    if up:
        pw = min(w - 2 * m, (h - 2 * m - gap) / (1 / ra + 1 / rb),
                 a.width * _grow(a), b.width * _grow(b))
        sizes = [(pw, pw / ra), (pw, pw / rb)]
        y = (h - pw / ra - pw / rb - gap) / 2
        places = [((w - pw) / 2, y), ((w - pw) / 2, y + pw / ra + gap)]
    else:
        ph = min(h - 2 * m, (w - 2 * m - gap) / (ra + rb), a.height * _grow(a), b.height * _grow(b))
        sizes = [(ph * ra, ph), (ph * rb, ph)]
        x = (w - ph * ra - ph * rb - gap) / 2
        places = [(x, (h - ph) / 2), (x + ph * ra + gap, (h - ph) / 2)]
    if background == "blur":
        ramp = Image.linear_gradient("L")
        if not up:
            ramp = ramp.rotate(90)                          # dark at the left: the first photo's blur is there
        out = Image.composite(_blurred(b, w, h, 0.42), _blurred(a, w, h, 0.42), ramp.resize((w, h)))
    else:
        out = Image.new("RGB", (w, h), MATS[background][0] if background in MATS else (0, 0, 0))
    rects: list[Rect] = []
    for img, (pw, ph), (x, y) in zip((a, b), sizes, places):
        p = _cover(img, round(pw), round(ph))
        px, py = round(x), round(y)
        if background in MATS:
            _mounted(out, p, px, py, background, u, 20)
        else:
            if background == "blur":
                _shadow(out, px, py, p.width, p.height, 26 * u, 10 * u, 0.6)
            out.paste(p, (px, py))
        rects.append((px, py, p.width, p.height))
    return out, rects


def compose(img: Image.Image, w: int, h: int, layout: str = "auto", background: str = "blur",
            partner: Image.Image | None = None, rects: list[Rect] | None = None) -> Image.Image:
    """The picture of w x h for one photo (or a pair). ``rects`` receives where the photos are (the rest is
    background)."""
    if partner is not None:
        out, found = _pair(img, partner, w, h, background, layout == "fit")
    elif layout in ("auto", "fill") and fills(img, w, h):
        out, found = _cover(img, w, h), [(0, 0, w, h)]
    else:
        out, rect = _whole(img, w, h, background)
        found = [rect]
    if rects is not None:
        rects[:] = found
    return out


def frame_areas(w: int, h: int) -> tuple[Rect, Rect]:
    """Layout ``frame``: (where the photo goes, the panel)."""
    if w >= h:
        pw = round(w * PANEL_SIDE)
        return (0, 0, w - pw, h), (w - pw, 0, pw, h)
    ph = min(round(300 * _unit(w, h)), h // 2)
    return (0, 0, w, h - ph), (0, h - ph, w, ph)


def compose_frame(img: Image.Image, w: int, h: int, background: str = "blur",
                  rects: list[Rect] | None = None, whole: bool = False) -> Image.Image:
    """The photo and, beside or below it, a panel cut from the photo's own blur (without its text)."""
    u = _unit(w, h)
    (ax, ay, aw, ah), panel = frame_areas(w, h)
    out = _blurred(img, w, h, 0.30, 0.9, 0.07)
    if background != "blur":
        ImageDraw.Draw(out).rectangle([ax, ay, ax + aw - 1, ay + ah - 1],
                                      fill=MATS[background][0] if background in MATS else (0, 0, 0))
    p = _cover(img, aw, ah) if not whole and fills(img, aw, ah) else _inside(img, aw, ah)
    x, y = ax + (aw - p.width) // 2, ay + (ah - p.height) // 2
    if background == "blur" and p.size != (aw, ah):
        under = out.crop(panel[0:2] + (panel[0] + panel[2], panel[1] + panel[3]))
        _shadow(out, x, y, p.width, p.height, 40 * u, 0, 0.5)
        out.paste(under, panel[0:2])
    out.paste(p, (x, y))
    if rects is not None:
        rects[:] = [(x, y, p.width, p.height)]
    return out


# ---------------------------------------------------------------- walls: several photos at once
WALL_BG: RGB = (10, 12, 16)
PAPER: RGB = (240, 238, 232)
PRINT = (474, 107 / 88, 79 / 88, 6.5 / 88)          # width at u = 1; height, picture and top margin per width
# centre x, centre y, turn in degrees; neighbours overlap by paper only, the later one lies on top
_WIDE = ((306, 466, 3.6), (1178, 474, 2.2), (742, 612, -2.4), (1614, 606, -3.4))
_TALL = ((292, 634, 3.6), (788, 668, 2.2), (296, 1276, -2.4), (784, 1310, -3.4))
STRIP_LIGHT = 0.80


def compose_collage(tiles: list[tuple[Image.Image, tuple]], w: int, h: int,
                    rects: list[Rect] | None = None, full: int = 0) -> Image.Image:
    """Photos at their places (fractions of the screen), edge to edge with a narrow gap. One that would lose too much
    in its place is whole there, on its own blur. ``full``: the height of the screen when a key bar takes some of it,
    so that the bar does not turn a filled tile into a whole photo."""
    out = Image.new("RGB", (w, h), WALL_BG)
    found: list[Rect] = []
    for img, (fx, fy, fw, fh) in tiles:
        x, y = round(fx * w), round(fy * h)
        tw, th = max(1, round((fx + fw) * w) - x), max(1, round((fy + fh) * h) - y)
        if lost_by_filling(*img.size, fw * w, fh * (full or h)) <= CROP_MAX + 0.01:          # the places were rounded to pixels
            out.paste(_cover(img, tw, th), (x, y))
            found.append((x, y, tw, th))
        else:
            place, (ix, iy, iw, ih) = _whole(img, tw, th, "blur")
            out.paste(place, (x, y))
            found.append((x + ix, y + iy, iw, ih))
    if rects is not None:
        rects[:] = found
    return out


def filmstrip_areas(w: int, h: int) -> tuple[Rect, list[Rect]]:
    """(the large photo, the five small places): 3:2 ones at the right of a wide screen, 2:3 ones below on an upright
    one."""
    g = max(1, round(GAP * _unit(w, h)))
    if w >= h:
        th = (h - 4 * g) / 5
        tw = round(th * 1.5)
        return (0, 0, w - tw - g, h), [(w - tw, round(i * (th + g)), tw, round(i * (th + g) + th) - round(i * (th + g)))
                                       for i in range(5)]
    tw = (w - 4 * g) / 5
    th = round(tw * 1.5)
    return (0, 0, w, h - th - g), [(round(i * (tw + g)), h - th, round(i * (tw + g) + tw) - round(i * (tw + g)), th)
                                   for i in range(5)]


def compose_filmstrip(big: Image.Image, strip: list[Image.Image], w: int, h: int, background: str = "blur",
                      rects: list[Rect] | None = None) -> Image.Image:
    """One large photo and the next ones small, a little darker; places without a photo stay dark."""
    (_x, _y, aw, ah), places = filmstrip_areas(w, h)
    out = Image.new("RGB", (w, h), WALL_BG)
    found: list[Rect] = []
    out.paste(compose(big, aw, ah, "auto", background, rects=found), (0, 0))
    for img, (x, y, tw, th) in zip(strip, places):
        out.paste(_cover(img, tw, th).point(lambda v: round(v * STRIP_LIGHT)), (x, y))
        found.append((x, y, tw, th))
    if rects is not None:
        rects[:] = found
    return out


def print_places(n: int, w: int, h: int) -> list[tuple[float, float, float, float]]:
    """(centre x, centre y, turn, width of the print) for ``n`` of 1 to 4 prints."""
    wide = w >= 1.5 * h
    if wide:
        rw, rh, places = 1920, 1080, list(_WIDE)
        if n < 4:                                       # centred, high and low in turn as with four
            places = [(960 + (i - (n - 1) / 2) * 470, 540 + (0 if n == 1 else (-50 if i % 2 == 0 else 50)), a)
                      for i, (_x, _y, a) in enumerate(_WIDE[:n])]
    else:
        rw, rh, places = 1080, 1920 if h > w else 1440, list(_TALL)
        if h <= w:                                      # 4:3 and nearly square: two rows
            rw, rh = 1080, 1360
            places = [(x, y - 292, a) for x, y, a in _TALL]
        if n < 3:
            places = [(rw / 2 + (0 if n == 1 else (-18, 18)[i]), rh / 2 + (0 if n == 1 else (-320, 320)[i]), a)
                      for i, (_x, _y, a) in enumerate(_TALL[:n])]
        elif n == 3:
            places[2] = (rw / 2, places[2][1], places[2][2])
    k = min(w / rw, h / rh)
    size = PRINT[0] * (1.0 if wide else 1.04)
    return [(w / 2 + (x - rw / 2) * k, h / 2 + (y - rh / 2) * k, a, size * k) for x, y, a in places[:n]]


def _noise(size: tuple[int, int], seed: int) -> Image.Image:
    return Image.frombytes("L", size, random.Random(seed).randbytes(size[0] * size[1]))


@functools.lru_cache(maxsize=2)
def _table(w: int, h: int) -> Image.Image:
    """A dark table: a pool of light from above left, a long soft grain; the same every time."""
    u = _unit(w, h)
    cubic = Image.Resampling.BICUBIC
    fine = _noise((max(2, w // 24), h), 1).resize((w, h), cubic).filter(ImageFilter.GaussianBlur(1.1 * u))
    wide = _noise((max(2, w // 200), max(2, h // 14)), 2).resize((w, h), cubic)
    grain = ImageChops.add(fine.point(lambda v: 128 + round((v - 128) * 0.05)),
                           wide.point(lambda v: 128 + round((v - 128) * 0.05)), 1, -128)
    table = ImageChops.add(Image.new("RGB", (w, h), (31, 27, 25)), Image.merge("RGB", (grain,) * 3), 1, -128)
    light = Image.radial_gradient("L").resize((round(w * 1.7), round(h * 1.9)), cubic)
    x, y = round(w * 0.42), round(h * 0.52)
    light = light.crop((x, y, x + w, y + h)).point(lambda v: min(255, round(v * 1.25)))
    return Image.composite(table.point(lambda v: round(v * 0.34)), table.point(lambda v: round(v * 1.45)), light)


def _print(img: Image.Image, pw: float, caption: str) -> tuple[Image.Image, Image.Image]:
    """A print of 88 x 107 mm with a 79 x 79 mm picture, at twice the size for clean edges after turning, and where
    the picture is on it."""
    wide = max(16, round(pw * 2))
    high, side = round(wide * PRINT[1]), round(wide * PRINT[2])
    m, top = (wide - side) // 2, round(wide * PRINT[3])
    card = Image.new("RGB", (wide, high), PAPER)
    card.paste(_cover(img, side, side, 0.12), (m, top))
    d = ImageDraw.Draw(card)
    d.rectangle([m - 1, top - 1, m + side, top + side], outline=(196, 192, 184), width=2)
    if caption:
        d.text((wide / 2, top + side + (high - top - side) * 0.53), caption, font=_sans(wide * 0.062),
               fill=(84, 82, 80), anchor="mm")
    photo = Image.new("L", (wide, high), 0)
    photo.paste(255, (m, top, m + side, top + side))
    return card, photo


def _turned(img: Image.Image, angle: float, fill: Any) -> Image.Image:
    framed = Image.new(img.mode, (img.width + 8, img.height + 8), fill)
    framed.paste(img, (4, 4))
    out = framed.rotate(angle, Image.Resampling.BICUBIC, expand=True, fillcolor=fill)
    return out.resize((out.width // 2, out.height // 2), Image.Resampling.LANCZOS)


def _soft_shadow(mask: Image.Image, blur: float, alpha: float) -> tuple[Image.Image, int]:
    """(the blurred mask of a shadow, how far it reaches past the print)."""
    pad = max(1, round(blur * 3))
    m = Image.new("L", (mask.width + 2 * pad, mask.height + 2 * pad), 0)
    m.paste(mask, (pad, pad))
    return m.filter(ImageFilter.GaussianBlur(blur)).point(lambda v: round(v * alpha)), pad


def _laid(img: Image.Image, caption: str, pw: float, angle: float, u: float) -> tuple:
    """A print ready to be put down: (card, its shape, where the photo is, the two shadows)."""
    card, where = _print(img, pw, caption)
    paper = _turned(Image.new("L", card.size, 255), angle, 0)
    shadows = ((*_soft_shadow(paper, 30 * u, 0.62), 22 * u), (*_soft_shadow(paper, 5 * u, 0.55), 4 * u))
    return _turned(card, angle, PAPER), paper, _turned(where, angle, 0), shadows


def compose_polaroids(prints: list[tuple[Image.Image, str]], w: int, h: int, photos: Image.Image | None = None,
                      corners: list[tuple[int, int]] | None = None, cache: dict | None = None) -> Image.Image:
    """Up to four prints (photo, caption) on the table. ``photos`` (an ``L`` picture of the screen) is marked where the
    photos lie; ``corners`` receives the top left corner of each print. ``cache`` keeps the prints that stay, so that
    a change draws one print only."""
    out = _table(w, h).copy()
    u = _unit(w, h)
    found: list[tuple[int, int]] = []
    kept: dict = {}
    for (img, caption), (cx, cy, angle, pw) in zip(prints, print_places(len(prints), w, h)):
        key = (id(img), caption, round(pw, 2), angle, w, h)
        laid = (cache or {}).get(key)
        if laid is None or laid[0] is not img:
            laid = (img, *_laid(img, caption, pw, angle, u))
        kept[key] = laid
        _img, card, paper, where, shadows = laid
        x, y = round(cx - card.width / 2), round(cy - card.height / 2)
        for shadow, pad, dy in shadows:
            out.paste((0, 0, 0), (x - pad, y - pad + round(dy)), shadow)
        out.paste(card, (x, y), paper)
        if photos is not None:
            photos.paste(0, (x, y), paper)                   # a print on top covers the photo below
            photos.paste(255, (x, y), where)
        found.append((x + round(card.width * 0.06), y + round(card.height * 0.06)))
    if cache is not None:
        cache.clear()
        cache.update(kept)
    if corners is not None:
        corners[:] = found
    return out


def dim(img: Image.Image) -> Image.Image:
    """Dim and warm (the night): one table per colour."""
    return img.point([round(v * k) for k in NIGHT for v in range(256)])


@functools.lru_cache(maxsize=8)
def _pattern(w: int, h: int, step: int) -> Image.Image:
    rows = [bytes(_BAYER[4 * y + x % 4] * step // 16 for x in range(w)) for y in range(4)]
    return Image.frombytes("L", (w, h), b"".join(rows[y % 4] for y in range(h)))


def dither(img: Image.Image) -> Image.Image:
    """Ordered dithering for rgb565 (steps of 8 in red and blue, 4 in green): soft gradients without bands."""
    r, g, b = img.split()
    eight, four = _pattern(*img.size, 8), _pattern(*img.size, 4)
    return Image.merge("RGB", (ImageChops.add(r, eight), ImageChops.add(g, four), ImageChops.add(b, eight)))


def night_now(at: datetime, start: str, end: str) -> bool:
    if not start or not end:
        return False
    now = f"{at:%H:%M}"
    return start <= now < end if start < end else now >= start or now < end


def _pill(out: Image.Image, text: str, corner: str, size: int, fill: tuple = (0, 0, 0), ink: tuple = wx.TXT,
          box: Rect | None = None) -> None:
    """A small label in a corner of the picture (or of ``box``): ``t``/``b`` + ``l``/``r``."""
    d = ImageDraw.Draw(out)
    f = font(size, True)
    pad = size // 2
    tw, th = round(d.textlength(text, font=f)) + 2 * pad, size + pad + 4
    edge = max(6, size)
    bx, by, bw, bh = box or (0, 0, *out.size)
    x = bx + edge if corner[1] == "l" else bx + bw - edge - tw
    y = by + edge if corner[0] == "t" else by + bh - edge - th
    d.rounded_rectangle([x, y, x + tw, y + th], radius=th // 3, fill=fill)
    d.text((x + tw / 2, y + th / 2), text, font=f, fill=ink, anchor="mm")


# ---------------------------------------------------------------- the panel's text
def _sans(px: float) -> Any:
    """The proportional face of the drawings (``font`` of the scenes is monospace)."""
    return wx._ft("DejaVuSans.ttf", max(8, round(px)))


def _symbol(kind: str, px: int, bg: RGB, night: bool) -> Image.Image:
    px = max(8, px)
    if night:                                   # the ring around a cloud must still match after the dimming
        bg = tuple(min(255, round(v / k)) for v, k in zip(bg, NIGHT_SYMBOL))  # type: ignore[assignment]
    c = wx.C(scale=px / 100, size=(100, 100), alpha=True)
    wx.icon(c, kind, 50, 50, 92, bg=bg)
    img = c.img.resize((px, px), Image.Resampling.LANCZOS)
    if night:
        alpha = img.getchannel("A")
        img = img.convert("RGB").point([round(v * k) for k in NIGHT_SYMBOL for v in range(256)]).convert("RGBA")
        img.putalpha(alpha)
    return img


def _left_bearing(text: str, f: Any) -> float:
    """Empty columns before the first ink, so that big digits line up with small words."""
    return f.getbbox(text[0], anchor="ls")[0]


def draw_panel(out: Image.Image, clock: tuple, night: bool) -> None:
    """The clock, date and weather on the panel of ``compose_frame``'s picture."""
    hh, mm, ampm, weekday, date, temp, kind = clock
    w, h = out.size
    bx, by, bw, bh = frame_areas(w, h)[1]
    ink, soft = (NIGHT_INK, NIGHT_SOFT) if night else (INK, SOFT)
    d = ImageDraw.Draw(out)
    weather = bool(temp or kind)
    if w >= h:
        u = min(_unit(w, h), bw / 480)
        f, small = _sans(286 * u), _sans(38 * u)
        lb = _left_bearing("0", f)
        cap = -f.getbbox("00", anchor="ls")[1]
        width = d.textlength("00", font=f) - 2 * lb               # both rows in the same two columns
        cx = bx + (bw - width) / 2
        gap = 44 * u
        total = 2 * cap + gap + (84 + 34 + 46) * u + ((92 + 88) * u if weather else 0)
        y0 = by + (bh - total) / 2
        right = cx - lb + d.textlength("00", font=f)              # a one digit hour keeps the right column
        d.text((right - d.textlength(hh, font=f), y0 + cap), hh, font=f, fill=ink, anchor="ls")
        d.text((cx - lb, y0 + 2 * cap + gap), mm, font=f, fill=ink, anchor="ls")
        y = y0 + 2 * cap + gap + 84 * u
        d.text((cx - _left_bearing(weekday, small), y + 6 * u), weekday, font=small, fill=ink, anchor="ls")
        d.text((cx - _left_bearing(date, small), y + 56 * u), date, font=small, fill=soft, anchor="ls")
        if ampm:
            d.text((cx + width, y + 6 * u), ampm, font=_sans(34 * u), fill=soft, anchor="rs")
        if not weather:
            return
        y += 116 * u
        under = out.getpixel((max(bx, int(cx) - 8), int(y)))
        d.line([cx, y, cx + width, y], fill=tuple(round(a + (b - a) * 0.32) for a, b in zip(under, ink)),
               width=max(1, round(2 * u)))
        y += 52 * u
        if kind:
            at = (round(cx - 8 * u), round(y - 22 * u))
            bg = out.getpixel((int(cx + 50 * u), int(y + 40 * u)))
            icon = _symbol(kind, round(136 * u), bg, night)
            out.paste(icon, at, icon)
        if temp:
            d.text((cx + width, y + 80 * u), temp, font=_sans(84 * u), fill=ink, anchor="rs")
        return
    u = min(_unit(w, h), bh / 300)
    time = f"{hh}:{mm}"

    def measure(u: float) -> tuple[Any, ...]:
        f, small, big = (_sans(s * u) for s in (172, 36, 56))
        dates = max(d.textlength(weekday, font=small), d.textlength(date, font=small))
        column = max(92 * u if kind else 0, d.textlength(temp, font=big) if temp else 0)
        need = 2 * 64 * u + d.textlength(time, font=f) + 40 * u + dates + (24 * u + column if weather else 0)
        return f, small, big, need

    f, small, big, need = measure(u)
    if need > w:                                        # a long time, date and temperature on a narrow screen
        u *= w / need
        f, small, big, need = measure(u)
    m = 64 * u
    cap = -f.getbbox("0", anchor="ls")[1]
    base = by + (bh + cap) / 2
    d.text((m - _left_bearing(time, f), base), time, font=f, fill=ink, anchor="ls")
    x = m + d.textlength(time, font=f) + 40 * u
    d.text((x - _left_bearing(weekday, small), base - 52 * u), weekday, font=small, fill=ink, anchor="ls")
    d.text((x - _left_bearing(date, small), base), date, font=small, fill=soft, anchor="ls")
    if ampm:
        d.text((x, base - 104 * u), ampm, font=_sans(32 * u), fill=soft, anchor="ls")
    tw = d.textlength(temp, font=big) if temp else 0
    if kind:
        side = round(92 * u)
        at = (round(w - m - side - max(0, tw - side) / 2), round(base - cap - 34 * u))
        icon = _symbol(kind, side, out.getpixel((int(x), int(by + 40 * u))), night)
        out.paste(icon, at, icon)
    if temp:
        d.text((w - m, base), temp, font=big, fill=ink, anchor="rs")


# ---------------------------------------------------------------- the scene
class PhotosScene(PageScene):
    def __init__(self, w: int, h: int, *, layout: str = "auto", background: str = "blur", caption: str = "none",
                 tz: str = "UTC", hour_format: str = "24h", night_from: str = "", night_to: str = "",
                 **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.layout, self.background, self.caption, self.tz = layout, background, caption, tz
        self.hour_format, self.night_from, self.night_to = hour_format, night_from, night_to
        self.state: Any = None
        self.composed = 0                       # how often a photo was composed (a new minute must not add to it)
        self._weather: Any = None
        self._frame: Any = None
        self._layer: tuple[Hashable, Image.Image] | None = None
        self._prints: dict = {}                 # polaroids: the prints on the table, ready to be put down again
        self.details, self.fit = False, ""      # this display's keys: the details label; "fit" or "fill" instead of the page's

    def set_photos(self, state: Any) -> None:
        """The hub's ``PhotoState`` of this page (None: there is no such source)."""
        self.state = state
        self._model_key = None

    def set_view(self, details: bool, fit: str) -> None:
        if (details, fit) != (self.details, self.fit):
            self.details, self.fit, self._model_key = details, fit, None

    def set_companions(self, views: Mapping[str, Any]) -> None:
        self._weather = views.get("weather")

    def _when(self, epoch: float) -> datetime:
        try:
            return datetime.fromtimestamp(epoch, ZoneInfo(self.tz))
        except (KeyError, ValueError, OverflowError, OSError):
            return datetime.fromtimestamp(0, ZoneInfo("UTC"))

    def _weather_now(self, t: float) -> tuple[str, str | None]:
        """(temperature as the source measures it, symbol); nothing while the source is stale or has none."""
        view = self._weather
        if view is None or view.status.state is not SourceState.FRESH:
            return "", None
        value = Metric(view.facts).raw("temperature")
        temp = "" if value is None or not -200 < value < 200 else f"{round(value)}°".replace("-", "\u2212")
        return temp, night_kind(condition_of(view.facts)[1], daylight(view.facts, t))

    def _clock(self, now: datetime) -> tuple:
        twelve = self.hour_format == "12h"
        hh = str(now.hour % 12 or 12) if twelve else f"{now.hour:02d}"
        return (hh, f"{now.minute:02d}", ("PM" if now.hour >= 12 else "AM") if twelve else "",
                WEEKDAYS[now.weekday()], f"{now.day} {MONTHS[now.month - 1]}", *self._weather_now(now.timestamp()))

    def _month(self, taken: float) -> str:
        if not taken:
            return ""
        d = self._when(taken)
        return f"{MONTHS[d.month - 1]} {d.year}"

    def model(self, view: Any, t: float) -> Hashable:
        state = self.state
        frame = state.frame if state is not None else None
        self._frame = frame
        now = self._when(t)
        night = night_now(now, self.night_from, self.night_to)
        clock = self._clock(now) if self.layout == "frame" else None
        chip = ""
        if view is not None and view.status.state is not SourceState.FRESH:
            since = view.status.last_ok or view.status.since
            word = "failed" if view.status.state is SourceState.FAILED else "not updated"
            chip = f"Photos {word} since {self._when(since):%H:%M}" if since else "Photos: the source has no data yet"
        if frame is None:
            if view is None or state is None:
                note = "No such photo source"
            elif state.count == 0:
                note = "No photos"
            elif state.error:
                note = "The photos cannot be shown"
            else:
                note = "Waiting for photos"
            return (None, note, chip, "", False, night, clock, "", "")
        caption = ""
        if self.caption == "date":
            shown = (frame.photo,) if frame.wall == "filmstrip" else frame.photos
            caption = " \u00b7 ".join(dict.fromkeys(filter(None, (self._month(p.taken) for p in shown))))
        info = ""
        if self.details and state.position and state.count:      # a number only: no name, album or place
            info = f"{state.position} of {state.count}"
        return (frame.seq, "", chip, caption, frame.new, night, clock, info, self.fit)

    def _photo_layer(self, model: Any, w: int, h: int) -> Image.Image:
        """Everything but the clock: composed once per photo, so that a new minute changes only the panel's text."""
        _seq, note, chip, caption, new, night, clock, info, fit = model
        key = (model[:6], model[7:], clock is not None, w, h)
        if self._layer is not None and self._layer[0] == key:
            return self._layer[1]
        frame, rects = self._frame, []
        framed = clock is not None
        area_w, area_h = frame_areas(w, h)[0][2:] if framed else (w, h)
        background = "mat-dark" if night and self.background == "mat" else self.background
        size = max(12, min(w, h) // 36)
        mask: Image.Image | None = None
        wall = frame.wall if frame is not None else ""
        if wall != "polaroids" or not frame.tiles:
            self._prints.clear()                       # the photos were removed or forgotten: so are their prints
        area_box: Rect | None = None
        marks: list[tuple[str, str, Rect]] = []        # walls: (text, corner, where) of the labels on single tiles
        if wall == "polaroids" and frame.tiles:
            prints = sorted(frame.tiles, key=lambda t: t.slot)
            mask, corners = Image.new("L", (w, h), 0), []
            out = compose_polaroids([(t.image, self._month(t.photo.taken) if self.caption == "date" else "")
                                     for t in prints], w, h, mask, corners, self._prints)
            marks = [("NEW", "tl", (x, y, size * 5, size * 3)) for t, (x, y) in zip(prints, corners) if t.new]
            caption = ""                                   # in the borders
        elif wall == "collage" and len(frame.tiles) > 1:
            boxes = [t.box for t in frame.tiles]
            out = compose_collage([(t.image, b) for t, b in zip(frame.tiles, boxes)], w, h, rects, self.size[1])
            for t, (fx, fy, fw, fh) in zip(frame.tiles, boxes):
                box = (round(fx * w), round(fy * h), round(fw * w), round(fh * h))
                if t.new:
                    marks.append(("NEW", "tl", box))
                if self.caption == "date" and t.photo.taken:
                    marks.append((self._month(t.photo.taken), "br", box))
            caption = ""
        elif wall == "filmstrip" and frame.tiles:
            out = compose_filmstrip(frame.image, [t.image for t in frame.tiles], w, h, background, rects)
            area_box = filmstrip_areas(w, h)[0]
        elif wall:                                         # one photo only
            out = compose(frame.image, w, h, "auto", background, rects=rects)
        elif frame is None:
            out = Image.new("RGB", (w, h), (0, 0, 0))
            ImageDraw.Draw(out).text((area_w // 2, area_h // 2), note, font=font(size * 2, True), fill=wx.SOFT,
                                     anchor="mm")
        elif framed:
            out = compose_frame(frame.image, w, h, background, rects, fit == "fit")
        else:
            out = compose(frame.image, w, h, fit or self.layout, background, frame.partner, rects)
        area = out.crop((0, 0, area_w, area_h))
        for text, corner, box in marks:
            if text == "NEW":
                _pill(area, text, corner, size, fill=wx.AMBER, ink=(18, 10, 6), box=box)
            else:
                _pill(area, text, corner, max(10, size * 3 // 4), box=box)
        if new or (wall == "collage" and len(frame.tiles) == 1 and frame.tiles[0].new):
            _pill(area, "NEW", "tl", size, fill=wx.AMBER, ink=(18, 10, 6), box=area_box)
        if chip:
            _pill(area, chip, "bl", size, ink=wx.AMBER, box=area_box)
        if caption:
            _pill(area, caption, "br", size, box=area_box)
        if info:
            _pill(area, info, "tr", size, box=area_box)
        out.paste(area, (0, 0))
        if night:
            out = dim(out)
        if self.fmt == "rgb565":
            smooth = dither(out)
            if not night:                       # the photos themselves stay as they are
                for x, y, rw, rh in rects:
                    smooth.paste(out.crop((x, y, x + rw, y + rh)), (x, y))
                if mask is not None:
                    smooth.paste(out, (0, 0), mask.crop((0, 0, w, h)))
            out = smooth
        self.composed += 1
        self._layer = (key, out)
        return out

    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        w, h = self.size[0], max(16, self.size[1] - bar)
        picture = self._photo_layer(model, w, h)
        night, clock = model[5], model[6]
        if clock is not None:
            picture = picture.copy()
            draw_panel(picture, clock, night)
        out = Image.new("RGB", self.size, (0, 0, 0))
        out.paste(picture, (0, 0))
        self.builds += 1
        return out

    def render(self, t: float) -> Image.Image:
        if self.state is not None and self.state.frame is not self._frame:
            self._model_key = None          # a cut must not wait for the next whole second
        return super().render(t)
