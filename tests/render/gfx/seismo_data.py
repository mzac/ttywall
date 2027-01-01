"""Synthetic seismograph data (invented station and places) for the page, its pictures and its tests: the envelope of a
day of quiet night and busy day, a far earthquake and a near one, and the list of an invented ``hazards`` source."""
from __future__ import annotations

import math
import random
from array import array
from datetime import datetime, timezone

from ttywall.core.state import Item, Severity, SourceState, SourceStatus, SourceView
from ttywall.render import seismomodel as M

NOW = datetime(2027, 3, 9, 14, 7, 20, tzinfo=timezone.utc).timestamp()
DAY = NOW - NOW % 86400
SCALE = 40.0                                    # counts per µm/s of the invented sensor
# magnitude, place, km (rounded as the hazards source does), origin (seconds after midnight)
QUAKES = ((6.3, "Meridian Ridge", 4100, 6 * 3600 + 2 * 60 + 10), (2.6, "Alder Hills", 60, 11 * 3600 + 41 * 60 + 5))


def _level(t: float) -> float:
    """Background half-width in counts: quiet night, traffic from about 05:30, a busy lunch hour."""
    h = (t - DAY) / 3600 % 24
    day = 1 / (1 + math.exp(-(h - 6.3) * 2.2))
    return 14 * (0.8 + 1.7 * day + 0.6 * math.exp(-((h - 12.4) / 1.0) ** 2) + 0.4 * math.exp(-((h - 8.0) / 0.8) ** 2))


def _quake(t: float) -> float:
    far = t - DAY - QUAKES[0][3] - M.p_travel(QUAKES[0][2])
    near = t - DAY - QUAKES[1][3] - M.p_travel(QUAKES[1][2])
    out = 0.0
    if far > 0:
        out += 120 * math.exp(-far / 100)
        if far > 350:
            out += 190 * math.exp(-(far - 350) / 150)
        if far > 670:
            d = far - 670
            out += 420 * (d / 100 if d < 100 else math.exp(-(d - 100) / 400)) * abs(math.sin(d / 5))
    if near > 0:
        out += 160 * math.exp(-near / 9)
        if near > 8:
            out += 380 * math.exp(-(near - 8) / 20)
    return out


def envelope(t0: float, t1: float, seed: int = 18) -> tuple[tuple[M.Trace, ...], tuple]:
    """Drum chunks and quarter-hour rows over [t0, t1)."""
    rnd = random.Random(seed)
    bursts: list[tuple[float, float, float]] = []
    t = t0
    while t < t1:                                          # lorries, footsteps, doors
        t += rnd.expovariate(1 / (900 if _level(t) < 25 else 200))
        bursts.append((t, rnd.uniform(6, 30), rnd.uniform(2, 4.5)))
    chunks, quarters, b = [], {}, 0
    k = int(t0 // M.CHUNK_S)
    while k * M.CHUNK_S < t1:
        lo, hi = array("i", [M.EMPTY_LO]) * M.CHUNK_BINS, array("i", [M.EMPTY_HI]) * M.CHUNK_BINS
        for i in range(M.CHUNK_BINS):
            at = k * M.CHUNK_S + i * M.BIN_S
            if not t0 <= at < t1:
                continue
            while b < len(bursts) and bursts[b][0] + bursts[b][1] < at:
                b += 1
            g = 1.0
            if b < len(bursts) and bursts[b][0] <= at:
                g = 1 + (bursts[b][2] - 1) * math.sin(math.pi * (at - bursts[b][0]) / bursts[b][1]) ** 2
            amp = _level(at) * g + _quake(at)
            lo[i] = -round(amp * rnd.uniform(0.15, 1.4) ** 1.5)
            hi[i] = round(amp * rnd.uniform(0.15, 1.4) ** 1.5)
            q = quarters.setdefault(int(at // 900), [0.0, 0, 0])
            rms = amp * 0.45
            q[0] += rms * rms * 75
            q[1] += 75
            q[2] = max(q[2], hi[i], -lo[i])
        chunks.append(M.Trace(k * M.CHUNK_S, M.BIN_S, lo.tobytes(), hi.tobytes()))
        k += 1
    return tuple(chunks), tuple((q * 900, v[0], v[1], v[2]) for q, v in sorted(quarters.items()))


def live(t1: float, seed: int = 3) -> M.Trace:
    rnd = random.Random(seed)
    lo, hi = array("i", [0]) * M.LIVE_BINS, array("i", [0]) * M.LIVE_BINS
    v = 0.0
    for i in range(M.LIVE_BINS):
        u = i / M.LIVE_BINS
        v = 0.6 * v + rnd.gauss(0, 1)
        g = 1 + 2.6 * math.exp(-((u - 0.34) / 0.05) ** 2) + 1.2 * math.exp(-((u - 0.78) / 0.03) ** 2)
        a, b = v * 40 * g, (v + rnd.gauss(0, 0.8)) * 40 * g
        lo[i], hi[i] = round(min(a, b)), round(max(a, b))
    return M.Trace(t1 - M.LIVE_BINS * M.LIVE_STEP, M.LIVE_STEP, lo.tobytes(), hi.tobytes())


_CACHE: dict = {}


def facts(now: float = NOW, last: float | None = None) -> dict:
    last = now - 1 if last is None else last
    if last not in _CACHE:
        _CACHE[last] = envelope(last - 24 * 3600 + 900, last)
    drum, quarters = _CACHE[last]
    return {"station": "R0000", "channel": "EHZ", "rate": 100.0, "last": last, "unit": "µm/s", "scale": SCALE,
            "rms": 0.29 * SCALE, "word": "quiet", "usual": (0.2 * SCALE, 0.5 * SCALE), "quarters": quarters,
            "drum": drum, "live": live(last), "ground_now": 0.29, "peak_24h": 3.1}


def view(source_state: SourceState = SourceState.FRESH, data: dict | None = None, now: float = NOW,
         tz: str = "UTC") -> SourceView:
    data = facts() if data is None else data
    return SourceView("seismo", (), data, SourceStatus(state=source_state, last_ok=data.get("last", now)), now, tz)


def hazards_view(source_state: SourceState = SourceState.FRESH, quakes: tuple = QUAKES) -> SourceView:
    items = tuple(Item(f"quake/{i}", f"M{mag:.1f} {place}", Severity.OK, "", since=DAY + at,
                       labels={"kind": "quake", "mag": f"{mag:.1f}", "place": place,
                               "distance_km": "" if km is None else str(km)})
                  for i, (mag, place, km, at) in enumerate(quakes))
    return SourceView("hazards", items, {}, SourceStatus(state=source_state, last_ok=NOW - 60), NOW, "UTC")
