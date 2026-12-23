"""Interface rates a plugin samples itself, as series for the core ``graph`` widget (#319; ``snmp``, ``mikrotik``).

The user opts interfaces in with ``graphs`` lines (``name=pattern``). Each sample is two octet counters; the rate is
their difference over the time between two samples and counts for that stretch of time. The stretches are averaged
into ``graph_step`` buckets (``<name>.rx``, ``<name>.tx``) with the highest sample kept as ``<name>.rx_max`` /
``<name>.tx_max``, all in bit/s, in memory only. A counter that goes down (reset or reboot; a single wrap of a 32-bit
counter is corrected when the link speed is known), another interface behind the same line, a failed poll or a pause much
longer than the sampling period gives no rate: the bucket stays empty and the graph shows a gap.
"""

from __future__ import annotations

import asyncio
import fnmatch
import math
import re
from typing import Any, Awaitable, Callable, Mapping, Sequence

from ttywall.plugin_api import AuthError, Context, Plugin, Series, Snapshot

MAX_GRAPHS = 8                    # four series each; a source holds at most 32
MAX_BUCKETS = 2000                # points one series keeps (the store's own limit)
DEFAULT_STEP = 60
MIN_STEP, MAX_STEP = 60, 900
MIN_SAMPLE, MAX_SAMPLE = 5, 300
_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")


def schema(order: int) -> dict[str, Any]:
    """The three options for a plugin's ``config_schema``, from form position ``order`` on."""
    return {
        "graphs": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_GRAPHS, "title": "Traffic graphs",
                   "description": "Interfaces to keep a traffic history of for the graph box, one name=pattern per line "
                                  "(wan=ether1). The first matching interface is used; wan is what the graph box shows "
                                  "without options",
                   "x-ttywall": {"order": order, "group": "Traffic graphs"}},
        "graph_step": {"type": "integer", "minimum": MIN_STEP, "maximum": MAX_STEP, "default": DEFAULT_STEP,
                       "title": "Graph resolution",
                       "description": "Seconds one point of the graph averages; 2000 points are kept",
                       "x-ttywall": {"order": order + 1, "group": "Traffic graphs", "unit": "s", "advanced": True}},
        "sample_interval": {"type": "integer", "minimum": MIN_SAMPLE, "maximum": MAX_SAMPLE, "title": "Sampling interval",
                            "description": "Read the counters of the graphed interfaces this often, between polls "
                                           f"(at least {MIN_SAMPLE} s). Empty: once per poll",
                            "x-ttywall": {"order": order + 2, "group": "Traffic graphs", "unit": "s", "advanced": True}},
    }


def parse_graphs(lines: Sequence[Any] | None) -> list[tuple[str, str]]:
    """``name=pattern`` lines; ``ValueError`` carries ``(line index, rule)`` and never quotes a value."""
    out: list[tuple[str, str]] = []
    for n, line in enumerate(lines or []):
        name, sep, pattern = str(line).partition("=")
        name, pattern = name.strip(), pattern.strip()
        if not sep or not pattern or not _NAME.match(name):
            raise ValueError(n, "invalid-graph-line")
        if any(name == other for other, _ in out):
            raise ValueError(n, "duplicate-name")
        out.append((name, pattern))
    return out


def check_graphs(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
    try:
        parse_graphs(options.get("graphs"))
    except ValueError as e:
        return (["graphs", e.args[0]], e.args[1])
    return None


def first_match(pattern: str, candidates: Sequence[tuple[Any, Sequence[str]]]) -> Any:
    """The key of the first candidate with a name matching ``pattern`` (case does not matter), else None."""
    pat = pattern.lower()
    for key, names in candidates:
        if any(n and fnmatch.fnmatchcase(n.lower(), pat) for n in names):
            return key
    return None


class RateGraphs:
    def __init__(self, lines: Sequence[Any] | None, step: int = DEFAULT_STEP) -> None:
        self.graphs = parse_graphs(lines)
        self.step = int(min(MAX_STEP, max(MIN_STEP, step)))
        self._last: dict[tuple[str, str], tuple[float, int, Any]] = {}        # (name, rx|tx) -> (time, octets, counter)
        self._buckets: dict[tuple[str, str], dict[float, list[float]]] = {}   # -> start -> [bits, seconds, max]

    def reset(self) -> None:
        """A poll failed or the device restarted: the next sample starts anew (the history stays)."""
        self._last.clear()

    def add(self, name: str, direction: str, now: float, octets: int | None, max_dt: float,
            wrap_bits: int | None = None, speed_bps: float | None = None, counter: Any = None) -> None:
        """One counter reading. ``counter`` says which counter it is (the interface behind a pattern can change): two
        readings of different ones give no rate. ``wrap_bits`` and ``speed_bps``: a counter that wrapped once is
        corrected; one the link could run through more than once between two readings gives no rate."""
        key = (name, direction)
        if octets is None:
            self._last.pop(key, None)
            return
        prev = self._last.get(key)
        self._last[key] = (now, int(octets), counter)
        if prev is None or prev[2] != counter:
            return
        t0, old, _counter = prev
        dt = now - t0
        d = int(octets) - old
        if dt <= 0 or dt > max_dt:
            return
        if wrap_bits and speed_bps:
            most = speed_bps * dt / 8                # octets the link can carry in that time
            if most >= 2 ** wrap_bits:
                return
            if d < 0 and old >= 2 ** (wrap_bits - 1) and d + 2 ** wrap_bits <= most:
                d += 2 ** wrap_bits
        if d < 0:
            return
        rate = d * 8.0 / dt
        buckets = self._buckets.setdefault(key, {})
        start = math.floor(t0 / self.step) * self.step
        while start < now:
            overlap = min(now, start + self.step) - max(t0, start)
            if overlap > 0:
                b = buckets.setdefault(float(start), [0.0, 0.0, 0.0])
                b[0] += rate * overlap
                b[1] += overlap
                b[2] = max(b[2], rate)
            start += self.step
        while len(buckets) > MAX_BUCKETS:
            del buckets[min(buckets)]

    def series(self) -> tuple[Series, ...]:
        out: list[Series] = []
        for name, _pattern in self.graphs:
            for direction in ("rx", "tx"):
                rows = sorted(self._buckets.get((name, direction), {}).items())
                if rows:
                    out.append(Series(f"{name}.{direction}", "bit/s", tuple((t, round(b[0] / b[1])) for t, b in rows)))
                    out.append(Series(f"{name}.{direction}_max", "bit/s", tuple((t, round(b[2])) for t, b in rows)))
        return tuple(out)


def max_gap(period: float) -> float:
    """The longest time between two readings that still counts, for a sampling period of ``period`` seconds."""
    return 2 * period + 10


async def sample_loop(plugin: Plugin, ctx: Context, every: float | None,
                      sample: Callable[[Context], Awaitable[Snapshot | None]], reset: Callable[[], None]) -> None:
    """``Plugin.run`` for a poller that reads a few counters more often than it polls: a full ``poll`` every
    ``ctx.interval`` seconds, ``sample`` every ``every`` seconds in between (published as a partial snapshot). A
    failed sample is a gap, not a failed source: the next full poll decides that."""
    while True:
        try:
            snap = await plugin.poll(ctx)
        except BaseException:
            reset()
            raise
        ctx.publish(snap)
        between = int(math.ceil(ctx.interval / every)) - 1 if every else 0
        for _ in range(between):
            await asyncio.sleep(every)
            try:
                part = await sample(ctx)
            except (AuthError, asyncio.CancelledError):
                reset()
                raise
            except Exception as e:  # noqa: BLE001
                reset()
                ctx.logger.debug("traffic sample failed: %s", type(e).__name__)
                continue
            if part is not None:
                ctx.publish(part)
        await asyncio.sleep(max(0.0, ctx.interval - between * (every or 0)))
