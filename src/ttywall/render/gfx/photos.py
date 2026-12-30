"""The photo page (scene ``photos``, #905): one photo, whole on a background (``fit``) or filling the screen (``fill``).
The pictures come from the ``PhotoHub`` (memory only); this scene keeps nothing but the composed picture it shows."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Hashable
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFilter

from ttywall.core.state import SourceState
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.pagekit import PageScene
from ttywall.render.gfx.scene import font

MAX_CROP = 0.3                    # fill: more of the photo than this is never cut away (then it is shown whole)
MAT, MAT_LINE = (52, 49, 44), (160, 152, 136)
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


def _scaled(img: Image.Image, w: int, h: int) -> Image.Image:
    size = (max(1, w), max(1, h))
    return img if img.size == size else img.resize(size, Image.Resampling.BICUBIC, reducing_gap=2.0)


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    """Exactly w x h, filled: the overflow is cut, a little more at the bottom than at the top (heads are high). The
    part is cut out while it is scaled, so a very long strip costs no memory."""
    iw, ih = img.size
    s = max(w / iw, h / ih)
    cw, ch = min(iw, w / s), min(ih, h / s)
    x, y = (iw - cw) / 2, (ih - ch) * 0.4
    return img.resize((max(1, w), max(1, h)), Image.Resampling.BICUBIC, box=(x, y, x + cw, y + ch), reducing_gap=2.0)


def lost_by_filling(iw: int, ih: int, w: int, h: int) -> float:
    """The share of the photo ``fill`` would cut away."""
    a, b = iw / ih, w / h
    return 1.0 - min(a, b) / max(a, b)


def compose(img: Image.Image, w: int, h: int, layout: str = "fit", background: str = "blur") -> Image.Image:
    if layout == "fill" and lost_by_filling(*img.size, w, h) <= MAX_CROP:
        return _cover(img, w, h)
    margin = max(4, round(min(w, h) * 0.06)) if background == "mat" else 0
    s = min((w - 2 * margin) / img.size[0], (h - 2 * margin) / img.size[1])
    pw, ph = max(1, round(img.size[0] * s)), max(1, round(img.size[1] * s))
    x, y = (w - pw) // 2, (h - ph) // 2
    if background == "blur" and (x > 1 or y > 1):
        small = _cover(img, max(8, w // 16), max(8, h // 16)).filter(ImageFilter.GaussianBlur(2.5))
        out = small.point(lambda v: v * 2 // 5).resize((w, h), Image.Resampling.BILINEAR)
    else:
        out = Image.new("RGB", (w, h), MAT if background == "mat" else (0, 0, 0))
    out.paste(_scaled(img, pw, ph), (x, y))
    if background == "mat":
        gap, line = max(2, margin // 4), max(1, h // 540)
        ImageDraw.Draw(out).rectangle([x - gap, y - gap, x + pw - 1 + gap, y + ph - 1 + gap], outline=MAT_LINE,
                                      width=line)
    return out


def _pill(out: Image.Image, text: str, corner: str, size: int, fill: tuple = (0, 0, 0), ink: tuple = wx.TXT) -> None:
    """A small label in a corner: ``t``/``b`` + ``l``/``r``."""
    d = ImageDraw.Draw(out)
    f = font(size, True)
    pad = size // 2
    tw, th = round(d.textlength(text, font=f)) + 2 * pad, size + pad + 4
    edge = max(6, size)
    x = edge if corner[1] == "l" else out.size[0] - edge - tw
    y = edge if corner[0] == "t" else out.size[1] - edge - th
    d.rounded_rectangle([x, y, x + tw, y + th], radius=th // 3, fill=fill)
    d.text((x + tw / 2, y + th / 2), text, font=f, fill=ink, anchor="mm")


class PhotosScene(PageScene):
    def __init__(self, w: int, h: int, *, layout: str = "fit", background: str = "blur", caption: str = "none",
                 tz: str = "UTC", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.layout, self.background, self.caption, self.tz = layout, background, caption, tz
        self.state: Any = None
        self._frame: Any = None

    def set_photos(self, state: Any) -> None:
        """The hub's ``PhotoState`` of this page (None: there is no such source)."""
        self.state = state
        self._model_key = None

    def _when(self, epoch: float) -> datetime:
        try:
            return datetime.fromtimestamp(epoch, ZoneInfo(self.tz))
        except (KeyError, ValueError, OverflowError, OSError):
            return datetime.fromtimestamp(0, ZoneInfo("UTC"))

    def model(self, view: Any, t: float) -> Hashable:
        state = self.state
        frame = state.frame if state is not None else None
        self._frame = frame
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
            return (None, note, chip, "", False)
        caption = ""
        if self.caption == "date" and frame.photo.taken:
            when = self._when(frame.photo.taken)
            caption = f"{MONTHS[when.month - 1]} {when.year}"
        return (frame.seq, "", chip, caption, frame.new)

    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        _seq, note, chip, caption, new = model
        w, h = self.size[0], max(16, self.size[1] - bar)
        out = Image.new("RGB", self.size, (0, 0, 0))
        area = Image.new("RGB", (w, h), (0, 0, 0))
        size = max(12, min(w, h) // 36)
        if self._frame is not None:
            area = compose(self._frame.image, w, h, self.layout, self.background)
        else:
            ImageDraw.Draw(area).text((w // 2, h // 2), note, font=font(size * 2, True), fill=wx.SOFT, anchor="mm")
        if new:
            _pill(area, "NEW", "tl", size, fill=wx.AMBER, ink=(18, 10, 6))
        if chip:
            _pill(area, chip, "bl", size, ink=wx.AMBER)
        if caption:
            _pill(area, caption, "br", size)
        out.paste(area, (0, 0))
        self.builds += 1
        return out

    def render(self, t: float) -> Image.Image:
        if self.state is not None and self.state.frame is not self._frame:
            self._model_key = None          # a cut must not wait for the next whole second
        return super().render(t)
