"""Severity levels and the ordering used for "worst" computations."""

from __future__ import annotations

from enum import IntEnum
from typing import Iterable


class Severity(IntEnum):
    """Ordered severity.

    Ordering (low to high): ok < info < warn < unknown < crit.

    ``UNKNOWN`` means "we cannot tell" (a stale/failed source). For display
    and for worst() computations it ranks above warn (we must not hide a
    source we cannot see behind a mere warning) but below crit (a known
    critical problem is more urgent than an unknown state). The integer value
    IS the rank; compare Severity members directly.
    """

    OK = 0
    INFO = 1
    WARN = 2
    UNKNOWN = 3
    CRIT = 4

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def parse(cls, value: object) -> "Severity":
        """Accept a Severity, its name (any case) or raise ValueError."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls[value.strip().upper()]
            except KeyError:
                pass
        raise ValueError(f"unknown severity: {value!r}")


def worst(severities: Iterable[Severity], default: Severity = Severity.OK) -> Severity:
    """Highest-ranking severity of the iterable (``default`` when empty)."""
    return max(severities, default=default)


def is_problem(severity: Severity) -> bool:
    """warn, unknown and crit count as problems; ok and info do not."""
    return severity >= Severity.WARN
