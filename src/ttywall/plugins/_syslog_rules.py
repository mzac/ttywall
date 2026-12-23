"""Rules of the ``syslog`` source that turn lines into problems (docs/plugins/syslog.md).

Everything is in memory: what a rule has seen is lost with the instance, so its items clear on a restart. An item
carries the rule's name and the host; a line (and the value of a named group, which is a piece of a line) only when the
rule says ``include_line``. All tables are bounded: host names and group values come from the sender.
"""

from __future__ import annotations

import fnmatch
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

import ttywall.plugins._syslog as sl
from ttywall.plugin_api import Item, Severity

RULES_MAX = 20
ITEMS_MAX = 100             # live items of one instance; further matches are summed up in one item
TRACKED_MAX = 1000          # (rule, host, group) combinations watched
GROUP_MAX = 64
TEXT_MAX = 200              # characters of a line in an item (include_line)


@dataclass
class Rule:
    name: str
    severity: Severity
    pattern: sl.Pattern | None
    level: int                  # this severity and worse (7 = any)
    app: str
    host: str
    count: int
    window: float
    hold: float
    group: str
    include_line: bool


@dataclass
class _State:
    rule: Rule
    host: str
    value: str                  # of the named group
    number: int                 # stands for the value in the item's key when lines are not included
    hits: deque = field(default_factory=deque)
    active: bool = False
    since: float = 0.0
    last: float = 0.0           # when the condition last held
    line: str = ""


class Rules:
    def __init__(self, rules: Sequence[Rule], clock: Callable[[], float]) -> None:
        self.rules = tuple(rules)[:RULES_MAX]
        self.clock = clock
        self.states: OrderedDict[tuple[str, str, str], _State] = OrderedDict()
        self.active = 0
        self._number = 0
        self._more_until = 0.0
        self._looked = 0.0
        self._more = Severity.WARN

    @property
    def patterns(self) -> list[sl.Pattern]:
        return [r.pattern for r in self.rules if r.pattern is not None]

    def see(self, p: sl.Parsed) -> None:
        """One accepted (already redacted) line. Bounded and synchronous."""
        now = self.clock()
        for rule in self.rules:
            if p.severity > rule.level:
                continue
            if rule.app and not fnmatch.fnmatchcase(p.app.lower(), rule.app):
                continue
            if rule.host and not fnmatch.fnmatchcase(p.host.lower(), rule.host):
                continue
            value = ""
            if rule.pattern is not None:
                if rule.group:
                    found = rule.pattern.match(p.message)
                    if found is None:
                        continue
                    value = (found.group(rule.group) or "")[:GROUP_MAX]
                elif not rule.pattern.search(p.message):
                    continue
            self._hit(rule, p, value, now)

    def _hit(self, rule: Rule, p: sl.Parsed, value: str, now: float) -> None:
        key = (rule.name, p.host, value)
        state = self.states.get(key)
        if state is None:
            if len(self.states) >= TRACKED_MAX and not self._evict():
                self._overflow(rule, now)
                return
            self._number += 1
            state = self.states[key] = _State(rule, p.host, value, self._number, deque(maxlen=rule.count))
        else:
            self.states.move_to_end(key)
        if state.active and now - state.last > rule.hold:
            self._clear(state)
        state.hits.append(now)
        if len(state.hits) < rule.count or now - state.hits[0] > rule.window:
            return
        if not state.active:
            if self.active >= ITEMS_MAX and abs(now - self._looked) >= 1.0:    # not on every line of a storm
                self.expire()
            if self.active >= ITEMS_MAX:
                self._overflow(rule, now)
                return
            state.active, state.since = True, now
            self.active += 1
        state.last = now
        if rule.include_line:
            state.line = p.message[:TEXT_MAX]

    def _evict(self) -> bool:
        """Forget the combination quiet the longest that has no item."""
        for key, state in self.states.items():
            if not state.active:
                del self.states[key]
                return True
        return False

    def _overflow(self, rule: Rule, now: float) -> None:
        if now >= self._more_until:
            self._more = rule.severity
        self._more = max(self._more, rule.severity)
        self._more_until = max(self._more_until, now + rule.hold)

    def _clear(self, state: _State) -> None:
        state.active = False
        state.hits.clear()
        state.line = ""
        self.active -= 1

    def expire(self) -> None:
        now = self._looked = self.clock()
        for state in self.states.values():
            if state.active and now - state.last > state.rule.hold:
                self._clear(state)

    def items(self) -> list[Item]:
        self.expire()
        out: list[Item] = []
        for state in self.states.values():
            if not state.active:
                continue
            rule, host = state.rule, state.host.replace("/", "_")
            key, detail = f"rule/{rule.name}/{host}", f"{rule.name} on {host}"
            if rule.group and rule.include_line:
                key += "/" + state.value.replace("/", "_")
                detail += f" ({state.value})"
            elif rule.group:
                key += f"/{state.number}"
            if rule.include_line:
                detail += f": {state.line}"
            out.append(Item(key, f"{host} / {rule.name}", rule.severity, detail, since=state.since))
        if self.clock() < self._more_until:
            out.append(Item("rules", "syslog", self._more,
                            f"more than {ITEMS_MAX} rule matches at once: the others are not listed"))
        return out


def rules_of(entries: Any, seconds: Callable[[Any], float]) -> list[Rule]:
    out: list[Rule] = []
    for e in (entries or [])[:RULES_MAX]:
        name = str(e["name"])
        pattern = str(e.get("pattern") or "")
        level = str(e.get("level") or "debug")
        out.append(Rule(
            name, Severity.CRIT if e.get("severity") == "crit" else Severity.WARN,
            sl.Pattern(pattern, f"rule {name}") if pattern else None,
            sl.SEVERITIES.index(level) if level in sl.SEVERITIES else 7,
            str(e.get("app") or "").lower(), str(e.get("host") or "").lower(), int(e.get("count") or 1),
            seconds(e.get("window")) or 300.0, seconds(e.get("hold")) or 600.0, str(e.get("group") or ""),
            bool(e.get("include_line"))))
    return out


def rule_error(e: Mapping[str, Any], names: set[str]) -> tuple[str, str] | None:
    """``(field, rule)`` for an entry that cannot be used, else None. ``names`` collects the names seen."""
    name = str(e.get("name", ""))
    if name in names:
        return "name", "name-used-twice"
    names.add(name)
    pattern = str(e.get("pattern") or "")
    if pattern:
        bad = sl.pattern_error(pattern)
        if bad:
            return "pattern", bad
    elif not (e.get("level") or e.get("app") or e.get("host") or int(e.get("count") or 1) > 1):
        return "pattern", "pattern-level-program-or-host-needed"
    group = str(e.get("group") or "")
    if group and (not pattern or group not in sl.regex.compile(pattern).groupindex):
        return "group", "no-such-named-group"
    return None
