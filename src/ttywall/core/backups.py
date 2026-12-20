"""Late backup jobs as problems (issue #528): the one home of the age limits.

An item that describes a backup job carries the labels ``backup`` (job name) and ``backup_last_ok`` (epoch seconds of
the newest good backup, empty = never; see ``render/backupswidget.py``). The store turns such an item into a warn or
crit problem when that backup is older than the limits of ``problems.backups`` (default 26 h / 50 h, per job through
``jobs``). A source that judged the age itself (``kubernetes``: schedule-aware limits) sets the label
``backup_judged`` and its own severity is used as it is. A newer backup ends the problem, an acknowledgement holds
like any other and ends when the problem worsens or resolves. The widget reads the same limits, so box and problem
list never disagree.
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass, field
from typing import Mapping

from ttywall.core.severity import Severity

LABEL_JOB = "backup"
LABEL_LAST_OK = "backup_last_ok"
LABEL_JUDGED = "backup_judged"
DEFAULT_WARN = 26 * 3600.0
DEFAULT_CRIT = 50 * 3600.0


@dataclass
class JobLimits:
    match: str  # case-insensitive glob of the job name
    warn: float | None = None
    crit: float | None = None


@dataclass
class BackupPolicy:
    enabled: bool = True
    warn: float = DEFAULT_WARN
    crit: float = DEFAULT_CRIT
    jobs: list[JobLimits] = field(default_factory=list)

    def limits(self, name: str) -> tuple[float, float]:
        for j in self.jobs:
            if fnmatch.fnmatchcase(name.lower(), j.match.lower()):
                return (j.warn if j.warn is not None else self.warn, j.crit if j.crit is not None else self.crit)
        return self.warn, self.crit


def last_ok(labels: Mapping[str, str]) -> float | None:
    raw = labels.get(LABEL_LAST_OK, "")
    try:
        ts = float(raw) if str(raw).strip() else None
    except ValueError:
        return None
    return ts if ts is not None and math.isfinite(ts) else None


def late_severity(name: str, ts: float | None, now: float, policy: BackupPolicy) -> tuple[Severity, float | None, float]:
    """(severity, age in seconds or None for never, when it became late) of a job whose newest good backup is ``ts``."""
    warn, crit = policy.limits(name)
    if ts is None:
        return Severity.CRIT, None, 0.0
    age = max(0.0, now - ts)
    if age >= crit:
        return Severity.CRIT, age, ts + crit
    if age >= warn:
        return Severity.WARN, age, ts + warn
    return Severity.OK, age, 0.0
