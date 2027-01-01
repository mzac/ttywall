"""The ``ais.chart`` box (#789): the vessel list as text, and on graphics displays the chart of the ships page
(``render/gfx/ships.py``). Not for navigation."""
from __future__ import annotations

import threading
from typing import Any, Mapping

from ttywall.plugins._adsb import home_of
from ttywall.plugins._ais import ListWidget

RANGES = ("auto", 0.5, 1, 2, 5, 10, 20, 40)
CACHE: dict[str, str | None] = {"dir": None}          # the map cache of the data directory, set by the viewers


class ChartWidget(ListWidget):
    """``list`` as text; on graphics displays a north-up chart of the vessels. Options: ``title``, ``range``,
    ``offset``, ``map``, ``rings``, ``labels``, ``pixels``."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "title": {"type": "string", "maxLength": 40, "title": "Name of the water"},
        "range": {"enum": list(RANGES), "default": 1, "title": "Range (nm or km)"},
        "offset": {"type": "string", "maxLength": 32, "title": "Chart centre from the observer",
                   "description": 'Bearing and distance, e.g. "135 2.5"; empty: the observer'},
        "map": {"enum": ["detailed", "coarse", "none"], "default": "detailed", "title": "Map"},
        "rings": {"type": "boolean", "default": True, "title": "Range rings"},
        "labels": {"enum": ["all", "moving", "watch", "off"], "default": "all", "title": "Names"},
        "overpass_url": {"type": "string", "maxLength": 512, "pattern": "^https?://", "title": "Own Overpass server"},
        "map_file": {"type": "string", "maxLength": 512, "title": "Map file instead of a download"},
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Picture on graphics displays"}}}
    pixel_min = (40, 13)                              # about 320 x 200 pixels; smaller: the list

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = dict(options or {})
        super().__init__()
        px = o.pop("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self.chart_options = o
        self._model: Any = None
        self._area: Any = None
        self._chart: Any = None                       # the ground and the label places of the last picture
        self._lock = threading.Lock()                 # displays draw in threads of their own

    def _options(self, env: Any) -> dict[str, Any]:
        from ttywall.core import shipsopts

        try:
            o = shipsopts.normalise({**self.chart_options, "source": env.source or "ais"}, env.timezone)
        except ValueError:                            # a bad offset: the box's own picture without it
            o = shipsopts.normalise({"source": env.source or "ais"}, env.timezone)
        return o

    def _read(self, view: Any, env: Any, now: float) -> tuple[Any, dict[str, Any]]:
        from dataclasses import replace

        from ttywall.render import shipsmodel

        o = self._options(env)
        rng = None
        if o["range"] == "auto" and "tracks" in view.facts:
            rng = shipsmodel.wanted_range(view, o)
        m = shipsmodel.build(view, now, o, rng)
        # the box shows no clock, header, ages or pulse: what it does not show must not redraw it
        focus = None if m.focus is None else replace(m.focus, age_s=0)
        return replace(m, clock="", weekday="", date="", info="", strip="", pills=(), movements=(), distress=(),
                       focus=focus, phase=0), o

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or "tracks" not in view.facts:
            return None
        self._model, o = self._read(view, env, now)
        a = self._area
        return (self._model, tuple(sorted(o.items())), home_of(env.source),
                None if a is None else (a.state == "failed", None if a.store is None else a.store.built))

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx import shipsmap
        from ttywall.render.gfx.geo import Proj
        from ttywall.render.gfx.osmmap import area_for
        from ttywall.render.gfx.ships import Chart, box_picture

        m, o = self._read(view, env, now)
        m = self._model or m
        home = home_of(env.source)
        area = None
        if home is not None and o["map"] == "detailed":
            area = self._area = area_for(Proj(*home).inv(*m.offset), url=o["overpass_url"] or None,
                                         file=o["map_file"] or None, cache_dir=CACHE["dir"],
                                         marine=shipsmap.reach_for(m.range * m.unit_km, 930 / 422))
        with self._lock:
            if self._chart is None:
                self._chart = Chart()
            return box_picture(m, o, area, home, w, h, self._chart)
