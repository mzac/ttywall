"""The day's power history of the energy sources (``energy``, ``enphase``, ``fronius``, ``p1``, ``shelly_em``,
``solaredge``, ``victron``; #743).

Means of 5 minutes of solar, house, grid and battery power (W), kept for today and yesterday and saved in the runtime
state, so a restart does not empty the curve. Buckets are counted on the epoch, not on the wall clock: midnight, the
time zone and clock changes are applied only when the picture is drawn. Published as the series ``day.pv``,
``day.load``, ``day.grid``, ``day.battery`` and ``day.outage`` (1 = the grid was down), and the fact ``outage_since``
(epoch) while it is down."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any, Callable

from ttywall.plugin_api import Context, Series, Snapshot

STEP = 300                      # seconds of a bucket
KEEP = 50 * 3600 // STEP        # today and yesterday, with the long day of a clock change
SAVE_EVERY = 60.0
KEYS = ("pv", "load", "grid", "battery", "outage")


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return float(v)


class DayRecorder:
    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self.now = now
        self._rows: dict[int, list[float | None]] | None = None    # bucket -> mean per KEYS
        self._sum: list[list[float]] = []                          # of the running bucket: [sum, count] per KEYS
        self._cur: int | None = None
        self._since: float | None = None
        self._saved = -1e18
        self._series: tuple[Series, ...] = ()
        self.extra: dict[str, Any] = {}          # the plugin's own saved values (there is one state per source)

    def load(self, ctx: Context) -> None:
        """Restore the saved state once; call it before reading or changing ``extra``."""
        if self._rows is None:
            self._restore(ctx.load_state())
            self._series = self._build()

    def _restore(self, saved: Any) -> None:
        """Every field is checked: a bad row is skipped (a lost history starts empty)."""
        self._rows = {}
        if not isinstance(saved, dict) or saved.get("v") != 1:
            return
        rows = saved.get("rows")
        for r in rows if isinstance(rows, list) else ():
            if isinstance(r, list) and len(r) == 1 + len(KEYS) and isinstance(r[0], int):
                self._rows[r[0]] = [_num(v) for v in r[1:]]
        self._since = _num(saved.get("since"))
        if isinstance(saved.get("extra"), dict):
            self.extra = saved["extra"]

    def _add(self, t: float, values: list[float | None]) -> bool:
        """Put the values into the bucket of ``t``; True when a new bucket began."""
        assert self._rows is not None
        idx = int(t // STEP)
        new = idx != self._cur
        if new:
            for k in [k for k in self._rows if k > idx or k <= idx - KEEP]:    # too old, or the clock was set back
                del self._rows[k]
            old = self._rows.get(idx) or [None] * len(KEYS)                    # after a restart: the saved mean counts once
            self._sum = [[v, 1.0] if v is not None else [0.0, 0.0] for v in old]
            self._cur = idx
        for acc, v in zip(self._sum, values):
            if v is not None:
                acc[0] += v
                acc[1] += 1
        self._rows[idx] = [round(s / n, 1) if n else None for s, n in self._sum]
        if self._sum[-1][0] > 0:
            self._rows[idx][-1] = 1.0                       # one sample of an outage marks the bucket
        return new

    def _build(self) -> tuple[Series, ...]:
        assert self._rows is not None
        out = []
        ordered = sorted(self._rows.items())
        for n, key in enumerate(KEYS):
            pts = tuple((i * STEP, r[n]) for i, r in ordered if r[n] is not None)
            if pts:
                out.append(Series(f"day.{key}", "" if key == "outage" else "W", pts))
        return tuple(out)

    def attach(self, ctx: Context, snap: Snapshot, kind: str) -> Snapshot:
        """Record the current power values of ``snap`` (only of current data) and return it with the history."""
        self.load(ctx)
        facts = dict(snap.facts)
        if facts.get("has_data"):
            facts["source_type"] = kind
            t = self.now()
            ok = facts.get("grid_ok")
            values = [_num(facts.get(f"{k}_w")) for k in KEYS[:-1]]
            values.append(None if ok is None else 0.0 if ok else 1.0)
            since = self._since
            if ok == 0 and since is None:
                since = t
            elif ok == 1:
                since = None
            changed = since != self._since
            self._since = since
            if any(v is not None for v in values):
                new = self._add(t, values)
                self._series = self._build()
                if new or changed or abs(t - self._saved) >= SAVE_EVERY:
                    self._saved = t
                    ctx.save_state({"v": 1, "since": self._since, **({"extra": self.extra} if self.extra else {}),
                                    "rows": [[i, *r] for i, r in sorted(self._rows.items())]})  # type: ignore[union-attr]
            if ok == 0 and self._since is not None:
                facts["outage_since"] = round(self._since)
        return replace(snap, facts=facts, series=self._series)
