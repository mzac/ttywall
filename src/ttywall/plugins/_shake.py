"""Raspberry Shake datacast for the ``seismo`` plugin (docs/plugins/seismo.md): the packet format and what is kept.

One UDP packet per channel: ``{'EHZ', 1507760059.300, 614, 620, ...}`` (channel, epoch seconds of the first sample,
samples in counts). UDP is unauthenticated, so the length and the whole format are checked and everything else is
dropped. The socket is the listen-only one of ``_tempest`` (it never sends). Standard library only.

Kept in memory: the smallest and largest value of every 0.75 s (24 h, about 1 MB), of every 0.1 s of the last minute,
and per quarter hour the sum of squares and the peak. Raw samples are not kept."""
from __future__ import annotations

import math
import re
from array import array
from collections import deque
from typing import Any

from ttywall.render.seismomodel import BIN_S, CHUNK_BINS, CHUNK_S, EMPTY_HI, EMPTY_LO, LIVE_BINS, LIVE_STEP, Trace

MAX_DATAGRAM = 8192             # a real packet (25 samples) is well under 1 KiB
MAX_SAMPLES = 1000
LIMIT = 2_000_000_000           # |counts|; the digitiser has 24 bits
KEEP_S = 24 * 3600
CHUNKS_KEPT = int(KEEP_S // CHUNK_S) + 1
QUARTER = 900
PACKET = re.compile(rb"\{\s*'([A-Z][A-Z0-9]{2})'\s*,\s*(\d{9,11}(?:\.\d{1,9})?)((?:\s*,\s*-?\d{1,10})+)\s*\}\s*\Z")
VERTICAL = ("EHZ", "SHZ", "HHZ", "ENZ")          # preferred order when no channel is named


def parse_packet(data: bytes) -> tuple[str, float, list[int]]:
    """``(channel, time of the first sample, samples)``; ValueError for anything else."""
    if len(data) > MAX_DATAGRAM:
        raise ValueError("datagram too large")
    m = PACKET.match(data)
    if m is None:
        raise ValueError("not a datacast packet")
    t = float(m.group(2))
    if not 946_684_800 <= t <= 4_102_444_800:       # 2000 .. 2100
        raise ValueError("bad timestamp")
    samples = [int(v) for v in m.group(3).split(b",")[1:]]
    if not 1 <= len(samples) <= MAX_SAMPLES or any(abs(v) > LIMIT for v in samples):
        raise ValueError("bad samples")
    return m.group(1).decode("ascii"), t, samples


def rank(channel: str) -> int:
    """How good a channel is as "the vertical one": lower is better."""
    if channel in VERTICAL:
        return VERTICAL.index(channel)
    return len(VERTICAL) if channel.endswith("Z") else len(VERTICAL) + 1


class _Bins:
    def __init__(self, n: int) -> None:
        self.lo = array("i", [EMPTY_LO]) * n
        self.hi = array("i", [EMPTY_HI]) * n

    def add(self, i: int, v: int) -> None:
        if v < self.lo[i]:
            self.lo[i] = v
        if v > self.hi[i]:
            self.hi[i] = v


class Recorder:
    """The samples of one channel, filtered, as envelopes and statistics. ``channel`` empty: the vertical one."""

    def __init__(self, channel: str = "", band: bool = False) -> None:
        self.want, self.band = channel, band
        self.channel = channel
        self.rate = 100.0                       # until two packets say otherwise
        self.last = 0.0                         # time of the newest sample
        self.packets = 0
        self._reset()

    def _reset(self) -> None:
        self._prev: tuple[float, int] | None = None      # (time, samples) of the packet before
        self._rates: deque[float] = deque(maxlen=9)      # from the last packets; a lost packet makes one too low
        self._x = 0.0
        self._hp = 0.0
        self._lp = 0.0
        self._open: dict[int, _Bins] = {}                # chunk number -> the two newest, still filling
        self._traces: dict[int, Trace] = {}
        self._dirty: set[int] = set()
        self._live: deque[tuple[int, int, int]] = deque(maxlen=LIVE_BINS + 20)     # [bin number, lo, hi]
        self._secs: deque[list[float]] = deque(maxlen=60)                          # [second, sumsq, n]
        self.quarters: dict[int, list[float]] = {}       # quarter number -> [sumsq, n, peak]

    def wants(self, channel: str) -> bool:
        if self.want:
            return channel == self.want
        if not self.channel or rank(channel) < rank(self.channel):
            if rank(channel) > len(VERTICAL):
                return False
            if self.channel:
                self._reset()
            self.channel = channel
        return channel == self.channel

    def add(self, channel: str, t: float, samples: list[int]) -> bool:
        """One packet; False when it is another channel's or older than what is still being filled."""
        if not self.wants(channel):
            return False
        gap = True
        if self._prev is not None:
            dt = t - self._prev[0]
            if 0 < dt < 5:
                r = self._prev[1] / dt
                if 1 <= r <= 1000:
                    self._rates.append(r)
                    self.rate = float(round(sorted(self._rates)[len(self._rates) // 2]))
                gap = dt > 1.5 * self._prev[1] / self.rate + 0.5
            elif -5 < dt <= 0:
                return False                    # late or repeated
        if self.last and t < self.last - 2 * CHUNK_S:
            return False
        self._prev = (t, len(samples))
        step = 1.0 / self.rate
        rc_hp = 1 / (2 * math.pi * (0.7 if self.band else 0.05))
        a = rc_hp / (rc_hp + step)
        b = step / (1 / (2 * math.pi * 10.0) + step)
        if gap:                                 # no step into the filter after a silence
            self._x, self._hp, self._lp = float(samples[0]), 0.0, 0.0
        x, hp, lp = self._x, self._hp, self._lp
        chunk_no, chunk = -1, None
        quarter_no, quarter = -1, None
        sec: list[float] | None = None
        for i, s in enumerate(samples):
            hp = a * (hp + s - x)
            x = s
            if self.band:
                lp += b * (hp - lp)
                y = lp
            else:
                y = hp
            at = t + i * step
            v = int(max(-LIMIT, min(LIMIT, round(y))))
            n = int(at // BIN_S)
            k = n // CHUNK_BINS
            if k != chunk_no:
                chunk_no, chunk = k, self._chunk(k)
            if chunk is not None:
                chunk.add(n - k * CHUNK_BINS, v)
            q = int(at // QUARTER)
            if q != quarter_no:
                quarter_no, quarter = q, self.quarters.setdefault(q, [0.0, 0, 0])
            quarter[0] += y * y
            quarter[1] += 1
            quarter[2] = max(quarter[2], abs(v))
            second = int(at)
            if sec is None or sec[0] != second:
                if self._secs and self._secs[-1][0] == second:
                    sec = self._secs[-1]
                else:
                    sec = [second, 0.0, 0]
                    self._secs.append(sec)
            sec[1] += y * y
            sec[2] += 1
            ln = int(at / LIVE_STEP)
            if self._live and self._live[-1][0] >= ln:
                _, lo, hi = self._live[-1]
                self._live[-1] = (self._live[-1][0], min(lo, v), max(hi, v))
            else:
                self._live.append((ln, v, v))
        self._x, self._hp, self._lp = x, hp, lp
        self.last = max(self.last, t + len(samples) * step)
        self.packets += 1
        self._trim()
        return True

    def _chunk(self, k: int) -> _Bins | None:
        c = self._open.get(k)
        if c is None:
            if self._open and k < max(self._open) - 1:
                return None
            c = self._open[k] = _Bins(CHUNK_BINS)
        self._dirty.add(k)
        return c

    def _trim(self) -> None:
        if self._open:
            new = max(self._open)
            for k in [k for k in self._open if k < new - 1]:
                self._freeze(k)
                del self._open[k]
            for k in [k for k in self._traces if k <= new - CHUNKS_KEPT]:
                del self._traces[k]
            for q in [q for q in self.quarters if q <= int(self.last // QUARTER) - KEEP_S // QUARTER]:
                del self.quarters[q]

    def _freeze(self, k: int) -> None:
        if k in self._dirty:
            c = self._open[k]
            self._traces[k] = Trace(k * CHUNK_S, BIN_S, c.lo.tobytes(), c.hi.tobytes())
            self._dirty.discard(k)

    def drum(self) -> tuple[Trace, ...]:
        """The envelope of the last 24 hours, oldest first; a chunk that did not change is the same object as before."""
        for k in list(self._open):
            self._freeze(k)
        return tuple(self._traces[k] for k in sorted(self._traces))

    def live(self) -> Trace:
        """The last minute in 0.1 s steps."""
        end = int(math.ceil(self.last / LIVE_STEP))
        first = end - LIVE_BINS
        lo = array("i", [EMPTY_LO]) * LIVE_BINS
        hi = array("i", [EMPTY_HI]) * LIVE_BINS
        for n, a, b in self._live:
            if 0 <= n - first < LIVE_BINS:
                lo[n - first], hi[n - first] = a, b
        return Trace(first * LIVE_STEP, LIVE_STEP, lo.tobytes(), hi.tobytes())

    def rms_now(self) -> float | None:
        """The root mean square of the last 60 seconds, in counts."""
        got = [s for s in self._secs if s[0] > self.last - 61]
        n = sum(s[2] for s in got)
        return math.sqrt(sum(s[1] for s in got) / n) if n else None

    def quarter_rows(self) -> tuple[tuple[int, float, int, int], ...]:
        """``(epoch of the quarter hour, sum of squares, samples, peak)``, oldest first."""
        return tuple((q * QUARTER, round(v[0], 1), int(v[1]), int(v[2])) for q, v in sorted(self.quarters.items()) if v[1])

    def hour_rms(self, hour: int) -> float | None:
        """The RMS of the hour starting at epoch ``hour``, when at least three quarters of it were heard."""
        rows: list[Any] = [self.quarters[q] for q in range(hour // QUARTER, hour // QUARTER + 4) if q in self.quarters]
        n = sum(r[1] for r in rows)
        return math.sqrt(sum(r[0] for r in rows) / n) if n >= 2700 * self.rate else None
