"""What a ``seismo`` source says, for its text widgets and its page (#826): the envelope type, the values and the
earthquake marks taken from a ``hazards`` source. Pure Python, no I/O.

The wording never says that an earthquake was detected: a mark comes only from the list of the ``hazards`` source, and
its time on the drum is when the first waves are *due*, worked out from the distance."""
from __future__ import annotations

import math
from array import array
from dataclasses import dataclass
from typing import Any, Iterable

from ttywall.render.transitmodel import zone

BIN_S = 0.75                       # one envelope value of the drum
CHUNK_BINS = 600
CHUNK_S = BIN_S * CHUNK_BINS       # 450 s
LIVE_STEP = 0.1
LIVE_BINS = 600                    # the last minute
EMPTY_LO, EMPTY_HI = 2**31 - 1, -(2**31)
# first arrival of the P wave: (distance km, seconds), a coarse global average
P_TIMES = ((0, 0), (100, 15), (500, 70), (1000, 130), (2000, 250), (3000, 345), (4000, 425), (5000, 500), (6000, 565),
           (8000, 685), (10000, 780), (11000, 825), (13000, 1130), (20100, 1210))


class Trace:
    """Smallest and largest value per step from ``t0`` (int32 each; an empty step has lo > hi). Compared by identity:
    an unchanged piece of the drum is the same object from one publish to the next."""

    __slots__ = ("t0", "step", "lo", "hi")

    def __init__(self, t0: float, step: float, lo: bytes, hi: bytes) -> None:
        self.t0, self.step, self.lo, self.hi = t0, step, lo, hi

    def values(self) -> tuple[array, array]:
        a, b = array("i"), array("i")
        a.frombytes(self.lo)
        b.frombytes(self.hi)
        return a, b

    def __len__(self) -> int:
        return len(self.lo) // 4

    def __repr__(self) -> str:
        return f"<envelope of {len(self)} steps from {self.t0:.0f}>"


def columns(traces: Iterable[Trace], t0: float, t1: float, n: int) -> list[tuple[int, int] | None]:
    """``(lo, hi)`` in each of ``n`` equal columns over [t0, t1); None where nothing was heard."""
    out: list[tuple[int, int] | None] = [None] * n
    if n <= 0 or t1 <= t0:
        return out
    per = n / (t1 - t0)
    for tr in traces:
        count = len(tr)
        if tr.t0 >= t1 or tr.t0 + count * tr.step <= t0:
            continue
        lo, hi = tr.values()
        first = max(0, int((t0 - tr.t0) / tr.step))
        last = min(count, int(math.ceil((t1 - tr.t0) / tr.step)))
        for i in range(first, last):
            if lo[i] > hi[i]:
                continue
            a = tr.t0 + i * tr.step
            if not t0 <= a + tr.step / 2 < t1:
                continue
            x0 = max(0, min(n - 1, int((a - t0) * per)))
            x1 = max(x0, min(n - 1, int((a + tr.step - t0) * per - 1e-6)))      # a step wider than a column fills both
            for x in range(x0, x1 + 1):
                old = out[x]
                out[x] = (lo[i], hi[i]) if old is None else (min(old[0], lo[i]), max(old[1], hi[i]))
    return out


def p_travel(km: float) -> float:
    """Seconds until the first waves of a quake ``km`` away are due (a few seconds to a minute wrong is normal)."""
    for (a, ta), (b, tb) in zip(P_TIMES, P_TIMES[1:]):
        if km <= b:
            return ta + (tb - ta) * (max(km, a) - a) / (b - a)
    return float(P_TIMES[-1][1])


@dataclass(frozen=True)
class Quake:
    mag: float
    place: str
    km: int | None          # None: the hazards source has no location
    at: float               # origin time
    due: float              # when the first waves are due here (the origin time without a distance)


def quakes(view: Any) -> tuple[Quake, ...]:
    """The earthquakes of a ``hazards`` source, oldest first."""
    out = []
    for it in getattr(view, "items", ()) or ():
        lb = it.labels
        if lb.get("kind") != "quake" or it.since is None:
            continue
        try:
            mag = float(lb.get("mag", ""))
            km = int(lb["distance_km"]) if lb.get("distance_km") else None
        except ValueError:
            continue
        if not math.isfinite(mag):
            continue
        place = str(lb.get("place", "")).strip() or "unnamed place"
        out.append(Quake(mag, place, km, float(it.since), float(it.since) + (0 if km is None else p_travel(km))))
    return tuple(sorted(out, key=lambda q: q.due))


@dataclass(frozen=True)
class Model:
    reason: str = "no such source"     # "" when the data is current
    heard: bool = False                # at least one packet was ever read
    station: str = ""
    channel: str = ""
    rate: float = 0.0
    last: float = 0.0
    unit: str = "counts"
    scale: float = 1.0                 # counts per unit
    now: float | None = None           # RMS of the last minute, counts
    word: str = ""                     # quiet | busy
    usual: tuple[float, float] | None = None
    quarters: tuple[tuple[int, float, int, int], ...] = ()
    drum: tuple[Trace, ...] = ()
    live: Trace | None = None

    def value(self, counts: float | None) -> str:
        """A number in the page's unit, as short as it can be trusted."""
        if counts is None:
            return "–"
        v = counts / self.scale
        if self.unit == "counts" or abs(v) >= 100:
            return f"{v:,.0f}".replace(",", " ")
        return f"{v:.1f}" if abs(v) >= 10 else f"{v:.2f}"

    def amount(self, counts: float | None) -> str:
        return "–" if counts is None else f"{self.value(counts)} {self.unit}"


def model(view: Any) -> Model:
    if view is None:
        return Model()
    f = view.facts
    state = view.status.state.value
    heard = bool(f.get("drum"))
    if state == "fresh" and heard:
        reason = ""
    elif state in ("failed", "auth_failed"):
        reason = "the sensor cannot be heard"
    else:
        reason = "no data from the sensor" if heard else "waiting for the sensor"
    if not heard:
        return Model(reason=reason)
    usual = f.get("usual")
    return Model(reason=reason, heard=True, station=str(f.get("station", "")), channel=str(f.get("channel", "")),
                 rate=float(f.get("rate") or 0), last=float(f.get("last") or 0), unit=str(f.get("unit", "counts")),
                 scale=float(f.get("scale") or 1), now=f.get("rms"), word=str(f.get("word", "")),
                 usual=None if not usual else (float(usual[0]), float(usual[1])), quarters=tuple(f.get("quarters") or ()),
                 drum=tuple(f.get("drum") or ()), live=f.get("live"))


def rms(rows: Iterable[tuple[int, float, int, int]]) -> float | None:
    rows = list(rows)
    n = sum(r[2] for r in rows)
    return math.sqrt(sum(r[1] for r in rows) / n) if n else None


def hours(m: Model, tz_name: str, now: float, count: int) -> list[tuple[float, int, float | None]]:
    """The last ``count`` local clock hours up to ``now``: ``(epoch of the start, local hour, RMS in counts)``."""
    from datetime import datetime

    tz = zone(tz_name)
    groups: dict[int, list] = {}
    for r in m.quarters:
        groups.setdefault(int(r[0] - datetime.fromtimestamp(r[0], tz).minute * 60), []).append(r)
    at = int(now // 900 * 900)
    at -= datetime.fromtimestamp(at, tz).minute * 60
    out = []
    for k in range(count - 1, -1, -1):
        start = at - k * 3600
        out.append((start, datetime.fromtimestamp(start, tz).hour, rms(groups.get(start, ()))))
    return out


def peak_today(m: Model, tz_name: str, now: float) -> tuple[int, int] | None:
    """``(peak in counts, epoch of its quarter hour)`` since local midnight."""
    from datetime import datetime

    tz = zone(tz_name)
    today = datetime.fromtimestamp(now, tz).date()
    rows = [(r[3], r[0]) for r in m.quarters if datetime.fromtimestamp(r[0], tz).date() == today]
    return max(rows) if rows else None
