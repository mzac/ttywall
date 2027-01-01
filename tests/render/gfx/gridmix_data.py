"""Synthetic data of the Grid now page (#809): an invented zone "Westmark", a sunny spring day with a windier
tomorrow. Used by the scene tests and ``scripts/gfx-screenshots.py``."""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugin_api import Series

NOW = datetime(2027, 4, 15, 13, 15, tzinfo=timezone.utc).timestamp()
DAY = NOW // 86400 * 86400
AT = DAY + 13 * 3600
STEP = 900
OPTIONS = {"source": "gridmix", "title": "", "tz": "", "server_tz": "UTC", "hour_format": "24h", "hero": "renewable",
           "stack": (), "alerts": True}


def _noise(n: int, seed: int, octaves: tuple) -> list[float]:
    rnd = random.Random(seed)
    out = [0.0] * n
    for step, amp in octaves:
        knots = [rnd.uniform(-1, 1) for _ in range(n // step + 3)]
        for i in range(n):
            k, f = divmod(i, step)
            t = f / step
            t = t * t * (3 - 2 * t)
            out[i] += amp * (knots[k] + (knots[k + 1] - knots[k]) * t)
    return out


def rows() -> list[dict[str, float]]:
    """48 hours from today's midnight in 15-minute steps, MW."""
    n = 192
    nw = _noise(n, 3, ((40, 1.0), (13, 0.5), (5, 0.25)))
    ns = _noise(n, 8, ((9, 1.0), (4, 0.5)))
    nl = _noise(n, 5, ((7, 1.0), (3, 0.4)))
    out = []
    for i in range(n):
        h = i / 4
        d, hd = divmod(h, 24)
        sun = max(0.0, math.sin(math.pi * (hd - 6.2) / 14.2)) if 6.2 < hd < 20.4 else 0.0
        solar = (24.0 if d == 0 else 18.5) * sun ** 1.25 * (1 + (0.05 if d == 0 else 0.10) * ns[i]) if sun else 0.0
        wind = 9.5 + 1.2 * math.sin(h / 5.0) + 14.0 / (1 + math.exp(-(h - 27) / 4.5)) + 1.1 * nw[i]
        hydro = 3.3 + 0.5 * math.sin((hd - 8) / 24 * 2 * math.pi)
        load = 51 + 12.5 * math.exp(-((hd - 11.5) / 4.6) ** 2) + 9.5 * math.exp(-((hd - 19) / 2.4) ** 2) \
            - 4.5 * math.exp(-((hd - 3.5) / 2.5) ** 2) + 0.5 * nl[i]
        conv = max(load - (solar + wind + hydro + 4.9), 5.0)
        row = {"solar": max(0.0, solar), "wind": wind, "hydro": hydro, "biomass": 4.9, "gas": conv * 0.58,
               "coal": conv * 0.42, "load": load}
        out.append({k: round(v * 1000, 1) for k, v in row.items()})
    return out


def _share(r: dict[str, float]) -> float:
    return round(min(100.0, 100 * (r["solar"] + r["wind"] + r["hydro"] + r["biomass"]) / r["load"]), 1)


def view(now: float = NOW, state: SourceState = SourceState.FRESH, error: str = "", forecast: bool = True,
         **facts_over: object) -> SourceView:
    every = [(DAY + i * STEP, r) for i, r in enumerate(rows())]
    past = [(t, r) for t, r in every if t <= AT]
    ahead = [(t, r) for t, r in every if t > AT] if forecast else []
    cur = past[-1][1]
    keys = ("wind", "solar", "hydro", "biomass", "gas", "coal")
    total = sum(cur[k] for k in keys)
    mix = [{"key": k, "name": k.capitalize(), "mw": cur[k], "pct": round(100 * cur[k] / total, 1),
            "renewable": k not in ("gas", "coal")} for k in keys]
    series = [Series(f"day.{k}", "MW", tuple((t, r[k]) for t, r in past)) for k in (*keys, "load")]
    series.append(Series("day.renewable", "%", tuple((t, _share(r)) for t, r in past)))
    if ahead:
        series += [Series(f"forecast.{k}", "MW", tuple((t, r[k]) for t, r in ahead)) for k in ("wind", "solar", "load")]
        series.append(Series("forecast.renewable", "%", tuple((t, _share(r)) for t, r in ahead)))
    facts = {"provider": "energy_charts", "zone": "wm", "region": "Westmark", "unit": "MW", "tz": "UTC", "at": int(AT),
             "mix": mix, "credit": "Energy-Charts.info", "licence": "CC BY 4.0", "credit_required": True,
             "load_mw": cur["load"], "renewable_pct": _share(cur), "share_of": "load", **facts_over}
    return SourceView("gridmix", (), facts, SourceStatus(state=state, last_ok=now, last_error=error), now,
                      series={s.name: s for s in series})


def shares(now: float = NOW) -> SourceView:
    """A provider with shares only (Great Britain): percent, a carbon intensity and its forecast."""
    times = [DAY + i * 1800 for i in range(96)]
    base = rows()[::2]
    keys = ("wind", "solar", "hydro", "biomass", "gas", "nuclear")
    table = []
    for r in base:
        part = {"wind": r["wind"], "solar": r["solar"], "hydro": 900.0, "biomass": 2500.0, "gas": r["gas"],
                "nuclear": 6000.0}
        total = sum(part.values())
        table.append({k: round(100 * v / total, 1) for k, v in part.items()})
    past = [(t, r) for t, r in zip(times, table) if t <= AT]
    ahead = [(t, r) for t, r in zip(times, table) if t > AT]
    cur = past[-1][1]
    carbon = lambda r: round(r["gas"] * 4 + 30)   # noqa: E731
    mix = [{"key": k, "name": k.capitalize(), "mw": None, "pct": cur[k], "renewable": k not in ("gas", "nuclear")}
           for k in keys]
    series = [Series(f"day.{k}", "%", tuple((t, r[k]) for t, r in past)) for k in keys]
    series.append(Series("day.carbon", "g/kWh", tuple((t, carbon(r)) for t, r in past)))
    series += [Series(f"forecast.{k}", "%", tuple((t, r[k]) for t, r in ahead)) for k in ("wind", "solar")]
    series.append(Series("forecast.carbon", "g/kWh", tuple((t, carbon(r)) for t, r in ahead)))
    facts = {"provider": "carbon_intensity", "zone": "", "region": "Great Britain", "unit": "%", "tz": "Europe/London",
             "at": int(AT), "mix": mix, "credit": "National Energy System Operator, Carbon Intensity API",
             "licence": "CC BY 4.0", "credit_required": True, "share_of": "supply", "carbon_g_kwh": carbon(cur),
             "renewable_pct": round(sum(cur[k] for k in ("wind", "solar", "hydro", "biomass")), 1)}
    return SourceView("gridmix", (), facts, SourceStatus(state=SourceState.FRESH, last_ok=now), now,
                      series={s.name: s for s in series})


def quebec(now: float, *, late: int = 4, **facts_over: object) -> SourceView:
    """A provider without a forecast: hourly values up to three hours ago, thermal ``late`` of them behind."""
    last = (now - 3 * 3600) // 3600 * 3600
    hours = [last - i * 3600 for i in range(45, -1, -1)]
    table = []
    for i, t in enumerate(hours):
        r = {"hydro": 25000.0 + 100 * i, "wind": 1000.0 + 10 * i, "solar": 0.0, "other_renewable": 700.0}
        if i < len(hours) - late:
            r["gas"] = 0.0
        table.append((t, r))
    cur = table[-1][1]
    names = {"hydro": "Hydro", "wind": "Wind", "solar": "Solar", "other_renewable": "Other renewables",
             "gas": "Thermal"}
    mix = [{"key": k, "name": names[k], "mw": v, "pct": round(100 * v / sum(cur.values()), 1), "renewable": k != "gas"}
           for k, v in cur.items()]
    series = [Series(f"day.{k}", "MW", tuple((t, r[k]) for t, r in table if k in r)) for k in names]
    facts = {"provider": "hydroquebec", "zone": "", "region": "Québec", "unit": "MW", "tz": "America/Toronto",
             "at": int(last), "mix": mix, "credit": "Hydro-Québec", "licence": "CC BY-NC 4.0", "credit_required": True,
             "renewable_pct": 100.0, "share_of": "generation", **facts_over}
    if late:
        facts.setdefault("missing", [{"key": "gas", "name": "Thermal", "renewable": False}])
        facts.setdefault("share_without", ["thermal"])
    return SourceView("gridmix", (), facts, SourceStatus(state=SourceState.FRESH, last_ok=now), now,
                      series={s.name: s for s in series})


def stale() -> SourceView:
    return view(state=SourceState.FAILED, error="Energy-Charts answered HTTP 503")
