"""The bars of the ``timeline`` widget as a pixel box (#543): the same rows and time span as the cells they cover,
one pixel column per slice of time, so a short incident keeps its place. Level is told by colour and by shape:
critical fills the row, unknown is three quarters and hatched, warning is half, ok is a thin line."""
from __future__ import annotations

from typing import Any

from ttywall.core import timeline as TL
from ttywall.plugins.base import PixelEnv

COLOURS = {0: ("state_ok", (0, 170, 0)), TL.WARN: ("state_warn", (255, 190, 60)), TL.CRIT: ("state_crit", (255, 85, 85)),
           TL.STALE: ("state_unknown", (170, 170, 170))}
HEIGHT = {TL.WARN: 0.5, TL.STALE: 0.75, TL.CRIT: 1.0}
MIN_STEP = 5.0


class TimelineBars:
    """``pixel_state`` takes the history of ``bars`` (a ``timelinewidget.Bars``) up to the next slice boundary, so the
    picture changes when an incident starts or ends and otherwise about once per two pixels of time."""

    def __init__(self, bars: Any) -> None:
        self.bars = bars
        self.model: tuple = ()

    def render(self, view: Any, canvas: Any, caps: Any) -> None:  # the text version is draw_timeline
        pass

    def pixel_state(self, view: Any, env: PixelEnv, now: float) -> Any:
        b = self.bars
        step = max(MIN_STEP, b.window / (b.w * 4))
        end = (int(now // step) + 1) * step
        start = end - b.window
        rows = []
        for key in b.keys:
            first = b.timeline.first_seen(key)
            rows.append((None if first is None else round(max(first - start, 0.0)),
                         tuple((round(x - start), round(y - start), lv)
                               for x, y, lv in b.timeline.segments(key, start, end))))
        self.model = tuple(rows)
        return ("timeline", round(end), round(b.window), self.model, env.colours)

    def render_pixels(self, view: Any, env: PixelEnv, w: int, h: int, now: float) -> Any:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (w, h), env.bg)
        d = ImageDraw.Draw(img)
        rows, window = self.model, self.bars.window
        colour = {lv: env.role(*c) for lv, c in COLOURS.items()}
        for i, (first, segs) in enumerate(rows):
            top, bottom = round(i * h / len(rows)), round((i + 1) * h / len(rows))
            pad = max(1, (bottom - top) // 8)
            y0, y1 = top + pad, max(bottom - pad, top + pad + 1)   # [y0, y1)
            if first is None:
                continue

            def px(t: float) -> int:
                return min(w, max(0, int(t / window * w)))

            line = max(1, (y1 - y0) // 6)
            mid = (y0 + y1 - line) // 2
            if px(first) < w:
                ok = tuple(c // 2 for c in colour[0])
                d.rectangle((px(first), mid, w - 1, mid + line - 1), fill=ok)
            for a, b, lv in sorted(segs, key=lambda s: TL.RANK[s[2]]):   # the worst on top
                x0 = min(px(a), w - 2)
                x1 = max(px(b), x0 + 2)                                  # a short incident stays visible
                y = y1 - max(1, round((y1 - y0) * HEIGHT[lv]))
                d.rectangle((x0, y, x1 - 1, y1 - 1), fill=colour[lv])
                if lv == TL.STALE:
                    for x in range(x0, x1):
                        for yy in range(y + (-x - y) % 4, y1, 4):
                            d.point((x, yy), fill=env.bg)
        return img
