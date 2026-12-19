"""Scene interface of graphics pages and the bundled font. A scene is a closed form of time: ``render(t)`` depends
on the scene's data and ``t`` only, never on which frames were rendered before (frames can be dropped freely and
any picture can be a key picture). The one exception is documented where it occurs (label slots, radar)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageFont

FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"
FONT_REGULAR = FONT_DIR / "DejaVuSansMono.ttf"
FONT_BOLD = FONT_DIR / "DejaVuSansMono-Bold.ttf"


# the scenes' own accent colours; a theme (themes.Theme.scene_colours, #404) replaces the ones it names
SCENE_DEFAULTS = {"crit": (235, 64, 52), "warn": (255, 176, 0), "ok": (60, 200, 90), "info": (90, 140, 220),
                  "cyan": (53, 214, 255)}


def scene_colours(tc: object = ()) -> dict[str, tuple[int, int, int]]:
    """``SCENE_DEFAULTS`` with the theme's colours (``tc``: pairs name, rgb; empty = the default look) laid over them.
    Also ``flash_hi`` / ``flash_lo`` when the theme gave them (else absent)."""
    out: dict = dict(SCENE_DEFAULTS)
    out.update({k: tuple(v) for k, v in (tc or ())})  # type: ignore[attr-defined]
    return out


@lru_cache(maxsize=64)
def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_BOLD if bold else FONT_REGULAR), size)


class Scene(Protocol):
    size: tuple[int, int]

    def palette(self) -> bytes:
        """768 bytes RGB, indices 0..255 of the pictures."""

    def render(self, t: float) -> Image.Image:
        """Picture at time ``t`` (epoch seconds): mode ``L``, ``size``, one palette index per pixel, equal colours
        on the client's pixel format already folded."""

    def set_alert(self, crit: int, warn: int, muted: bool = False) -> None:
        """What every page shows: header counts and a border in the alert colour."""
