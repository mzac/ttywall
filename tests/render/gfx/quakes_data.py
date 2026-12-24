"""Synthetic data for the earthquake map page (#540): invented quakes along the big plate boundaries, polled through
the real plugin, as a ``SourceView``."""
from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.hazards import HazardsPlugin

NOW = datetime(2026, 6, 13, 13, 27, tzinfo=timezone.utc).timestamp()
ZONES = ((52, 160), (38, 143), (-6, 130), (-20, -175), (-30, -71), (15, -95), (55, -155), (38, 25), (36, 70),
         (-40, 175), (0, -25), (38, -122), (5, 95), (28, 85), (12, 125), (-55, -28))
NAMES = ("off the coast of Example", "near Exampleton", "Example Ridge", "Example Trench", "south of Example Islands")


def features(n: int = 70, seed: int = 4, now: float = NOW) -> list[dict]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        lat, lon = ZONES[i % len(ZONES)]
        lat, lon = lat + rng.uniform(-6, 6), (lon + rng.uniform(-8, 8) + 180) % 360 - 180
        mag = round(min(7.4, 4.0 + rng.expovariate(1.4)), 1)
        if i == 1:
            mag = 6.8
        if i == 2:
            mag = 5.7
        out.append({"id": f"ex{i}", "properties": {"mag": mag, "type": "earthquake",
                                                   "time": int((now - rng.uniform(300, 86000)) * 1000),
                                                   "place": f"{rng.randrange(3, 200)} km {rng.choice(NAMES)}"},
                    "geometry": {"coordinates": [lon, lat, 10.0]}})
    return out


def view(feats: list[dict] | None = None, now: float = NOW, *, state: SourceState = SourceState.FRESH,
         config: dict | None = None) -> SourceView:
    plugin = HazardsPlugin(now=lambda: now)
    doc = {"features": features(now=now) if feats is None else feats}

    async def get(ctx, url, what):
        return doc

    plugin._get = get  # type: ignore[method-assign]

    class Ctx:
        def __init__(self) -> None:
            self.config = {"space": False, "warn_magnitude": 5.5, "crit_magnitude": 6.5, **(config or {})}

        def secret(self, name):
            return None

    snap = asyncio.run(plugin.poll(Ctx()))  # type: ignore[arg-type]
    return SourceView("quakes", snap.items, snap.facts, SourceStatus(state=state, last_ok=now - 60, interval=300.0),
                      now)
