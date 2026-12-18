"""Synthetic OpenStreetMap data around a public reference point (EGLL), generated, never downloaded."""
from __future__ import annotations

import json
import math
import random

from ttywall.render.gfx.geo import Proj

EGLL = (51.4706, -0.4619)


def synth(n_streets: int = 400, seed: int = 3, centre=EGLL) -> dict:
    """Overpass-JSON-like document: a grid of streets, ring roads, a river, a lake, rail, built-up areas, runways,
    places. Dense near the centre."""
    rnd = random.Random(seed)
    p = Proj(*centre)
    els: list[dict] = []
    oid = [1]

    def way(tags, pts_km):
        oid[0] += 1
        els.append({"type": "way", "id": oid[0], "tags": tags,
                    "geometry": [dict(zip(("lat", "lon"), p.inv(e, n))) for e, n in pts_km]})

    def wiggle(a, b, step=0.05, amp=0.01):
        n = max(2, int(math.hypot(b[0] - a[0], b[1] - a[1]) / step))
        return [(a[0] + (b[0] - a[0]) * i / n + rnd.gauss(0, amp), a[1] + (b[1] - a[1]) * i / n + rnd.gauss(0, amp))
                for i in range(n + 1)]

    for i in range(n_streets):
        e, n = rnd.uniform(-24, 24), rnd.uniform(-24, 24)
        a = rnd.uniform(0, 6.28)
        L = rnd.uniform(0.3, 2.0)
        way({"highway": "residential"}, wiggle((e, n), (e + L * math.cos(a), n + L * math.sin(a))))
    for k in range(-100, 101, 25):
        way({"highway": "secondary"}, wiggle((k, -110), (k + 10, 110), 0.3, 0.05))
        way({"highway": "tertiary"}, wiggle((-110, k), (110, k - 7), 0.3, 0.05))
    way({"highway": "motorway"}, wiggle((-390, -60), (390, 80), 0.4, 0.05))
    way({"highway": "trunk"}, wiggle((30, -390), (-20, 390), 0.4, 0.05))
    way({"highway": "primary"}, wiggle((-390, 150), (390, 120), 0.4, 0.05))
    way({"railway": "rail"}, wiggle((-140, -20), (140, 30), 0.2, 0.02))
    way({"waterway": "river"}, wiggle((-240, 60), (240, -30), 0.3, 0.2))
    way({"natural": "coastline"}, wiggle((-300, 330), (300, 360), 0.5, 1.0))
    ring = [(60 + 12 * math.cos(t / 20 * 6.2832), 40 + 7 * math.sin(t / 20 * 6.2832)) for t in range(21)]
    way({"natural": "water"}, ring)
    for cx_, cy_ in ((-8, 5), (12, -10), (0, 20)):
        way({"landuse": "residential"}, [(cx_ + 5 * math.cos(t / 12 * 6.2832), cy_ + 3 * math.sin(t / 12 * 6.2832))
                                           for t in range(13)])
    way({"aeroway": "runway"}, [(-2.0, -1.0), (2.0, -0.6)])
    way({"aeroway": "runway"}, [(-1.5, 1.2), (2.2, 1.6)])
    way({"aeroway": "taxiway"}, [(-1.8, -0.5), (-1.8, 1.0), (0.0, 0.9)])
    way({"aeroway": "apron"}, [(0.5, 0.2), (1.2, 0.2), (1.2, 0.6), (0.5, 0.6), (0.5, 0.2)])
    for kind, name, e, n in (("city", "Testville", 20, 15), ("town", "Exampleton", -45, 30), ("town", "Sampleford", 60, -70),
                             ("village", "Smallham", 6, -9), ("village", "Tinyton", -12, 8), ("suburb", "Northside", 2, 14),
                             ("city", "Metropolis \u00c9", 150, 90)):
        la, lo = p.inv(e, n)
        els.append({"type": "node", "id": 5000 + len(els), "lat": la, "lon": lo, "tags": {"place": kind, "name": name}})
    return {"version": 0.6, "elements": els}


def synth_json(**kw) -> bytes:
    return json.dumps(synth(**kw)).encode()
