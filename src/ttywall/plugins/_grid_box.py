"""The picture of the ``gridmix.mix`` box (#809): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/gridmix.py``; the values come from ``render/gridmixmodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping


class MixPicture:
    """Mixin of the mix widget: ``pixel_state`` and ``render_pixels``. Options read: ``hour_format``, ``pixels``. Times
    are the region's."""

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self.hour_format = str(o.get("hour_format", "24h"))
        self._model: Any = None

    def _read(self, view: Any, now: float) -> Any:
        from ttywall.render import gridmixmodel

        return gridmixmodel.build(view, now, {"tz": "", "server_tz": view.tz, "hour_format": self.hour_format})

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = self._read(view, now // 300 * 300)          # the "now" line moves every 5 minutes
        return None if self._model.hero is None else self._model       # no mix: the text says why

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.gridmix import box_picture

        return box_picture(self._model or self._read(view, now), w, h)
