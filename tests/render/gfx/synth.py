"""Synthetic ``adsb`` facts for the graphics tests: traffic around the receiver at 0/0 (east/north km only)."""
from __future__ import annotations

import math
import random

from ttywall.plugins._adsb import F_EMERG, F_GROUND, F_STALE, NM_KM, STRIDE

TYPES = ["A320", "B738", "E190", "A359", "B77W", "DH8D", "C172", "AT76"]


def facts(n: int = 28, seed: int = 7, range_nm: float = 80.0, emergency: int | None = 3, stale: tuple = (), ground: tuple = (),
          units: str = "aviation") -> dict:
    rng = random.Random(seed)
    tracks, names = [], []
    for i in range(n):
        r = range_nm * NM_KM * (0.12 + 0.85 * math.sqrt(rng.random()))
        b = rng.random() * 2 * math.pi
        flags = 0
        sq = 1200 + i
        if i == emergency:
            flags |= F_EMERG
            sq = 7700
        if i in stale:
            flags |= F_STALE
        alt = -1 if i in ground else rng.choice([2500, 6000, 11000, 18000, 24000, 32000, 35000, 37000, 39000, 41000])
        if i in ground:
            flags |= F_GROUND
        tracks += [round(r * math.sin(b), 2), round(r * math.cos(b), 2), alt, rng.choice([110, 180, 250, 320, 420, 450, 480, 510]),
                   round(rng.random() * 360), rng.choice([0, 0, 0, 900, -900]), sq, 30.0 if i in stale else 0.5, flags, -20.0]
        names.append(f"4ca{i:03x} {rng.choice(['TTW', 'EXA', 'DEM', 'SYN', 'FAB', 'ZZZ'])}{rng.randrange(10, 9999)} {rng.choice(TYPES)} -")
    assert len(tracks) == STRIDE * n
    return {"kind": "adsb", "units": units, "count": n, "with_position": n, "tracks": tracks, "names": "\n".join(names),
            "trails": [], "range_auto_km": round(range_nm * NM_KM, 1), "messages_per_s": 312.0}
