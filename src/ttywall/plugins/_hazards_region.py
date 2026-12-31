"""The ``hazards.region`` widget (#540): the text version of the earthquake map page. Kept apart from the plugin because
it reads the map page's model (``render/quakemodel.py``)."""
from __future__ import annotations

from typing import Mapping

from ttywall.core import quakeopts
from ttywall.plugin_api import Canvas, Column, Severity, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_GREY, C_WHITE, SEV_FG, Cell, draw_table, fmt_age, notice
from ttywall.render import quakemodel

REGION_COLUMNS = (
    Column("MAG", 4, 10, "r"),
    Column("AGE", 3, 7, "r"),
    Column("PLACE", 10, 3),
)


class RegionWidget:
    """The quakes of a map region, newest first: the text version of the earthquake map page. No distances, and the
    list does not depend on the location secret. Options: ``region``, ``max`` (rows)."""

    size_hints = SizeHints((32, 4), (80, 20), None, "both")
    shows_credit = False    # USGS, public domain: the source's credit is for GDACS
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "region": {"enum": list(quakeopts.REGIONS), "default": "world", "title": "Region"},
        "max": {"type": "integer", "minimum": 1, "maximum": 100, "title": "Most rows"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.region = str(o.get("region") or "world")
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = quakemodel.model(view, self.region)
        if m.reason:
            notice(canvas, view, m.reason)
            return
        label = quakeopts.REGIONS[self.region if self.region in quakeopts.REGIONS else "world"][0]
        if not m.quakes:
            notice(canvas, view, f"no earthquakes: {label}")
            return
        rows = []
        for q in m.quakes[: self.max] if self.max else m.quakes:
            sev = Severity.parse(q.level)
            rows.append((Cell(f"{q.mag:.1f}", SEV_FG.get(sev, C_GREY), sev >= Severity.WARN),
                         Cell(fmt_age(view.now - q.at), C_GREY), Cell(q.place or "-", C_WHITE)))
        draw_table(canvas, REGION_COLUMNS, rows)
