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


_OK = object()   # "not broken" (a token never equals it)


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
        # animation (#562, PixelBox.pixel_motion): per box, the time of the next frame and whether the last picture was a moving one
        self._next_at: list[float] = [0.0] * len(self.boxes)
        self._moving: list[bool] = [False] * len(self.boxes)
        self._wanted: list[bool] = [False] * len(self.boxes)          # the widget asks for motion (before option and scale)
        self._broken: list[Any] = [_OK] * len(self.boxes)             # token at which the box's motion failed: still until it changes
        self.motion = True                    # the display's option (set_motion)
        self.motion_scale = 1.0               # the pump's: 1 full, 0.5 half the frame rate, 0 still (overloaded link)
        self.max_fps = 10.0                   # the pump's picture rate: a box never moves faster
        self.motion_draws = 0                 # frames drawn for motion (tests, metrics)

    @property
    def exact(self) -> bool:
        """Every changed pixel is sent, unless a box shows a camera picture (its noise needs the tolerance; #774)."""
        return not any(it is not None and getattr(it[0], "pixel_noise", False) for it in self._items)

    def set_motion(self, on: bool) -> None:
        self.motion = bool(on)

    def set_motion_scale(self, scale: float) -> None:
        self.motion_scale = max(0.0, min(1.0, float(scale)))

    @property
    def animating(self) -> bool:
        """True while some box moves now."""
        return any(self._moving)

    @property
    def wants_motion(self) -> bool:
        """True while the display allows motion and some box asks for it, whatever the pump's scale is now: the pump's
        load may then be caused by motion, and slowing or stopping it is worth it (and worth undoing later)."""
        return self.motion and any(self._wanted)

    def _want(self, i: int, it: tuple | None, t: float) -> float:
        """Frames per second box ``i`` (item ``it``) moves at now: 0 unless the display allows motion and the widget
        asks; scaled by the pump's ``motion_scale``."""
        self._wanted[i] = False
        if it is None or not self.motion or self._broken[i] == it[3]:
            return 0.0
        fn = getattr(it[0], "pixel_motion", None)
        if fn is None:
            return 0.0
        try:
            v = float(fn(it[1], it[2], t))
        except Exception:  # noqa: BLE001 third-party code: no motion, not a dead pump
            log.exception("pixel_motion of %s failed; the box stays still until its state changes", type(it[0]).__name__)
            self._broken[i] = it[3]
            return 0.0
        if not v > 0:                                          # 0, negative or NaN
            return 0.0
        self._wanted[i] = True
        return min(v, self.max_fps) * self.motion_scale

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
            want = self._want(i, it, t)
            moving = want > 0
            due = t >= self._next_at[i] or self._next_at[i] - t > 10.0     # (a clock that jumped back: due)
            if moving and token == self._drawn[i] and self._out is not None:
                if not due:
                    continue                                # not due yet
                self.motion_draws += 1                      # a frame of motion: same token, a later time
            elif token == self._drawn[i] and self._moving[i] == moving and self._out is not None:
                continue
            # (a token change, a first picture, or a box that just started or stopped moving falls through)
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
                    if moving:                              # no red tile (and log line) per frame: still until the state changes
                        self._broken[i], moving = _tok, False
            self._canvas.paste(img, (x, y))
            self._drawn[i] = token
            self._moving[i] = moving
            if moving:
                self._next_at[i] = t + 1.0 / want
            self.draws += 1
            changed = True
        if changed or self._out is None:
            self._out = self._canvas.copy()
        return self._out
