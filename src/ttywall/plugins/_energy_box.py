"""The picture of the ``flow`` box of the energy sources (#743): the ``PixelBox`` half of the widget, drawn on graphics
displays (``render/gfx/energy.py``; the values come from ``render/energymodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import energymodel


class PixelFlow:
    """Mixin of the flow widget: ``pixel_state`` and ``render_pixels``. Option read: ``pixels``."""

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self._model: Any = None

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = energymodel.read(view, now, tz=env.timezone)
        m = self._model
        return (m.state, m.reason, m.clock, m.now, m.today, m.day.peak, m.day.peak_signed)

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.energy import box_picture

        return box_picture(self._model or energymodel.read(view, now, tz=env.timezone), w, h)
