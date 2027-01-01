"""Synthetic data of the River levels page (#810): an invented river with four gauges, rising after rain. Used by the
scene tests and ``scripts/gfx-screenshots.py``."""
from __future__ import annotations

import math
from datetime import datetime, timezone

from ttywall.core.state import Item, Severity, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import Series

NOW = datetime(2027, 4, 20, 9, 30, tzinfo=timezone.utc).timestamp()
AT = NOW - 900
OPTIONS = {"source": "rivers", "title": "", "gauge": "", "days": 5, "tz": "", "server_tz": "UTC",
           "hour_format": "24h", "alerts": True}
CREDIT = "this uses Environment Agency flood and river level data from the real-time data API (Beta)"


def level(hours: float) -> float:
    """Level in metres ``hours`` from now (0 or less)."""
    return 1.18 + 0.30 * math.exp(-(hours + 120) / 60) + 0.72 / (1 + math.exp(-(hours + 5) / 4.0)) \
        + 0.012 * math.sin(hours / 3.1)


def points() -> tuple[tuple[float, float], ...]:
    return tuple((AT - i * 900, round(level(-i / 4), 3)) for i in range(7 * 96, -1, -1))


def gauge(key: str, name: str, river: str, value: float, rate: float | None, typical: tuple[float, float],
          at: float = AT, **over: object) -> dict:
    trend = None if rate is None else "steady" if abs(rate) < 0.005 else "rising" if rate > 0 else "falling"
    out = {"key": key, "id": key.upper(), "name": name, "river": river, "level": value, "at": int(at),
           "old_after": 10800, "datum": False, "error": "", "marks": [], "typical_low": typical[0],
           "typical_high": typical[1], "typical_by": "Environment Agency"}
    if trend:
        out.update(rate=rate, trend=trend)
    return {**out, **over}


def gauges(old_quay: bool = False) -> list[dict]:
    line = points()
    low = min(line[-5 * 96:], key=lambda p: p[1])
    quay_at = AT - (8 * 3600 + 2700) if old_quay else AT
    return [
        gauge("greyholm_bridge", "Greyholm Bridge", "Saltmarsh River", round(line[-1][1], 2), 0.04, (0.90, 2.10),
              flow=26.0, flow_at=int(AT), record=3.62, record_year=2019, change_24h=0.55,
              week_low=round(low[1], 2), week_low_at=int(low[0])),
        gauge("upper_weir", "Upper Weir", "Saltmarsh River", 0.94, -0.01, (0.40, 1.30)),
        gauge("mill_lane", "Mill Lane", "Alder Brook", 0.62, 0.02, (0.20, 0.80)),
        gauge("town_quay", "Town Quay", "Saltmarsh River", 2.35, 0.0, (1.10, 3.00), at=quay_at),
    ]


def view(now: float = NOW, state: SourceState = SourceState.FRESH, error: str = "", gauge_list: list | None = None,
         items: tuple = (), unit: str = "m") -> SourceView:
    rows = gauges(old_quay=True) if gauge_list is None else gauge_list
    series = {f"level.{g['key']}": Series(f"level.{g['key']}", unit, points()) for g in rows[:1]}
    facts = {"provider": "ea", "unit": unit, "tz": "UTC", "gauges": rows, "count": len(rows), "credit": CREDIT,
             "licence": "OGL-UK-3.0", "credit_required": True}
    return SourceView("rivers", items, facts, SourceStatus(state=state, last_ok=now, last_error=error), now,
                      series=series)


def stale() -> SourceView:
    return view(state=SourceState.FAILED, error="Environment Agency answered 503")


def marked() -> SourceView:
    """With the user's own mark crossed, as a warning."""
    rows = gauges()
    rows[0]["marks"] = [{"level": 1.6, "name": "towpath wet", "provider": False}]
    item = Item("level/greyholm_bridge", "Greyholm Bridge", Severity.WARN, "above your warning mark")
    return view(gauge_list=rows, items=(item,))
