"""The night look and the brightness setting of a display (#799): one filter for every picture it shows.

``night: red``: every colour becomes a red of its own brightness (the maximum of its channels, so a coloured mark
keeps its weight), with the mid tones lifted so dim labels stay readable and a ceiling so nothing glares. Green and
blue are exactly 0. ``brightness`` (percent) then scales what is left, with or without the night look.

Text displays: the 16-colour palette is replaced (``theme``). Graphics: an indexed picture changes its palette
(``palette``), a true-colour one is filtered as the changed rectangles are encoded (``image``). Software only: the
panel's backlight stays as it is."""
from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import Any

NIGHT_MODES = ("off", "red")
MIN_BRIGHTNESS, MAX_BRIGHTNESS = 10, 100
# (brightness of the colour in, red out): backgrounds stay near black, the dim label greys (~90-125) are lifted well
# clear of the cards, white stops short of full
_CURVE = ((0, 0), (40, 22), (60, 46), (96, 140), (124, 170), (160, 192), (255, 232))


@dataclass(frozen=True)
class Look:
    night: str = "off"
    brightness: int = 100

    @property
    def red(self) -> bool:
        return self.night == "red"

    @property
    def active(self) -> bool:
        return self.red or self.brightness < 100


PLAIN = Look()


def look(night: Any = None, brightness: Any = None) -> Look:
    """A ``Look`` from stored values; anything unusable is the default (never stops a display from drawing)."""
    n = night if night in NIGHT_MODES else "off"
    try:
        b = int(brightness)
    except (TypeError, ValueError, OverflowError):
        b = 100
    return Look(n, max(MIN_BRIGHTNESS, min(MAX_BRIGHTNESS, b)))


def _curve(v: int) -> float:
    for (x0, y0), (x1, y1) in zip(_CURVE, _CURVE[1:]):
        if v <= x1:
            return y0 + (y1 - y0) * (v - x0) / (x1 - x0)
    return float(_CURVE[-1][1])


@functools.lru_cache(maxsize=64)
def lut(lk: Look) -> tuple[int, ...]:
    """256 entries: the value out for a channel value in (night: for the largest channel of a colour)."""
    return tuple(round((_curve(v) if lk.red else v) * lk.brightness / 100) for v in range(256))


def colour(rgb: tuple[int, int, int], lk: Look) -> tuple[int, int, int]:
    t = lut(lk)
    if lk.red:
        return t[max(rgb)], 0, 0
    return t[rgb[0]], t[rgb[1]], t[rgb[2]]


def palette(pal: bytes, lk: Look) -> bytes:
    """A 768-byte picture palette through the filter."""
    if not lk.active:
        return pal
    return bytes(c for i in range(0, len(pal), 3) for c in colour((pal[i], pal[i + 1], pal[i + 2]), lk))


def image(img: Any, lk: Look) -> Any:
    """An RGB Pillow image through the filter (a new image; ``img`` itself when the look changes nothing)."""
    if not lk.active:
        return img
    from PIL import Image, ImageChops

    if img.mode != "RGB":
        img = img.convert("RGB")
    t = list(lut(lk))
    if not lk.red:
        return img.point(t * 3)
    r, g, b = img.split()
    m = ImageChops.lighter(ImageChops.lighter(r, g), b).point(t)
    zero = Image.new("L", img.size, 0)
    return Image.merge("RGB", (m, zero, zero))
