"""The picture of the ``transit.board`` box (#742): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/transit.py``; the values come from ``render/transitmodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import transitmodel


class PixelBoard:
    """Mixin of the board widget: ``pixel_state`` and ``render_pixels``. Options read: ``max``, ``stop``/``stops``,
    ``pixels``, ``hour_format``."""

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self.hour_format = "12h" if o.get("hour_format") == "12h" else "24h"
        self._board: Any = None

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._board = self._read(view, env, now)
        return (self._board, self.max)  # type: ignore[attr-defined]

    def _read(self, view: Any, env: Any, now: float) -> Any:
        return transitmodel.board(view, now, tz=env.timezone, hour_format=self.hour_format,
                                  stops=self.stops)  # type: ignore[attr-defined]

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.transit import box_picture

        return box_picture(self._board or self._read(view, env, now), w, h, self.max)  # type: ignore[attr-defined]
