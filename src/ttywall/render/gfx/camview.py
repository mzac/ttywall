"""Pictures of cameras for graphics pages (docs/design/cameras.md 2.3): fit or fill a camera frame into a tile, a
caption bar (name, time of the frame), a STALE mark when the last good picture is old, a drawn placeholder when there
is none. Pillow only; runs in the gfx worker thread. Frames are read, never modified."""
from __future__ import annotations

import time as _time
import threading
import weakref
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from ttywall.render.gfx.scene import font

AMBER = (255, 176, 0)
GREY = (150, 160, 150)
CAPTION_H = 18
STALE_MIN = 10.0


def stale_after(interval: float) -> float:
    return max(STALE_MIN, 5.0 * float(interval))


_ROTATE = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


def prepare(img: Image.Image, rotate: int = 0, crop: Any = None) -> Image.Image:
    """Per-camera settings: turn the picture clockwise by ``rotate`` degrees FIRST, then cut ``crop`` = (x, y, w, h)
    in percent of the turned picture. Before the fit. Returns ``img`` itself when there is nothing to do."""
    if rotate in _ROTATE:
        img = img.transpose(_ROTATE[rotate])
    if crop:
        x, y, cw, ch = crop
        iw, ih = img.size
        box = (round(iw * x / 100), round(ih * y / 100), round(iw * (x + cw) / 100), round(ih * (y + ch) / 100))
        box = (min(box[0], iw - 1), min(box[1], ih - 1), max(box[2], min(box[0], iw - 1) + 1), max(box[3], min(box[1], ih - 1) + 1))
        img = img.crop(box)
    return img


def fit_image(img: Image.Image, w: int, h: int, fit: str = "fit", sharpen: bool = False) -> Image.Image:
    """``img`` scaled into exactly w x h: ``fit`` = whole picture on black bars, ``fill`` = centre crop."""
    w, h = max(1, w), max(1, h)
    iw, ih = img.size
    if fit == "fill":
        k = max(w / iw, h / ih)
    else:
        k = min(w / iw, h / ih)
    nw, nh = max(1, round(iw * k)), max(1, round(ih * k))
    if (nw, nh) != (iw, ih):
        # reducing_gap 1.5: ~1.7x faster than 2.0 for 3x reductions, PSNR >37 dB against 2.0 (#348); 1.0 aliases (PSNR ~30)
        img = img.resize((nw, nh), Image.Resampling.BILINEAR, reducing_gap=1.5)
    if sharpen:
        img = img.filter(ImageFilter.UnsharpMask(1, 60, 2))
    if (nw, nh) == (w, h):
        return img if img.mode == "RGB" else img.convert("RGB")
    out = Image.new("RGB", (w, h), (0, 0, 0))
    out.paste(img, ((w - nw) // 2, (h - nh) // 2))
    return out


def _clock(t: float, tz: str) -> str:
    try:
        return datetime.fromtimestamp(t, ZoneInfo(tz)).strftime("%H:%M:%S")
    except Exception:  # noqa: BLE001 an unknown zone name: UTC rather than a crash
        return _time.strftime("%H:%M:%S", _time.gmtime(t))


def _mmss(s: float) -> str:
    s = int(max(0, s))
    return f"{s // 60}:{s % 60:02d}" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}"


def tile_key(state: Any, label: str, w: int, h: int, *, now: float, fit: str = "fit", sharpen: bool = False,
             caption: bool = True, tz: str = "UTC", rotate: int = 0, crop: Any = None) -> tuple:
    """What ``tile`` depends on: equal keys mean equal pictures (callers cache by it)."""
    f = getattr(state, "frame", None) if state is not None else None
    err = getattr(state, "error", "") if state is not None else ""
    if f is None:
        return ("none", err, label, w, h, caption)
    stale = not f.still and now - f.t > stale_after(getattr(state, "interval", 5.0))
    return ("frame", f.seq, stale, int(now - f.t) if stale else 0, label, w, h, fit, sharpen, caption, tz, rotate, crop)


def _text(d: ImageDraw.ImageDraw, xy: tuple[int, int], s: str, fill: tuple, size: int = 13, bold: bool = False,
          anchor: str = "la") -> None:
    d.text(xy, s, font=font(size, bold), fill=fill, anchor=anchor)


# The scaled tile under its texts, shared by every display showing the same camera frame at the same size (#447):
# key = (id of the source picture, tile size, fit, sharpen, caption, rotate, crop, stale). Each entry holds a weak
# reference to the source picture (so the cache never keeps old full-size frames alive and a reused id() is
# detected). Entries of frames that are gone are dropped on every insert; the cap bounds the rest. Memory only.
# Thread-safe: one lock per entry, so two threads asking for the same tile scale once.
_BASE: dict[tuple, "_Entry"] = {}
_BASE_MAX = 32
_BASE_LOCK = threading.Lock()


class _Entry:
    __slots__ = ("ref", "img", "lock")

    def __init__(self, image: Image.Image) -> None:
        self.ref = weakref.ref(image)
        self.img: Image.Image | None = None
        self.lock = threading.Lock()


def _base(image: Image.Image, w: int, h: int, fit: str, sharpen: bool, caption: bool, rotate: int, crop: Any,
          stale: bool) -> Image.Image:
    """A tile without its texts: fitted, dimmed when stale, caption strip darkened. Shared: callers copy before drawing."""
    ck = (id(image), w, h, fit, sharpen, caption, rotate, crop, stale)
    with _BASE_LOCK:
        ent = _BASE.get(ck)
        if ent is None or ent.ref() is not image:
            for k in [k for k, e in _BASE.items() if e.ref() is None]:
                del _BASE[k]
            ent = _BASE[ck] = _Entry(image)
            while len(_BASE) > _BASE_MAX:
                del _BASE[next(iter(_BASE))]
    with ent.lock:
        if ent.img is None:
            ent.img = _make_base(image, w, h, fit, sharpen, caption, rotate, crop, stale)
        return ent.img


def _make_base(image: Image.Image, w: int, h: int, fit: str, sharpen: bool, caption: bool, rotate: int, crop: Any,
               stale: bool) -> Image.Image:
    img = fit_image(prepare(image, rotate, crop), w, h, fit, sharpen)
    if img is image:
        img = img.copy()
    if stale:
        img = ImageEnhance.Brightness(img).enhance(0.45)
    if caption and h >= CAPTION_H * 3:
        box = (0, h - CAPTION_H, w, h)
        img.paste(ImageEnhance.Brightness(img.crop(box)).enhance(0.3), box[:2])
    return img


def tile(state: Any, label: str, w: int, h: int, *, now: float, fit: str = "fit", sharpen: bool = False,
         caption: bool = True, tz: str = "UTC", rotate: int = 0, crop: Any = None) -> Image.Image:
    """The picture of one camera tile, exactly w x h RGB."""
    w, h = max(8, w), max(8, h)
    f = getattr(state, "frame", None) if state is not None else None
    if f is None:
        img = Image.new("RGB", (w, h), (14, 18, 14))
        d = ImageDraw.Draw(img)
        err = getattr(state, "error", "") if state is not None else ""
        _text(d, (w // 2, h // 2 - (8 if err else 0)), "no picture" if err else "waiting for the camera", GREY, 14,
              anchor="mm")
        if err:
            _text(d, (w // 2, h // 2 + 12), err[:max(10, w // 8)], (200, 90, 80), 11, anchor="mm")
        if caption:
            _text(d, (6, 4), label[:max(4, w // 8)], (220, 230, 220), 13, True)
        d.rectangle([0, 0, w - 1, h - 1], outline=(40, 52, 40))
        return img
    stale = not f.still and now - f.t > stale_after(getattr(state, "interval", 5.0))
    img = _base(f.image, w, h, fit, sharpen, caption, rotate, crop, stale).copy()   # shared: draw on a copy
    if caption and h >= CAPTION_H * 3:
        d = ImageDraw.Draw(img)
        clock = w >= 150 and not f.still     # a narrow tile keeps the name and drops the time; a still has none
        room = (w - 12 - (76 if clock else 0)) // 8
        if room > 0:
            _text(d, (6, h - CAPTION_H + 2), label[:min(max(4, w // 14), room)], (235, 240, 235), 13, True)
        if clock:
            _text(d, (w - 6, h - CAPTION_H + 2), _clock(f.t, tz), (200, 210, 200), 13, anchor="ra")
        if stale:
            _text(d, (w // 2, h - CAPTION_H + 2), f"STALE {_mmss(now - f.t)}", AMBER, 13, True, anchor="ma")
    elif stale:
        _text(ImageDraw.Draw(img), (w // 2, h // 2), f"STALE {_mmss(now - f.t)}", AMBER, 14, True, anchor="mm")
    return img
