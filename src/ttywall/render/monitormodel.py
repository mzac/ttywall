"""What a monitoring page shows (#832): the problems of a source folded into causes, what is handled, the source's own
health and the history it keeps. Built for ``icinga``; nothing here knows Icinga, so other monitoring sources can use
it by publishing the same labels and facts (docs/INTERFACES.md 30). Used by the graphics page, the pixel box and the
text of the ``status`` widget. Hashable, so a picture is drawn again only when it changes. Pure: no Pillow, no I/O.

Item labels read: ``host``, ``service``, ``state`` (the source's word), ``soft``, ``parent`` (key of the problem it is
behind), ``handled`` (``ack``, ``downtime``, ``maintenance``), ``handled_since``, ``until``, ``comment``, ``agent``
(the kind of agent or connection failure, set only when the check could not reach what it asks;
``plugins/_agentfail.py``)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence

from ttywall.core.messages import clean
from ttywall.core.state import Severity, SourceState
from ttywall.render.transitmodel import clock_text, zone

STEP = 300
NEW_UNDER = 30 * 60
WEEK = 7 * 86400
ORDER = {"crit": 0, "warn": 1, "unknown": 2}
LEVEL_WORD = {"crit": "critical", "warn": "warning", "unknown": "unknown"}
HOW = {"ack": "acknowledged", "downtime": "downtime", "maintenance": "maintenance"}
MAX_CAUSES = 40         # more never fit on a screen; the rest is counted
MAX_HANDLED = 20


@dataclass(frozen=True)
class Problem:
    key: str
    host: str
    service: str
    level: str
    word: str
    title: str
    detail: str
    since: float
    handled: str
    handled_since: float
    until: float
    comment: str
    parent: str
    agent: str = ""


@dataclass(frozen=True)
class Cause:
    level: str
    word: str
    title: str
    tag: str                    # what is behind it
    detail: str                 # the check output
    since: float
    n: int                      # problems in it
    new: bool
    age: str
    crit: int                   # critical problems in it


@dataclass(frozen=True)
class Handled:
    level: str
    title: str
    how: str
    note: str
    n: int


@dataclass(frozen=True)
class Health:
    label: str
    value: str
    note: str
    level: str                  # ok, info or warn


@dataclass(frozen=True)
class Model:
    reason: str = ""                        # "" = current; else why there is nothing to show
    causes: tuple[Cause, ...] = ()          # the first MAX_CAUSES, most severe first
    more: tuple[int, int, int] = (0, 0, 0)  # causes, problems and critical problems not in ``causes``
    newest: Cause | None = None
    biggest: bool = False                   # ``newest`` is the biggest cause (an outage)
    outage: bool = False
    crit: int = 0
    warn: int = 0
    unknown: int = 0
    handled: tuple[Handled, ...] = ()
    n_handled: int = 0
    handled_levels: tuple[int, int, int] = (0, 0, 0)    # critical, warning, unknown of the handled ones
    hosts_up: int = 0
    hosts_down: int = 0
    services: tuple[int, int, int, int] = (0, 0, 0, 0)  # ok, warning, critical, unknown
    soft: int = 0
    long_open: int = 0
    new_hour: int = 0
    rec_hour: int = 0
    last_recovered: tuple[str, str, str, str] | None = None     # title, state word, "3 h 12", "9 min"
    health: tuple[Health, ...] = ()
    history: tuple[tuple[int, int, int, int, int, int] | None, ...] = ()    # one per bucket, oldest first
    hours: int = 12
    since: str = ""                         # when the history begins, while it is shorter than ``hours``
    info: str = ""                          # how the picture is kept current

    @property
    def total(self) -> int:
        return self.crit + self.warn + self.unknown

    @property
    def n_causes(self) -> int:
        return len(self.causes) + self.more[0]

    @property
    def level(self) -> str:
        return "crit" if self.crit else "warn" if self.warn else "unknown" if self.unknown or self.reason else "ok"


# ---------------------------------------------------------------- words
def num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def plural(n: int, word: str) -> str:
    return f"{num(n)} {word}{'' if n == 1 else 's'}"


def age_text(seconds: float) -> str:
    m = max(0, int(seconds // 60))
    if m < 60:
        return f"{m} min"
    if m < 1440:
        return f"{m // 60} h {m % 60:02d}"
    return f"{m // 1440} d"


def _text(x: Any, limit: int = 80) -> str:
    return clean(str(x or "")[:4 * limit], limit)


def _float(x: Any) -> float:
    try:
        f = float(x or 0)
    except (TypeError, ValueError):
        return 0.0
    return f if 0 <= f < 1e11 else 0.0


def _natural(s: str) -> list:
    """Sort key: node2 before node10."""
    return [(int(t), "") if t.isdecimal() else (-1, t) for t in re.split(r"(\d+)", s) if t]


def state_reason(view: Any) -> str:
    """Why the source's values cannot be shown ("" when they can)."""
    if view is None:
        return "source not found"
    st = view.status.state
    if st == SourceState.AUTH_FAILED:
        return "Icinga refused the login"
    if st == SourceState.FAILED:
        return "Icinga cannot be read"
    if "hosts_up" not in view.facts:
        return "waiting for data" if st == SourceState.STALE or not view.items else "not an icinga source"
    return "data is stale" if st == SourceState.STALE else ""


# ---------------------------------------------------------------- problems and causes
def problems(items: Sequence[Any]) -> list[Problem]:
    """The hard problems (warn and crit) among the items; the text is cleaned here."""
    out = []
    for i in items:
        lb = i.labels
        host = _text(lb.get("host"), 60)
        if not host or i.severity < Severity.WARN or lb.get("soft"):
            continue
        word = _text(lb.get("state"), 12).upper()
        level = "unknown" if word == "UNKNOWN" else "crit" if i.severity >= Severity.CRIT else "warn"
        handled = lb.get("handled") or ("ack" if i.upstream_ack else "")
        out.append(Problem(i.key, host, _text(lb.get("service"), 60), level, word or LEVEL_WORD[level].upper(),
                           _text(i.title, 100), _text(i.detail, 90), _float(i.since),
                           handled if handled in HOW else "ack" if handled else "", _float(lb.get("handled_since")),
                           _float(lb.get("until")), _text(lb.get("comment")), str(lb.get("parent") or ""),
                           _text(lb.get("agent"), 60)))
    return out


def _worst(members: Sequence[Problem]) -> str:
    return min((p.level for p in members), key=ORDER.__getitem__)


def _cause(level: str, word: str, title: str, tag: str, detail: str, since: float, members: Sequence[Problem],
           now: float) -> Cause:
    age = age_text(now - since) if since else "–"
    return Cause(level, word, title, tag, detail, since, len(members), bool(since) and now - since < NEW_UNDER, age,
                 sum(1 for p in members if p.level == "crit"))


def causes(probs: Sequence[Problem], now: float, group_checks: int = 3, big: int = 50,
           agent_checks: int = 3) -> list[Cause]:
    """The unhandled problems folded into causes, most severe first, then the big ones, then the newest.

    1. a down host with its services, and the hosts (with theirs) behind it (``parent``);
    2. ``agent_checks`` or more services of one host with the same kind of agent failure (any state);
    3. the same check in the same state on ``group_checks`` or more hosts;
    4. everything else on its own."""
    by_key = {p.key: p for p in probs}
    down = {p.host: p for p in probs if not p.service}
    leads = {p.parent for p in probs if p.parent and not p.handled}     # what other open problems are behind
    groups: dict[str, list[Problem]] = {}
    rest: list[Problem] = []
    for p in probs:
        if p.handled:
            continue
        at = p.parent if p.parent in by_key else ""
        up = by_key.get(at, p)      # the host of p, or of the check that p is behind, may be down itself
        if up.service and up.host in down:
            host = down[up.host]
            at = host.parent if host.parent in by_key else host.key
        if not at and p.service and p.key not in leads:
            rest.append(p)
        else:
            groups.setdefault(at or p.key, []).append(p)
    out: list[Cause] = []
    for key, members in groups.items():
        root = by_key.get(key, members[0])
        others = [p for p in members if p.key != root.key]
        hosts = sum(1 for p in others if not p.service)
        services = sum(1 for p in others if p.service)
        behind = " and ".join(plural(n, w) for n, w in ((hosts, "host"), (services, "service")) if n)
        if root.service:        # a failed check that others depend on
            word, tag = root.word, f"{behind} behind it" if behind else ""
            title = root.title
        else:
            word, title = "DOWN", root.host
            tag = "host down (handled)" if root.handled else "host down" if behind else ""
            if behind:
                tag += f" · {behind} behind it"
        out.append(_cause(_worst(members), word, title, tag, root.detail, root.since, members, now))
    silent: dict[tuple[str, str], list[Problem]] = {}
    for p in rest:
        if p.agent:
            silent.setdefault((p.host, p.agent), []).append(p)
    folded: set[str] = set()
    for (host, _), members in silent.items():
        if len(members) < max(2, agent_checks):
            continue
        folded.update(p.key for p in members)
        members.sort(key=lambda p: (ORDER[p.level], p.since or now, p.service))
        since = min((p.since for p in members if p.since), default=0.0)
        out.append(_cause(members[0].level, members[0].word, host,
                          f"agent not answering, {plural(len(members), 'service')}", members[0].detail, since,
                          members, now))
    same: dict[tuple[str, str], list[Problem]] = {}
    for p in rest:
        if p.key in folded:
            continue
        same.setdefault((p.service, p.level), []).append(p)
    for (service, level), members in same.items():
        members.sort(key=lambda p: -p.since)
        hosts = sorted({p.host for p in members}, key=_natural)
        if len(hosts) < max(2, group_checks):
            out.extend(_cause(p.level, p.word, p.title, "", p.detail, p.since, [p], now) for p in members)
            continue
        names = ", ".join(hosts[:4]) + (f" and {len(hosts) - 4} more" if len(hosts) > 4 else "")
        out.append(_cause(level, members[0].word, service, f"same check on {len(hosts)} hosts",
                          f"{names}  ·  {members[0].detail}", members[0].since, members, now))
    out.sort(key=lambda c: (ORDER[c.level], c.n < big, -c.since, c.title))
    return out


def row_plan(items: Sequence[Cause], height: float, big_h: float = 92, small_h: float = 52, more_h: float = 40,
             big_max: int = 4, hidden: int = 0) -> list[bool]:
    """Which causes get a row and which of them two lines (True): two lines go to the first critical causes only as
    far as every critical cause still gets a row. ``hidden``: causes beyond ``items``."""
    def plan(b: int) -> list[bool]:
        y, rows = 0.0, []
        for i, c in enumerate(items):
            big = i < b and c.level == "crit"
            need = big_h if big else small_h
            if y + need > height - (more_h if len(items) - i > 1 or hidden else 0):
                break
            rows.append(big)
            y += need
        return rows

    flat = plan(0)
    want = min(sum(1 for c in items if c.level == "crit"), len(flat))
    for b in range(big_max, 0, -1):
        rows = plan(b)
        if len(rows) >= want:
            return rows
    return flat


def rest_line(m: Model, shown: int) -> str:
    """The one line for the causes without a row ("" when all have one)."""
    left = m.causes[shown:]
    n = len(left) + m.more[0]
    if not n:
        return ""
    probs = sum(c.n for c in left) + m.more[1]
    crit = sum(c.crit for c in left) + m.more[2]
    return (f"+ {plural(n, 'more cause')}  ·  {plural(probs, 'problem')}  ·  "
            + (f"{num(crit)} critical" if crit else "none critical"))


# ---------------------------------------------------------------- handled
def _note(p: Problem, now: float, tz: str, hour_format: str, comments: bool) -> str:
    comment = p.comment if comments else ""
    if p.handled != "ack":
        parts = []
        if p.until:
            if p.until - now < 86400:
                when = datetime.fromtimestamp(p.until, zone(tz))
                ampm = (" AM" if when.hour < 12 else " PM") if hour_format == "12h" else ""
                parts.append(f"until {clock_text(when, hour_format)}{ampm}")
            else:
                parts.append(f"ends in {age_text(p.until - now)}")
        elif p.since:
            parts.append(f"open {age_text(now - p.since)}")
        return " · ".join(parts + ([comment] if comment else []))
    parts = []
    if p.handled_since:
        parts.append(f"{age_text(now - p.handled_since)} ago")
    elif p.since:
        parts.append(f"open {age_text(now - p.since)}")
    if comment:
        parts.append(comment)
    if p.until > now:
        parts.append(f"ends in {age_text(p.until - now)}")
    return " · ".join(parts)


def handled_rows(probs: Sequence[Problem], now: float, tz: str, hour_format: str, comments: bool) -> list[Handled]:
    """One row per handled problem; several handled services of one host the same way are one row."""
    groups: dict[tuple[str, str], list[Problem]] = {}
    for p in probs:
        if p.handled:
            groups.setdefault((p.host, p.handled), []).append(p)
    out: list[tuple[tuple[int, float], Handled]] = []
    for (host, how), members in groups.items():
        services = [p for p in members if p.service]
        if len(services) > 1:
            members.sort(key=lambda p: (ORDER[p.level], not p.comment))
            title = f"{host} · {plural(len(services), 'service')}"
            together = [(members, title)]
        else:
            together = [([p], p.title) for p in members]
        for group, title in together:
            lead = next((p for p in group if p.comment), group[0])
            level = _worst(group)
            newest = max(p.handled_since or p.since for p in group)
            out.append(((ORDER[level], -newest),
                        Handled(level, title, HOW[how], _note(lead, now, tz, hour_format, comments), len(group))))
    return [h for _, h in sorted(out, key=lambda x: (x[0], x[1].title))]


# ---------------------------------------------------------------- health and history
def health_rows(facts: Any, now: float) -> list[Health]:
    out = []
    every = int(_float(facts.get("read_every")))
    stream = facts.get("stream")
    if stream == "polling":
        out.append(Health("Updates", "polling", f"every {every} s" if every else "", "ok"))
    elif stream == "lost":
        out.append(Health("Event stream", "lost", "", "warn"))
    elif stream:
        at = _float(facts.get("last_event"))
        value = "none yet" if not at else "< 1 min ago" if now - at < 60 else f"{age_text(now - at)} ago"
        out.append(Health("Last event", value, "connected", "ok"))
    if "latency_avg" in facts:
        avg, top = _float(facts.get("latency_avg")), _float(facts.get("latency_max"))
        out.append(Health("Check latency", f"{avg:.1f} s", f"average · longest {top:.{0 if top >= 10 else 1}f} s",
                          "warn" if avg >= 2 or top >= 30 else "ok"))
    if "late_checks" in facts:
        late = int(_float(facts.get("late_checks")))
        out.append(Health("Late checks", num(late), "result overdue", "warn" if late else "ok"))
    if "notifications" in facts:
        on, off = bool(facts.get("notifications")), bool(facts.get("checks_off"))
        out.append(Health("Notifications", "on" if on else "off", "active checks are off" if off else "",
                          "warn" if off or not on else "ok"))
    if "flapping" in facts:
        n = int(_float(facts.get("flapping")))
        out.append(Health("Flapping", num(n), _text(facts.get("flapping_name"), 40) if n else "",
                          "info" if n else "ok"))
    if _float(facts.get("endpoints")):
        total, up = int(_float(facts.get("endpoints"))), int(_float(facts.get("endpoints_connected")))
        missing = _text(facts.get("endpoints_missing"), 40)
        out.append(Health("Cluster", f"{up} of {total}",
                          "endpoints connected" if up >= total else f"{missing} not connected".strip(),
                          "ok" if up >= total else "warn"))
    return out


def history(rows: Any, now: float, hours: int) -> tuple[tuple[int, ...] | None, ...]:
    """``hours`` of buckets ending with the one of ``now``; None where nothing was recorded."""
    have = {}
    for r in rows or ():
        try:
            have[int(r[0]) // STEP] = tuple(int(v) for v in r[:6])
        except (TypeError, ValueError, IndexError):
            continue
    last = int(now // STEP)
    return tuple(have.get(k) for k in range(last - hours * 12 + 1, last + 1))


# ---------------------------------------------------------------- the model
def model(view: Any, now: float, *, tz: str = "UTC", hour_format: str = "24h", hours: int = 12, group_checks: int = 3,
          outage_hosts: int = 10, outage_problems: int = 50, comments: bool = True, agent_checks: int = 3) -> Model:
    reason = state_reason(view)
    if reason:
        return Model(reason=reason, hours=hours)
    f = view.facts
    now = int(now // 60) * 60.0 + 59                    # ages move once a minute
    probs = problems(view.items)
    open_ = [p for p in probs if not p.handled]
    found = causes(probs, now, group_checks, outage_problems, agent_checks)
    handled = [p for p in probs if p.handled]
    hosts_down = int(_float(f.get("hosts_down")))
    outage = hosts_down >= outage_hosts or any(c.n >= outage_problems for c in found)
    newest = None
    if found:
        newest = max(found, key=lambda c: c.n) if outage else max(found, key=lambda c: c.since)
    shown, left = found[:MAX_CAUSES], found[MAX_CAUSES:]
    hist = history(f.get("history"), now, hours)
    last = None
    r = f.get("last_recovered")
    if r:
        last = (_text(r[0]), _text(r[1], 12), age_text(now - _float(r[2])), age_text(_float(r[3])))
    since = ""
    first = next((h[0] for h in hist if h), None)
    if hist and hist[0] is None:
        since = "none yet" if first is None else clock_text(datetime.fromtimestamp(first, zone(tz)), hour_format)
    every = int(_float(f.get("read_every")))
    every_text = f"{every // 60} min" if every >= 120 and every % 60 == 0 else f"{every} s"
    info = (f"polling every {every_text}" if f.get("stream") == "polling"
            else f"event stream · full read every {every_text}") if every else ""
    return Model(
        causes=tuple(shown), more=(len(left), sum(c.n for c in left), sum(c.crit for c in left)), newest=newest,
        biggest=outage, outage=outage, crit=sum(1 for p in open_ if p.level == "crit"),
        warn=sum(1 for p in open_ if p.level == "warn"), unknown=sum(1 for p in open_ if p.level == "unknown"),
        handled=tuple(handled_rows(probs, now, tz, hour_format, comments)[:MAX_HANDLED]), n_handled=len(handled),
        handled_levels=tuple(sum(1 for p in handled if p.level == k) for k in ("crit", "warn", "unknown")),
        hosts_up=int(_float(f.get("hosts_up"))), hosts_down=hosts_down,
        services=tuple(int(_float(f.get(f"services_{k}"))) for k in ("ok", "warning", "critical", "unknown")),
        soft=int(_float(f.get("soft"))),
        long_open=sum(1 for p in open_ if p.since and now - p.since > WEEK),
        new_hour=sum(1 for p in open_ if p.since and now - p.since < 3600),
        rec_hour=sum(h[5] for h in hist[-12:] if h), last_recovered=last,
        health=tuple(health_rows(f, now)), history=hist, hours=hours, since=since, info=info)
