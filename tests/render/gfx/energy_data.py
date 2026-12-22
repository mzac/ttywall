"""Synthetic day of the approved energy mockup (docs/design/new-graphics.md) as a ``SourceView``."""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone

from ttywall.core.severity import Severity
from ttywall.core.state import Item, Series, SourceState, SourceStatus, SourceView

DAY = datetime(2026, 6, 13, tzinfo=timezone.utc).timestamp()        # a Saturday
NOW = DAY + 13 * 3600 + 25 * 60


def simulate(mid: float, now_min: int, outage_from: int | None = None, *, seed: int = 7, pv_peak: float = 5.7,
             chg: float = 1.5, bump: float = 13.3, factor: float = 1.0):
    rnd = random.Random(seed)
    soc, rows = 30.0, []
    tot = dict(pv=0.0, load=0.0, imp=0.0, exp=0.0)
    for m in range(0, now_min + 1, 5):
        h = m / 60.0
        pv = 0.0
        if 5.2 < h < 21.3:
            pv = pv_peak * math.sin(math.pi * (h - 5.2) / 16.1) ** 3.2
            pv *= 1 - 0.45 * math.exp(-((h - 10.4) / 0.35) ** 2) - 0.25 * math.exp(-((h - 15.6) / 0.5) ** 2)
            pv *= 1 + rnd.uniform(-0.03, 0.03)
        load = 0.32 + 0.1 * rnd.random()
        load += 2.6 * math.exp(-((h - 7.1) / 0.4) ** 2) + 1.5 * math.exp(-((h - bump) / 0.5) ** 2)
        load += 2.2 * math.exp(-((h - 18.6) / 0.7) ** 2) + 0.45 * math.exp(-((h - 20.8) / 1.2) ** 2)
        pv, load = pv * factor, load * factor
        off = outage_from is not None and m >= outage_from
        surplus = pv - load
        if surplus > 0:
            bat = min(surplus, chg * factor) if soc < 99.5 else 0.0
        else:
            bat = max(surplus, -3.0 * factor) if (soc > 12 or off) else 0.0
        if off:
            bat, grid = (surplus if soc > 1 else 0.0), 0.0
        else:
            grid = load + bat - pv
        soc = min(100.0, max(0.0, soc + bat / factor * (5 / 60) / 13.5 * 100 * (0.95 if bat > 0 else 1.0)))
        rows.append((mid + m * 60, pv, load, grid, bat, soc, off))
        for k, v in (("pv", pv), ("load", load), ("imp", max(grid, 0)), ("exp", max(-grid, 0))):
            tot[k] += v * 5 / 60
    return rows, tot


def view(now: float = NOW, *, outage_from: int | None = None, factor: float = 1.0, parts: str = "pgbl",
         state: SourceState = SourceState.FRESH, counters: str = "pgl", kind: str = "fronius",
         yesterday: bool = True, soc: float | None = None, **kw):
    """``parts``: which of pv, grid, battery, load the source has; ``counters`` likewise for today's energy."""
    mid = DAY + (int((now - DAY) // 86400)) * 86400
    now_min = int((now - mid) // 60)
    rows, tot = simulate(mid, now_min, outage_from, factor=factor, **kw)
    ghost = simulate(mid - 86400, 1435, seed=3, pv_peak=5.3, factor=factor)[0] if yesterday else []
    _, pv, load, grid, bat, level, off = rows[-1]
    level = level if soc is None else soc
    keys = [(k, i) for k, i, c in (("pv", 1, "p"), ("load", 2, "l"), ("grid", 3, "g"), ("battery", 4, "b")) if c in parts]
    series = {f"day.{k}": Series(f"day.{k}", "W", tuple((r[0], round(r[i] * 1000, 1)) for r in ghost + rows))
              for k, i in keys}
    facts: dict = {"has_data": 1, "source_type": kind}
    for k, i in keys:
        facts[f"{k}_kw"] = round(rows[-1][i], 3)
        facts[f"{k}_w"] = round(rows[-1][i] * 1000, 1)
    items = []
    if "g" in parts and outage_from is not None:
        series["day.outage"] = Series("day.outage", "", tuple((r[0], 1.0 if r[6] else 0.0) for r in rows))
        facts.update(grid_ok=0, outage_since=mid + outage_from * 60)
        items.append(Item("grid", "Grid", Severity.CRIT, "outage: grid voltage 0 V"))
    if "b" in parts:
        facts["battery_pct"] = round(level)
        sev = Severity.CRIT if level <= 10 else Severity.WARN if level <= 20 else Severity.OK
        items.append(Item("battery", "Battery", sev, ""))
    if "p" in counters and "p" in parts:
        facts["pv_today_kwh"] = round(tot["pv"], 1)
    if "l" in counters and "l" in parts:
        facts["load_today_kwh"] = round(tot["load"], 1)
    if "g" in counters and "g" in parts:
        facts.update(import_today_kwh=round(tot["imp"], 1), export_today_kwh=round(tot["exp"], 1))
        if tot["load"] and "l" in parts:
            facts["self_sufficiency_pct"] = round((tot["load"] - tot["imp"]) / tot["load"] * 100)
        if tot["pv"] and "p" in parts:
            facts["self_consumption_pct"] = round((tot["pv"] - tot["exp"]) / tot["pv"] * 100)
    return SourceView("solar1", tuple(items), facts, SourceStatus(state=state, last_ok=now - 6), now, series=series)


OUTAGE_NOW = DAY + 21 * 3600 + 40 * 60


def outage_view():
    return view(OUTAGE_NOW, outage_from=19 * 60 + 5, chg=0.57, bump=12.6, pv_peak=3.2, soc=17)
