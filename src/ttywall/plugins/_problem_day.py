"""The history a monitoring source keeps of its own problems (#832): Icinga's API has none. Per 5-minute bucket the
largest open counts (critical; warning and unknown; handled), the worst level of an unhandled problem that began and how many
recovered; plus the last recovered problem. 24 hours, saved with the plugin state (at most once a minute and on a new
bucket). Nothing here is specific to one source."""
from __future__ import annotations

from typing import Any, Mapping

STEP = 300                  # seconds per bucket
KEEP = 24 * 3600 // STEP    # buckets kept
SAVE_EVERY = 60.0
RANK = {"unknown": 1, "warn": 2, "crit": 3}


class ProblemDay:
    def __init__(self, saved: Any = None) -> None:
        self.buckets: dict[int, list[int]] = {}             # bucket -> [crit, warn, handled, began, recovered]
        self.recovered: list[Any] = []                      # [title, state word, when, lasted seconds]
        self._open: dict[str, tuple[str, str, float]] | None = None     # None: the first sample is the baseline
        self._saved_at = -1e18
        self._saved_bucket = 0
        try:
            for row in (saved or {}).get("b", [])[-KEEP:]:
                self.buckets[int(row[0])] = [int(v) for v in row[1:6]]
            r = (saved or {}).get("r") or []
            if r:
                self.recovered = [str(r[0])[:80], str(r[1])[:12], float(r[2]), float(r[3])]
        except (AttributeError, TypeError, ValueError, IndexError):
            self.buckets, self.recovered = {}, []

    def sample(self, now: float, problems: Mapping[str, tuple[str, bool, str, str, float]]) -> None:
        """``problems``: key -> (level crit|warn|unknown, handled, title, state word, since) of every open problem."""
        b = int(now // STEP) * STEP
        row = self.buckets.setdefault(b, [0, 0, 0, 0, 0])
        for old in [k for k in self.buckets if not b - KEEP * STEP < k <= b]:
            del self.buckets[old]                           # too old, or ahead of a clock that was set back
        crit = sum(1 for p in problems.values() if not p[1] and p[0] == "crit")
        warn = sum(1 for p in problems.values() if not p[1] and p[0] != "crit")
        handled = sum(1 for p in problems.values() if p[1])
        row[:3] = max(row[0], crit), max(row[1], warn), max(row[2], handled)
        if self._open is not None:
            for k, p in problems.items():
                if k not in self._open and not p[1]:        # in a downtime from the start: nothing to mark
                    row[3] = max(row[3], RANK.get(p[0], 1))
            for k, (title, word, since) in self._open.items():
                if k not in problems:
                    row[4] += 1
                    self.recovered = [title, word, now, max(0.0, now - since)]
        self._open = {k: (p[2], p[3], p[4] or now) for k, p in problems.items()}

    def rows(self) -> tuple[tuple[int, ...], ...]:
        """``(bucket, crit, warn, handled, began, recovered)`` in time order."""
        return tuple((b, *self.buckets[b]) for b in sorted(self.buckets))

    def state(self, now: float) -> dict[str, Any] | None:
        """What to save now, or None when it is not due."""
        b = max(self.buckets, default=0)
        if b == self._saved_bucket and now - self._saved_at < SAVE_EVERY:
            return None
        self._saved_at, self._saved_bucket = now, b
        return {"b": [list(r) for r in self.rows()], "r": list(self.recovered)}
