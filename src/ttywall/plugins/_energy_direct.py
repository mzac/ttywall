"""Shared part of the direct energy sources (``enphase``, ``fronius``, ``p1``, ``shelly_em``,
``solaredge``, ``victron``): the same facts as the ``energy`` source.

A direct source reads one local, read-only API and publishes ``pv_w``, ``load_w``, ``grid_w`` (positive = import),
``battery_w`` (positive = charging), ``battery_pct``, ``*_today_kwh`` and the sparkline series ``*_spark`` (kept in
memory), so the ``flow``, ``today`` and ``power`` widgets of the ``energy`` source work unchanged.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Item, Severity, Snapshot
from ttywall.plugins._common import fmt_num
from ttywall.plugins._energy_day import DayRecorder
from ttywall.plugins.energy import FlowWidget, PowerWidget, TodayWidget, fmt_w

SPARK_STEP_S = 30.0  # seconds between samples kept for the sparklines
SPARK_POINTS = 120
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MIDNIGHT_GAP_S = 900.0  # the last reading of the day before may be this old to start today's counting from it

WIDGETS = {"flow": FlowWidget, "today": TodayWidget, "power": PowerWidget}


def num(v: Any) -> float | None:
    """A finite number, or None (null, text, bool, NaN)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return float(v)


def day_share(recorder: DayRecorder, now: float, day: str,
              totals: Mapping[str, float | None]) -> dict[str, float | None]:
    """Today's share of lifetime counters, for a source without daily ones. ``day`` names the current date. It is only
    known when the last reading of the day before is: started in the middle of a day, nothing is shown until the next
    midnight. The start values are kept in ``recorder.extra`` (call ``recorder.load`` first)."""
    saved: dict[str, Any] = recorder.extra
    base = saved.get("base") if isinstance(saved.get("base"), dict) else {}
    if saved.get("day") != day:
        last, at = saved.get("last"), saved.get("at")
        fresh = isinstance(last, dict) and isinstance(at, (int, float)) and 0 <= now - at <= MIDNIGHT_GAP_S
        base = dict(last) if fresh else {}
    recorder.extra = {"day": day, "base": base, "last": dict(totals), "at": now}
    out: dict[str, float | None] = {}
    for key, total in totals.items():
        start = num(base.get(key))
        out[key] = total - start if total is not None and start is not None and total >= start else None
    return out


class SeriesKeeper:
    """Power samples per key, at most one per ``step`` seconds, newest last; memory only."""

    def __init__(self, now: Callable[[], float] = time.monotonic, step: float = SPARK_STEP_S) -> None:
        self._now, self._step = now, step
        self._last: dict[str, float] = {}
        self._data: dict[str, deque[float]] = {}

    def add(self, key: str, value: float) -> None:
        t = self._now()
        dq = self._data.setdefault(key, deque(maxlen=SPARK_POINTS))
        if not dq or t - self._last.get(key, -1e18) >= self._step:
            dq.append(round(value, 1))
            self._last[key] = t
        else:
            dq[-1] = round(value, 1)  # inside a step the newest sample follows the value

    def get(self, key: str) -> list[float]:
        return list(self._data.get(key, ()))


def build(values: Mapping[str, float | None], keeper: SeriesKeeper, *, soc: float | None = None,
          today: Mapping[str, float | None] | None = None, extra: Mapping[str, Any] | None = None,
          items: list[Item] | None = None, low: int = 0, crit: int = 0,
          sev: Mapping[str, str] | None = None) -> Snapshot:
    """``values`` has pv, load, grid, battery in W (None = unknown); the house load is computed when it is missing."""
    pv, load, grid, batt = (values.get(k) for k in ("pv", "load", "grid", "battery"))
    if load is None and pv is not None and grid is not None:
        load = max(0.0, pv + grid - (batt or 0.0))
    facts: dict[str, Any] = {"has_data": 1}
    for k, v in (("pv", pv), ("load", load), ("grid", grid), ("battery", batt)):
        if v is not None:
            facts[f"{k}_w"] = round(v, 1)
            facts[f"{k}_kw"] = round(v / 1000.0, 3)
            keeper.add(k, v)
            facts[f"{k}_spark"] = keeper.get(k)
    if soc is not None:
        facts["battery_pct"] = round(soc, 1)
    for k, v in (today or {}).items():
        if v is not None:
            facts[f"{k}_kwh"] = round(v, 2)
    ld, imp = (today or {}).get("load_today"), (today or {}).get("import_today")
    if ld and ld > 0 and imp is not None:
        facts["self_sufficiency_pct"] = round(min(100.0, max(0.0, (ld - imp) / ld * 100.0)), 1)
    facts.update(extra or {})
    out = list(items or [])
    if soc is not None and (low or crit):
        sv = {"battery_low": "warn", "battery_critical": "crit", **(sev or {})}
        s, why = Severity.OK, f"{fmt_num(soc)}%"
        if crit and soc <= crit:
            s, why = Severity.parse(sv["battery_critical"]), f"critical, {fmt_num(soc)}% left"
        elif low and soc <= low:
            s, why = Severity.parse(sv["battery_low"]), f"low, {fmt_num(soc)}% left"
        out.append(Item("battery", "Battery", s, why, labels={"kind": "battery"}))
    facts["strip"] = " ".join(b for b in (f"PV {fmt_w(pv)}" if pv is not None else "",
                                          f"{fmt_num(soc)}%" if soc is not None else "") if b) or "energy"
    return Snapshot(items=out, facts=facts)
