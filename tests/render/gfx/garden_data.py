"""Synthetic data of the Field and garden page (#817): an invented garden in May, built by the plugin from the fake
Open-Meteo. Used by the scene tests and ``scripts/gfx-screenshots.py``."""
from __future__ import annotations

from datetime import date
from typing import Any

from tests.plugins.fakes import garden as fake
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins import _garden as G
from ttywall.plugins.garden import GardenPlugin
from ttywall.plugins.base import Context

NOW = fake.NOW
OPTIONS = {"source": "garden", "title": "", "server_tz": "UTC", "hour_format": "24h", "alerts": True}


def view(now: float = NOW, state: SourceState = SourceState.FRESH, error: str = "", night_low: float = 4.0,
         facts: dict | None = None, today: Any = None, **config: Any) -> SourceView:
    cfg = {"name": "Example Allotments", "dry_below": 16, "wet_above": 30, "water_deficit": 10,
           "sensors": [{"layer": "3-9", "value": "moisture", "source": "probe", "fact": "value"}], **config}
    known = {("probe", "value"): 16.0, **(facts or {})}
    ctx = Context("garden", {"id": "garden", "type": "garden", **cfg}, publish=lambda s: None,
                  set_status=lambda s, e=None: None, interval=1800.0, fact_lookup=lambda s, k: known.get((s, k)))
    day = today or fake.TODAY
    data = G.parse_forecast(fake.forecast(list(G.HOURLY), list(G.DAILY), 7, 4, day, night_low))
    past = {}
    for start, end in ((date(2026, 3, 1), date(2026, 7, 11)), (date(2027, 3, 1), date(2027, 5, 11))):
        past.update(G.parse_archive(fake.archive(start, end)))
    data.update(air=14.2, read=NOW - 1200, past=past, past_error="")
    snap = GardenPlugin(now=lambda: now).build(ctx, data)
    return SourceView("garden", snap.items, snap.facts, SourceStatus(state=state, last_ok=now, last_error=error), now)


def stale() -> SourceView:
    return view(state=SourceState.FAILED, error="Open-Meteo answered HTTP 503")


def frosty() -> SourceView:
    return view(night_low=-1.5, frost_severity="warn")
