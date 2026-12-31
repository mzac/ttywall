"""The picture of the ``tides.board`` box (#786): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/tides.py``; the values come from ``render/tidesmodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping


class BoardPicture:
    """Mixin of the board widget: ``pixel_state`` and ``render_pixels``. Options read: ``hour_format``, ``units``,
    ``pixels``. Times are the station's."""

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self.units = str(o.get("units", "inherit"))
        self._model: Any = None

    def _read(self, view: Any, now: float) -> Any:
        from ttywall.render import tidesmodel

        return tidesmodel.build(view, now, {"tz": "", "hour_format": self.hour_format,  # type: ignore[attr-defined]
                                            "units": self.units})

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = self._read(view, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.tides import box_picture

        return box_picture(self._model or self._read(view, now), w, h)
