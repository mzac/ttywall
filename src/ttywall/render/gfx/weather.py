"""Graphics scene ``weather`` (#599): a whole page of weather drawn like the approved design mockups
(``docs/design/weather-mockup.png`` and ``-pro.png``), in two styles: ``dashboard`` (``wxdash.py``) and ``pro``
(``wxpro.py``). Page option ``graphics: {scene: weather, style, source, forecast, title, ...}`` (rules in
``core/weatheropts.py``).

All values come from the weather data contract (``plugins/_weather.py``) of the page's ``source`` (and ``forecast``
source) through ``weatherdata.py``; the scene never sees a source, only facts (``set_data``). The picture is drawn in a
reference frame of 1920 x 1080 and scaled to the display: it is centred and keeps its proportions, below a minimum size
a "display too small" picture replaces it.

Cost: the static picture (cards, header, clock) is drawn at 3x supersampling by a helper thread when its data or the minute
changes, and the frames in between are that picture again; only the windsock moves (a small RGBA overlay at 6 fps,
``set_motion`` / ``set_motion_scale``: a display with ``motion: off`` and a link that is too slow get the still sock).
Like every scene the picture is true colour in the client's own pixel format."""
from __future__ import annotations

import logging
import threading
from typing import Any, Mapping, Sequence

from PIL import Image, ImageDraw

from ttywall.render.gfx import wxcanvas as K
from ttywall.core.weatheropts import SPANS
from ttywall.render.gfx import weatherdata as D
from ttywall.render.gfx.scene import font, scene_colours

log = logging.getLogger(__name__)
RGB = tuple[int, int, int]
MIN_W, MIN_H = 480, 270              # below this the page is not readable: a notice instead
SOCK_FPS = 6.0
SOCK_STEP = 0.6                      # radians of flutter phase a frame
STYLES = ("dashboard", "pro")


def _module(style: str) -> Any:
    if style == "pro":
        from ttywall.render.gfx import wxpro
        return wxpro
    from ttywall.render.gfx import wxdash
    return wxdash


class WeatherScene:
    night = False           # the red night look (#799)
    truecolour = True
    exact = True            # drawn, no camera noise: every changed pixel is sent (#774)

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", style: str = "dashboard", source: str = "", forecast: str = "",
                 title: str = "", tz: str = "UTC", hour_format: str = "24h", latitude: float | None = None,
                 longitude: float | None = None, alerts: bool = True, forecast_label: str = "", wind_warn: float | None = None,
                 wind_alarm: float | None = None, hours: int = 24, units: Sequence[str] = (), tc: Sequence = (), **_ignored: Any) -> None:
        self.size = (max(16, int(w)), max(16, int(h)))
        self.fmt, self.style = fmt, style if style in STYLES else "dashboard"
        self.mod = _module(self.style)
        self.tc = scene_colours(tc)
        self.alerts = bool(alerts)
        self.opts = {"title": title, "tz": tz, "hour_format": hour_format, "latitude": latitude, "longitude": longitude,
                     "forecast_label": forecast_label, "wind_warn": wind_warn, "wind_alarm": wind_alarm, "units": tuple(units)}
        self.default_span = int(hours) if int(hours) in SPANS else 24
        self.span = self.default_span                  # hours of history the graphs show (the display's keys change it, #623)
        self.alert = (0, 0, False, 0)
        self.flash = False
        self._banner: tuple = ()
        self._help: tuple | None = None
        self._hints: tuple = ((), "", "")
        # the data (set under the pump's lock by the feeder)
        self._facts: Mapping[str, Any] = {}
        self._fc_facts: Mapping[str, Any] | None = None
        self._version = 0
        # motion
        self.motion = True
        self.motion_scale = 1.0
        self.max_fps = 15.0
        self.motion_draws = 0
        # picture state
        self.too_small = self.size[0] < MIN_W or self.size[1] < MIN_H
        self._bar = -1
        self._set_geometry(0)
        self._base: Image.Image | None = None
        self._base_key: Any = None
        self._base_data: dict | None = None
        self._building: threading.Thread | None = None
        self._build_lock = threading.Lock()
        self._ready: tuple[Any, Image.Image, dict] | None = None
        self._sock: tuple[int, Image.Image] | None = None       # (step, composed overlay)
        self._out: Image.Image | None = None
        self._out_key: Any = None
        self.builds = 0

    def _bar_height(self) -> int:
        """Height of the key bar strip (as drawn by ``ClockScene._draw_hints``) plus the alert border under it."""
        h = self.size[1]
        fs = max(13, min(26, round(h / 40)))
        return round(fs * 1.75) + 6 + (max(2, h // 160) if self.alerts else 0)

    def _set_geometry(self, bar: int) -> None:
        """Fit the picture into the display above a key bar of ``bar`` pixels (0: the whole display), centred."""
        if bar == self._bar:
            return
        self._bar = bar
        w, h = self.size[0], max(16, self.size[1] - bar)
        s = min(w / K.REF_W, h / K.REF_H)
        self.scale = s
        self.pic = (max(1, round(K.REF_W * s)), max(1, round(K.REF_H * s)))
        self.off = ((w - self.pic[0]) // 2, (h - self.pic[1]) // 2)
        self._sock = None

    # ---- inputs (called under the pump lock) -------------------------------------------------------------------------
    def palette(self) -> bytes:
        return bytes(768)

    def set_alert(self, crit: int, warn: int, muted: bool = False, *, flash: bool = True, unknown: int = 0) -> None:
        self.alert = (int(crit), int(warn), bool(muted), int(unknown))
        self.flash = bool(flash)

    def set_hints(self, items: Any = (), note: str = "", message: str = "") -> None:
        self._hints = (tuple(items), str(note), str(message))

    def set_help(self, rows: Any = None) -> None:
        self._help = tuple(rows) if rows else None

    def set_banner(self, banner: tuple = ()) -> None:
        self._banner = tuple(banner) if banner else ()

    def set_span(self, hours: int | None) -> None:
        """The span of the graphs this display chose (None: the page's)."""
        h = self.default_span if hours is None or hours not in SPANS else int(hours)
        if h != self.span:
            self.span = h
            self._version += 1

    def set_motion(self, on: bool) -> None:
        self.motion = bool(on)

    def set_motion_scale(self, scale: float) -> None:
        self.motion_scale = max(0.0, min(1.0, float(scale)))

    @property
    def wants_motion(self) -> bool:
        """True while the display allows motion and the picture has a windsock."""
        return self.motion and self._sock_spec() is not None

    def set_data(self, facts: Mapping[str, Any] | None, fc_facts: Mapping[str, Any] | None = None) -> None:
        """The facts of the page's source (and of the forecast source). Called when they changed."""
        self._facts = dict(facts or {})
        self._fc_facts = None if fc_facts is None else dict(fc_facts)
        self._version += 1

    # ---- drawing ---------------------------------------------------------------------------------------------------------
    def _bucket(self, t: float) -> int:
        """The static picture shows the clock to the minute (dashboard) or the age of the observation to ten seconds (pro)."""
        return int(t // (10 if self.style == "pro" else 60))

    def _data(self, t: float) -> dict:
        o = dict(self.opts, hours=self.span)
        return self.mod.make_data(D.window_facts(self._facts, self.span), self._fc_facts, t, o)

    def _draw_base(self, d: dict, k: Any, geom: tuple | None = None) -> Image.Image:
        """The whole static picture at the display's size (letterboxed above the key bar, if any)."""
        scale, pic_size, off = geom or (self.scale, self.pic, self.off)
        ss = 3 if scale <= 1.01 else 2
        c = K.C(scale=scale * ss / K.SS)         # canvas at ss x supersampling
        self.mod.draw_static(c, d, log)
        pic = c.done(*pic_size)
        out = Image.new("RGB", self.size, K.BG)
        out.paste(pic, off)
        return out

    def _start_build(self, t: float, key: Any) -> None:
        d = self._data(t)
        geom = (self.scale, self.pic, self.off)      # taken now: the bar may come or go while the thread draws

        def work() -> None:
            try:
                img = self._draw_base(d, key, geom)
                with self._build_lock:
                    self._ready = (key, img, d)
            except Exception:   # noqa: BLE001 a bug in a card must not stop the pump: keep the last picture
                log.exception("weather picture failed")
                with self._build_lock:
                    self._ready = (key, self._base or Image.new("RGB", self.size, K.BG), d)

        self._building = threading.Thread(target=work, name="weather-pic", daemon=True)
        self._building.start()

    def _busy(self) -> bool:
        th = self._building
        return th is not None and th.is_alive()

    def _sock_spec(self) -> tuple[float, float, float] | None:
        d = self._base_data
        if d is None:
            return None
        try:
            return self.mod.sock_spec(d)
        except Exception:   # noqa: BLE001
            return None

    def _sock_overlay(self, step: int) -> tuple[Image.Image, tuple[int, int]] | None:
        spec = self._sock_spec()
        if spec is None or self._base_data is None:
            return None
        if self._sock is not None and self._sock[0] == step:
            return self._sock[1], self._sock_xy
        px, gy, ty = spec
        x0, y0 = int(px) - 250, int(ty) - 36
        w, h = 500, int(gy - ty) + 36 + 64
        ss = 3 if self.scale <= 1.01 else 2
        c = K.C(scale=self.scale * ss / K.SS, origin=(x0, y0), size=(w, h), alpha=True)
        d = self._base_data
        K.windsock(c, px, gy, ty, d["wind"], d["dir"] if d["dir"] is not None else 270.0, d["gust"], d["lull"],
                   phase=step * SOCK_STEP)
        sx = self.pic[0] / K.REF_W
        sy = self.pic[1] / K.REF_H
        ox, oy = self.off[0] + round(x0 * sx), self.off[1] + round(y0 * sy)
        ow, oh = round((x0 + w) * sx) - round(x0 * sx), round((y0 + h) * sy) - round(y0 * sy)
        self._sock_xy = (ox, oy)
        img = c.done(max(1, ow), max(1, oh))
        self._sock = (step, img)
        return img, self._sock_xy

    _sock_xy: tuple[int, int] = (0, 0)

    def _sock_step(self, t: float) -> int:
        if not self.motion or self.motion_scale <= 0:
            return 0
        return int(t * SOCK_FPS * self.motion_scale) % 1000 + 1

    # ---- frames ----------------------------------------------------------------------------------------------------------
    def render(self, t: float) -> Image.Image:
        if self.too_small:
            return self._notice()
        self._set_geometry(self._bar_height() if any(self._hints) else 0)
        key = (self._version, self._bucket(t), self._bar)
        with self._build_lock:
            ready, self._ready = self._ready, None
        if ready is not None:
            self._base_key, self._base, self._base_data = ready
            self._sock = None
        if self._base is None:                   # the first picture: wait for it (the scene is useless before)
            self._start_build(t, key)
            th = self._building
            if th is not None:
                th.join()
            with self._build_lock:
                ready, self._ready = self._ready, None
            if ready is not None:
                self._base_key, self._base, self._base_data = ready
        elif key != self._base_key and not self._busy():
            self._start_build(t, key)
        base = self._base
        assert base is not None
        step = self._sock_step(t)
        if step:
            self.motion_draws += 1
        same = self._base_key is not None and self._base_key[-1] == self._bar   # the sock fits the picture under it
        ov = self._sock_overlay(step) if same else None
        border = self._border(t)
        bkey = (self._banner[:5], int(t) % 2 if self._banner and self._banner[3] else 0) if self._banner else None
        okey = (id(base), step, border, bkey, self._help, self._hints)
        if self._out is not None and okey == self._out_key:
            return self._out
        out = base.copy()
        if ov is not None:
            img, xy = ov
            out.paste(img.convert("RGB"), xy, img.getchannel("A"))
        w, h = self.size
        if border is not None:
            bt = max(2, h // 160)
            d = ImageDraw.Draw(out)
            for i in range(bt):
                d.rectangle([i, i, w - 1 - i, h - 1 - i], outline=border)
            if self.night and not self.alert[0]:
                from ttywall.render.gfx.studioclock import dash_border
                dash_border(d, self.size, max(2, h // 160))
        from ttywall.render.gfx.studioclock import ClockScene

        if bkey is not None:
            ClockScene._draw_banner(self, out, bkey[1])  # type: ignore[arg-type]
        if self._help:
            ClockScene._draw_help(self, out)  # type: ignore[arg-type]
        if any(self._hints):
            ClockScene._draw_hints(self, out)  # type: ignore[arg-type]
        self._out, self._out_key = out, okey
        return out

    def _border(self, t: float) -> RGB | None:
        if not self.alerts:
            return None
        from ttywall.render.gfx.studioclock import ClockScene

        return ClockScene._border_colour(self, t)  # type: ignore[arg-type]

    def _notice(self) -> Image.Image:
        if self._out is None:
            img = Image.new("RGB", self.size, K.BG)
            d = ImageDraw.Draw(img)
            f = font(max(10, min(28, self.size[1] // 8)), True)
            d.text((self.size[0] // 2, self.size[1] // 2), "display too small", font=f, fill=K.SOFT, anchor="mm")
            self._out = img
        return self._out
