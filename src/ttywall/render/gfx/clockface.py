"""Clock pictures for pixel boxes (#157): a digital face (large anti-aliased digits, small seconds, date line) and an
analog face (dial, ticks, three hands, digital time under it). Pillow only, no I/O; runs in the gfx worker thread via
``ClockWidget.render_pixels``. Every function accepts any box size from 1x1 up and draws what fits."""
from __future__ import annotations

import math
from functools import lru_cache
from typing import Sequence

from PIL import Image, ImageDraw

from ttywall.render.gfx import scene

MIN_TEXT = 9   # px: a date or zone line smaller than this is not drawn (unreadable on a console framebuffer)


@lru_cache(maxsize=256)
def font(size: int, bold: bool = False):  # noqa: ANN201 - a FreeTypeFont; loading one costs, a face redraws each second
    return scene.font(size, bold)

RGB = tuple[int, int, int]


def mix(a: RGB, b: RGB, t: float) -> RGB:
    """``a`` moved ``t`` (0..1) of the way to ``b``."""
    return (round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t), round(a[2] + (b[2] - a[2]) * t))


def _fit_size(text: str, w: int, h: int, bold: bool = False, hi: int = 600) -> int:
    """The largest font size (px, 0 when even 6 px do not fit) at which ``text`` is at most ``w`` x ``h`` pixels."""
    lo, best = 6, 0
    while lo <= hi:
        mid = (lo + hi) // 2
        f = font(mid, bold)
        bb = f.getbbox(text)
        if bb[2] - bb[0] <= w and (bb[3] - bb[1]) <= h:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return best


def _centre(d: ImageDraw.ImageDraw, cx: float, cy: float, text: str, size: int, fill: RGB, bold: bool = False) -> None:
    d.text((round(cx), round(cy)), text, font=font(size, bold), fill=fill, anchor="mm")


def digital(w: int, h: int, main: str, secs: str, ampm: str, lines: Sequence[str], fg: RGB, bg: RGB,
            dim: RGB, accent: RGB) -> Image.Image:
    """``main`` (``14:05`` or `` 9:05``) large, ``secs`` (``:12`` or ``""``) at half size on the same baseline,
    ``ampm`` small on top of the seconds, then up to ``len(lines)`` text lines (date, zone) as the height allows."""
    img = Image.new("RGB", (max(1, w), max(1, h)), bg)
    if w < 8 or h < 8:  # nothing readable fits: a block of the foreground colour whose width says nothing
        return img
    d = ImageDraw.Draw(img)
    pad = max(1, min(w, h) // 20)
    iw, ih = w - 2 * pad, h - 2 * pad
    # how many text lines under the digits: each costs about a fifth of a digit, and the digits keep >= 55% of the height
    nlines = 0
    for n in range(min(len(lines), 2), 0, -1):
        if ih >= 60 * n:
            nlines = n
            break
    line_h = 0
    if nlines:
        line_h = max(8, min(int(ih * 0.13), 34))
        nlines = nlines if ih - nlines * line_h * 1.3 >= ih * 0.5 else 0
    digits_h = ih - (round(nlines * line_h * 1.3) if nlines else 0)
    # the main digits and the tail (seconds at 55%) side by side; the marker stacks over the seconds when both
    f_ratio = 0.55
    ref = font(100)
    adv = ref.getlength("0") / 100.0                      # advance per px of font size (monospace)
    cap = (ref.getbbox("0")[3] - ref.getbbox("0")[1]) / 100.0
    cols = len(main) + (len(secs) * f_ratio if secs else 0) + (0.2 if secs or ampm else 0)
    if ampm and not secs:
        cols += 3 * 0.35 + 0.2
    size = min(int(iw / (adv * cols)), int(digits_h / max(cap * 1.1, 0.01)), 600)
    if size < 8 and secs:                                  # too small for the seconds: drop them, then the marker
        secs = ""
        cols = len(main) + (3 * 0.35 + 0.4 if ampm else 0)
        size = min(int(iw / (adv * cols)), int(digits_h / (cap * 1.1)), 600)
    if size < 8 and ampm:
        ampm = ""
        size = min(int(iw / (adv * len(main))), int(digits_h / (cap * 1.1)), 600)
    if size < 6:
        size = 6
    fm = font(size, True)
    main_w = fm.getlength(main)
    sec_size = max(6, round(size * f_ratio))
    fs = font(sec_size, True)
    am_size = max(6, round(size * 0.35))
    fa = font(am_size, True)
    tail_w = 0.0
    if secs:
        tail_w = fs.getlength(secs)
    elif ampm:
        tail_w = fa.getlength(ampm)
    gap = size * 0.2 if tail_w else 0
    total_w = main_w + gap + tail_w
    x0 = (w - total_w) / 2
    cap_px = cap * size
    lsz = 0
    if nlines:  # one size for all lines (date and zone read as one block), at most the line height; spacing follows it
        lsz = min(min(_fit_size(ln, iw, int(line_h * 0.9), False, 40) for ln in lines[:nlines]), line_h)
        if lsz < MIN_TEXT:
            nlines = 0
        else:
            line_h = min(line_h, max(1, round(lsz / 0.9)))
    block_h = cap_px + (line_h * 0.3 + nlines * line_h * 1.3 if nlines else 0)
    ytop = (h - block_h) / 2                               # top of the digits
    base = ytop + cap_px                                   # baseline of the digits
    d.text((x0, base), main, font=fm, fill=fg, anchor="ls")
    if secs:
        d.text((x0 + main_w + gap, base), secs, font=fs, fill=accent, anchor="ls")
        if ampm:
            d.text((x0 + main_w + gap, base - cap * size * 0.62), ampm, font=fa, fill=dim, anchor="ls")
    elif ampm:
        d.text((x0 + main_w + gap, base), ampm, font=fa, fill=dim, anchor="ls")
    if nlines:
        y = base + line_h * 0.85
        for s in lines[:nlines]:
            _centre(d, w / 2, y + line_h * 0.35, s, lsz, dim)
            y += line_h * 1.3
    return img


def analog(w: int, h: int, hh: int, mm: int, ss: int | None, text: str, line2: str, fg: RGB, bg: RGB, dim: RGB,
           accent: RGB) -> Image.Image:
    """A round dial with ticks and hour/minute/second hands for ``hh:mm:ss`` (24 h clock values; ``ss`` None: no second
    hand, the picture then changes once a minute), and ``text`` (the
    digital time) and ``line2`` (the date) under it when the box is tall enough."""
    img = Image.new("RGB", (max(1, w), max(1, h)), bg)
    if w < 8 or h < 8:
        return img
    caption_h = 0
    side = w >= h * 1.6 and h >= 24 and w - h >= 60     # a wide box: the dial left, the time and date beside it
    if not side and h >= 120 and w >= 100:
        caption_h = int(min(h * 0.22, 80)) if line2 else int(min(h * 0.16, 60))
    dial = min(w, h - caption_h)
    if side:
        dial = h
    ss_f = 4 if dial <= 400 else 2
    n = dial * ss_f
    big = Image.new("RGB", (n, n), bg)
    d = ImageDraw.Draw(big)
    c = n / 2
    r = n / 2 - max(2.0, n * 0.02)
    rw = max(1, round(n * 0.012))
    d.ellipse((c - r, c - r, c + r, c + r), outline=dim, width=rw)
    for i in range(60):
        a = math.radians(i * 6)
        major = i % 5 == 0
        r0 = r * (0.86 if i % 15 == 0 else 0.90 if major else 0.96)
        if dial < 120 and not major:
            continue
        wd = max(1, round(n * (0.016 if i % 15 == 0 else 0.010 if major else 0.004)))
        d.line((c + r0 * math.sin(a), c - r0 * math.cos(a), c + r * 0.99 * math.sin(a), c - r * 0.99 * math.cos(a)),
               fill=fg if major else dim, width=wd)

    def hand(deg: float, length: float, width: float, fill: RGB, tail: float = 0.0) -> None:
        a = math.radians(deg)
        sx, sy = math.sin(a), -math.cos(a)
        d.line((c - tail * r * sx, c - tail * r * sy, c + length * r * sx, c + length * r * sy), fill=fill,
               width=max(1, round(width * n)))
        k = max(1, round(width * n)) / 2
        d.ellipse((c + length * r * sx - k, c + length * r * sy - k, c + length * r * sx + k, c + length * r * sy + k),
                  fill=fill)

    hand(((hh % 12) + mm / 60) * 30, 0.50, 0.032, fg)
    hand((mm + (ss or 0) / 60) * 6, 0.78, 0.022, fg)
    if ss is not None:
        hand(ss * 6, 0.84, 0.008, accent, 0.18)
    k = max(2, round(n * 0.022))
    d.ellipse((c - k, c - k, c + k, c + k), fill=accent)
    face = big.resize((dial, dial), Image.Resampling.LANCZOS)
    if side:
        tw = w - dial                                      # the text column right of the dial
        ox = max(0, (tw - _text_w(text, line2, tw, h)) // 2) // 2  # pull the pair together a little in very wide boxes
        img.paste(face, (ox, 0))
        dd = ImageDraw.Draw(img)
        cx = ox + dial + (w - ox - dial) / 2
        avail = w - ox - dial - max(4, h // 10)
        s1 = _fit_size(text, avail, int(h * (0.36 if line2 else 0.5)), True, 200)
        s2 = _fit_size(line2, avail, int(h * 0.16), False, 60) if line2 else 0
        s2 = min(s2, max(MIN_TEXT, s1 * 2 // 5)) if s2 >= MIN_TEXT else 0
        if s1:
            if s2:
                _centre(dd, cx, h * 0.42, text, s1, fg, True)
                _centre(dd, cx, h * 0.42 + s1 * 0.55 + s2 * 0.9, line2, s2, dim)
            else:
                _centre(dd, cx, h / 2, text, s1, fg, True)
        return img
    img.paste(face, ((w - dial) // 2, 0 if caption_h else (h - dial) // 2))
    if caption_h:
        dd = ImageDraw.Draw(img)
        y0 = dial
        s2 = _fit_size(line2, w - 8, int(caption_h * 0.22), False, 60) if line2 else 0
        if s2 < MIN_TEXT:
            line2 = ""
        s1 = _fit_size(text, w - 8, int(caption_h * (0.50 if line2 else 0.8)), True, 200) or 6
        if line2:
            _centre(dd, w / 2, y0 + caption_h * 0.30, text, s1, fg, True)
            _centre(dd, w / 2, y0 + caption_h * 0.84, line2, s2, dim)
        else:
            _centre(dd, w / 2, y0 + caption_h * 0.5, text, s1, fg, True)
    return img


def _text_w(text: str, line2: str, tw: int, h: int) -> int:
    """Width the caption column of the wide analog layout needs (the time at its fitted size), at most ``tw``."""
    s1 = _fit_size(text, tw, int(h * 0.36), True, 200)
    return min(tw, int(font(s1, True).getlength(text)) + max(4, h // 10)) if s1 else tw
