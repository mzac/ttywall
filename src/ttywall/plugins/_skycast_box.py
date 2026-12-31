"""The pictures of the ``skycast.now``, ``hours`` and ``outlook`` boxes (#896): the ``PixelBox`` half of the widgets,
drawn on graphics displays (``render/gfx/skycast.py``; the values come from ``render/skycastmodel.py``)."""
from __future__ import annotations

from typing import Any

from ttywall.render import skycastmodel


class _PixelSky:
    """Mixin of a ``skycast`` widget: ``pixel_state`` and ``render_pixels``. The token is the model of the picture, so it
    changes only with the picture; None (the text is drawn) without a forecast or with ``pixels: off``."""

    pixels = "auto"
    pixel_credit = True     # every picture names the providers itself: no credit on the border too (INTERFACES 30.1)
    _model: Any = None

    def _build(self, view: Any, env: Any, now: float) -> Any:
        raise NotImplementedError

    def _picture(self, model: Any, w: int, h: int) -> Any:
        raise NotImplementedError

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or "hourly" not in view.facts:
            return None
        self._model = self._build(view, env, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        return self._picture(self._model or self._build(view, env, now), w, h)


class PixelHours(_PixelSky):
    pixel_min = (48, 5)     # cells inside the border; smaller boxes keep the text

    def _build(self, view: Any, env: Any, now: float) -> Any:
        return skycastmodel.hours(view, now, server_tz=env.timezone, twelve=self.twelve(view))

    def _picture(self, model: Any, w: int, h: int) -> Any:
        from ttywall.render.gfx.skycast import hours_picture

        return hours_picture(model, w, h)


class PixelNow(PixelHours):
    pixel_min = (40, 5)

    def _build(self, view: Any, env: Any, now: float) -> Any:
        return skycastmodel.hours(view, now, server_tz=env.timezone, twelve=self.twelve(view), count=1)

    def _picture(self, model: Any, w: int, h: int) -> Any:
        from ttywall.render.gfx.skycast import now_picture

        return now_picture(model, w, h)


class PixelOutlook(_PixelSky):
    pixel_min = (52, 5)     # three short phrases side by side

    def _build(self, view: Any, env: Any, now: float) -> Any:
        return skycastmodel.outlook(view, self, now)

    def _picture(self, model: Any, w: int, h: int) -> Any:
        from ttywall.render.gfx.skycast import outlook_picture

        return outlook_picture(model, w, h)
