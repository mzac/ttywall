"""Grouping of identical problems for the problems list (issue #160).

Problems of one source with the same check, the same severity and ack state and the same detail (numbers in the
detail count as equal: "up 3 days" and "up 5 days" are one thing) collapse into one list row, ``node1-6 / Reboot
Required (6)``. Grouping is a view: counts, flashing and acknowledgement stay per problem; acknowledging a group
acknowledges every member.

A group key is ``grp:`` plus a hash of what the members have in common (not of the members), so a selection on a
group survives members coming and going.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Sequence

from ttywall.core.state import Problem

GROUP_PREFIX = "grp:"
_NUM = re.compile(r"\d+")
_TRAIL = re.compile(r"^(.*?)(\d+)(\D*)$")


def check_and_object(p: Problem) -> tuple[str, str]:
    """(check name, object) of a problem. A title ``host / Check`` splits at the last `` / ``; otherwise the check
    is the kind part of the item key (``device/node1`` -> ``device``) and the object the title."""
    if " / " in p.title:
        obj, _, check = p.title.rpartition(" / ")
        return check.strip(), obj.strip()
    kind, sep, _ = p.item_key.partition("/")
    return (kind if sep else p.title), p.title


def normalise_detail(detail: str) -> str:
    return _NUM.sub("#", detail or "").strip()


def _signature(p: Problem) -> tuple:
    return (p.source_id, check_and_object(p)[0], p.severity.label, p.acked, normalise_detail(p.detail))


def group_key(sig: tuple) -> str:
    return GROUP_PREFIX + hashlib.sha1("\x1f".join(map(str, sig)).encode()).hexdigest()[:16]


@dataclass
class ProblemGroup:
    key: str
    members: list[Problem] = field(default_factory=list)

    @property
    def first(self) -> Problem:
        return self.members[0]

    @property
    def since(self) -> float:
        return min(p.since for p in self.members)  # age = the oldest

    @property
    def check(self) -> str:
        return check_and_object(self.first)[0]

    @property
    def objects(self) -> list[str]:
        return [check_and_object(p)[1] for p in self.members]

    @property
    def acked(self) -> bool:
        return self.first.acked

    def label(self) -> str:
        """``node1-6 / Reboot Required (6)``."""
        return f"{compress_objects(self.objects)} / {self.check} ({len(self.members)})"


def compress_objects(objs: Sequence[str]) -> str:
    """``node1``, ``node2``, ``node3`` -> ``node1-3``; one contiguous numbered run is a range, anything else is
    ``node1, node3 +4`` (the first two, then how many more)."""
    parts = [_TRAIL.match(o) for o in objs]
    if objs and all(parts):
        fixes = {(m.group(1), m.group(3)) for m in parts if m}
        if len(fixes) == 1:
            pre, suf = next(iter(fixes))
            digits = sorted((int(m.group(2)), m.group(2)) for m in parts if m)
            nums = [n for n, _ in digits]
            if len(set(nums)) == len(nums) and nums[-1] - nums[0] == len(nums) - 1 and len(nums) > 1:
                return f"{pre}{digits[0][1]}-{digits[-1][1]}{suf}"  # as written: web01-12
    shown = list(objs[:2])
    out = ", ".join(shown)
    return out + (f" +{len(objs) - 2}" if len(objs) > 2 else "")


def group_problems(problems: Sequence[Problem], mode: str = "auto") -> list["Problem | ProblemGroup"]:
    """The list as rows: a Problem stands alone, a ProblemGroup holds two or more that are alike. Order follows
    the first member of each. Source problems (stale/failed) are never grouped."""
    if mode == "off":
        return list(problems)
    sigs = [None if p.synthetic else _signature(p) for p in problems]
    count: dict[tuple, int] = {}
    for s in sigs:
        if s is not None:
            count[s] = count.get(s, 0) + 1
    out: list[Problem | ProblemGroup] = []
    made: dict[tuple, ProblemGroup] = {}
    for p, s in zip(problems, sigs):
        if s is None or count[s] < 2:
            out.append(p)
            continue
        g = made.get(s)
        if g is None:
            g = made[s] = ProblemGroup(group_key(s))
            out.append(g)
        g.members.append(p)
    return out


def find_group(problems: Sequence[Problem], key: str) -> ProblemGroup | None:
    """The group with ``key`` among ``problems`` (always grouped by the same rules the list uses), else None."""
    if not key or not key.startswith(GROUP_PREFIX):
        return None
    return next((r for r in group_problems(problems) if isinstance(r, ProblemGroup) and r.key == key), None)
