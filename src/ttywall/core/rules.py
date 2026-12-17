"""User rules: evaluated after the plugin, before the store (docs/architecture.md 3.3).

A rule is a mapping ``{match: {source, key, labels}, action: ignore | cap: sev |
raise: sev | rename: fmt | for: duration}``. Rules apply in list order to each
item; there is no expression language.
"""

from __future__ import annotations

import fnmatch
import logging
import time
from dataclasses import replace
from typing import Any, Callable, Mapping, Sequence

from ttywall.config import parse_duration
from ttywall.core.severity import Severity, is_problem
from ttywall.core.state import Item, Snapshot

log = logging.getLogger(__name__)


class _Rule:
    __slots__ = ("source", "key", "labels", "ignore", "cap", "raise_", "rename", "hold")

    def __init__(self, spec: Mapping[str, Any]) -> None:
        m = spec.get("match") or {}
        self.source: str | None = m.get("source")
        self.key: str | None = m.get("key")
        self.labels: Mapping[str, str] = m.get("labels") or {}
        self.ignore = spec.get("action") == "ignore"
        self.cap = Severity.parse(spec["cap"]) if "cap" in spec else None
        self.raise_ = Severity.parse(spec["raise"]) if "raise" in spec else None
        self.rename: str | None = spec.get("rename")
        self.hold: float | None = parse_duration(spec["for"]) if "for" in spec else None

    def matches(self, source_id: str, item: Item) -> bool:
        if self.source is not None and not fnmatch.fnmatchcase(source_id, self.source):
            return False
        if self.key is not None and not fnmatch.fnmatchcase(item.key, self.key):
            return False
        return all(item.labels.get(k) == v for k, v in self.labels.items())


class RuleSet:
    def __init__(self, rules: Sequence[Mapping], clock: Callable[[], float] = time.time) -> None:
        self._rules = [_Rule(r) for r in rules]
        self._clock = clock
        # (rule index, source, item key) -> when it first held a problem severity
        self._since: dict[tuple[int, str, str], float] = {}
        # (source, item key) -> the raw item currently held back by a ``for:``
        self._held: dict[tuple[str, str], tuple[float, Item]] = {}

    def __bool__(self) -> bool:
        return bool(self._rules)

    def apply(self, source_id: str, snapshot: Snapshot) -> Snapshot:
        if not self._rules:
            return snapshot
        now = self._clock()
        items: list[Item] = []
        touched: set[tuple[int, str, str]] = set()
        for item in snapshot.items:
            self._held.pop((source_id, item.key), None)
            out = self._apply_item(source_id, item, now, touched)
            if out is not None:
                items.append(out)
        self._prune(source_id, snapshot, touched)
        return replace(snapshot, items=tuple(items))

    def matured(self) -> dict[str, list[Item]]:
        """Raw items whose ``for:`` hold has run out since they were last
        published, by source. The scheduler re-applies them (as a partial
        snapshot) from its sweep so a hold is promoted even when the plugin
        publishes nothing new (watch plugins, partial snapshots)."""
        now = self._clock()
        out: dict[str, list[Item]] = {}
        for (sid, key), (until, item) in list(self._held.items()):
            if now >= until:
                out.setdefault(sid, []).append(item)
        return out

    def _apply_item(
        self, source_id: str, item: Item, now: float, touched: set[tuple[int, str, str]]
    ) -> Item | None:
        raw = item
        for idx, rule in enumerate(self._rules):
            if not rule.matches(source_id, item):
                continue
            if rule.ignore:
                return None
            sev = item.severity
            if rule.cap is not None:
                sev = min(sev, rule.cap)
            if rule.raise_ is not None:
                sev = max(sev, rule.raise_)
            if sev != item.severity:
                item = replace(item, severity=sev)
            if rule.rename is not None:
                try:
                    title = rule.rename.format(title=item.title, key=item.key, labels=dict(item.labels))
                except (KeyError, IndexError, ValueError, AttributeError):
                    log.warning("rule %d: bad rename template", idx)
                    title = item.title
                item = replace(item, title=title)
            if rule.hold is not None:
                k = (idx, source_id, item.key)
                if is_problem(item.severity):
                    touched.add(k)
                    first = self._since.setdefault(k, now)
                    if now - first < rule.hold:
                        until = first + rule.hold
                        prev = self._held.get((source_id, raw.key))
                        if prev is None or until > prev[0]:
                            self._held[(source_id, raw.key)] = (until, raw)
                        item = replace(item, severity=Severity.OK)
                    elif item.since is None:
                        item = replace(item, since=first)
                # not a problem: state is dropped by _prune (not touched)
        return item

    def _prune(self, source_id: str, snapshot: Snapshot, touched: set[tuple[int, str, str]]) -> None:
        """Forget ``for`` state for items that are ok now or disappeared."""
        seen = {i.key for i in snapshot.items}
        removed = set(snapshot.removed)
        for k in [k for k in self._since if k[1] == source_id]:
            if k in touched:
                continue
            if snapshot.partial and k[2] not in seen and k[2] not in removed:
                continue  # partial merge: absent items are unchanged
            del self._since[k]
        for sk in [sk for sk in self._held if sk[0] == source_id]:
            if snapshot.partial and sk[1] not in removed:
                continue
            if not snapshot.partial and sk[1] in seen:
                continue
            del self._held[sk]

    def forget(self, source_id: str) -> None:
        """Drop all ``for:`` state of a source (removed by a config reload)."""
        for k in [k for k in self._since if k[1] == source_id]:
            del self._since[k]
        for sk in [sk for sk in self._held if sk[0] == source_id]:
            del self._held[sk]
