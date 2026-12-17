"""``LayerScene``: the pictures of the pixel boxes of a text page (docs/design/cameras.md 2.6, #149). One picture the
size of the framebuffer of which only the boxes exist (black elsewhere); the encoder is told to send only inside
them. ``render(t)`` returns THE SAME OBJECT while no box's token changed, and a new image otherwise, so a quiet page
costs nothing. Pillow only; runs in the gfx worker thread, where widgets draw (``PixelBox.render_pixels``: no I/O)."""
from __future__ import annotations

import logging
from typing import Any, Sequence

from PIL import Image, ImageDraw

from ttywall.render.gfx.scene import font

log = logging.getLogger("ttywall.gfx")

Box = tuple[int, int, int, int]


def _error_tile(w: int, h: int, what: str) -> Image.Image:
    img = Image.new("RGB", (max(1, w), max(1, h)), (40, 10, 10))
    ImageDraw.Draw(img).text((w // 2, h // 2), what, font=font(13), fill=(235, 120, 100), anchor="mm")
    return img


class LayerScene:
    truecolour = True
    layer = True

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", boxes: Sequence[Box] = (), **_ignored: Any) -> None:
        self.size = (w, h)
        self.fmt = fmt
        self.boxes: list[Box] = [tuple(b) for b in boxes]       # type: ignore[misc]
        self._items: list[tuple | None] = [None] * len(self.boxes)   # (widget, view, env, token) per box
        self._drawn: list[Any] = [None] * len(self.boxes)            # token of the picture now in the canvas
        self._canvas = Image.new("RGB", self.size, (0, 0, 0))
        self._out: Image.Image | None = None
        self.draws = 0                                                # pictures drawn by widgets (tests, metrics)

    def set(self, items: Sequence[tuple | None]) -> None:
        """``items[i]`` = ``(widget, view, env, token)`` for ``boxes[i]`` (None: nothing to draw there). Called from the
        render pass with the marks of the page; a list of another length is ignored (the pump is replaced then)."""
        if len(items) == len(self.boxes):
            self._items = list(items)

    def palette(self) -> bytes:  # noqa: D401 - never asked: a true-colour scene
        return b""

    def set_alert(self, *a: Any, **k: Any) -> None:  # the page's text carries the alert border
        pass

    def render(self, t: float) -> Image.Image:
        changed = self._out is None
        for i, (x, y, w, h) in enumerate(self.boxes):
            it = self._items[i]
            token = it[3] if it is not None else None
            if token == self._drawn[i] and not (self._out is None):
                continue
            if it is None:
                img = Image.new("RGB", (w, h), (0, 0, 0))
            else:
                widget, view, env, _tok = it
                try:
                    img = widget.render_pixels(view, env, w, h, t)
                    if img.mode != "RGB":
                        img = img.convert("RGB")
                    if img.size != (w, h):
                        img = img.resize((w, h), Image.Resampling.BILINEAR)
                except Exception:  # noqa: BLE001 a widget is third-party code: its failure is a red tile, not a dead pump
                    log.exception("pixel box %s failed", type(widget).__name__)
                    img = _error_tile(w, h, "pixel box error")
            self._canvas.paste(img, (x, y))
            self._drawn[i] = token
            self.draws += 1
            changed = True
        if changed or self._out is None:
            self._out = self._canvas.copy()
        return self._out
