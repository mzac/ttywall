"""Shared base of the ticketing / work-tracking source plugins (issue #94; first user: ``github``).

Imports only ``ttywall.plugin_api``, ``ttywall.plugins._common`` and the standard library, like any built-in. It owns
the normalised ticket, queue-line parsing, the severity logic, the items and facts builder, the privacy modes and the
widgets ``tickets``, ``queues``, ``tiles`` and ``runs``. An adapter authenticates, turns a queue into one read request, maps the
answer to ``Ticket`` objects and calls ``queue_result``. Titles are only kept when ``show: titles`` asks for them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping, Sequence

from ttywall.plugin_api import Canvas, Column, Item, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, SEV_FG, SEV_WORD, Cell, KpiTile, ProblemsWidget,
                                     draw_table, draw_tile_grid, fmt_age, notice, parse_options)

SHOW_MODES = ("ids", "titles", "counts")
PRIORITIES = ("p1", "p2", "p3", "p4", "p5")
NAME_RE = r"^[a-z][a-z0-9_]{0,39}$"
TITLE_MAX = 80
MAX_QUEUES = 20
HISTORY_POINTS = 48  # samples kept per queue for the sparkline fact (one per poll, memory only)
GRACE_POLLS = 3  # a rate-limited poll keeps the last good answer for this many intervals

SEVERITY_DEFAULTS = {"p1": "crit", "p2": "warn", "p3": "info", "p4": "info", "p5": "info", "none": "info",
                     "unassigned_long": "warn",
                     "sla_breached": "crit", "sla_risk": "warn"}

QUEUE_OPTIONS: dict[str, Any] = {"title": str, "max": int, "warn": int, "crit": int, "oldest": str,
                                 "kind": ("ticket", "pr"), "show": SHOW_MODES, "count_only": ("yes", "no")}


@dataclass(frozen=True)
class Ticket:
    """A ticket as the base knows it. ``title`` and ``assignee`` are empty unless the privacy mode fetched them."""

    id: str
    kind: str = "ticket"  # ticket | pr
    priority: str = ""  # p1..p5 or ""
    assigned: bool = False
    group: str = ""  # repository, project or queue name
    opened: float = 0.0
    title: str = ""
    assignee: str = ""
    sla: str = ""  # "" | "risk" | "breached" (a source with service levels, e.g. Jira Service Management)
    in_progress: bool = False  # somebody works on it (a source with such a state, or a label mapped to it)
    on_hold: bool = False  # waiting on somebody else (e.g. Jira's on_hold_statuses): acknowledged, SLA not judged


@dataclass(frozen=True)
class Queue:
    name: str
    query: str
    title: str = ""
    max: int = 25
    warn: int | None = None
    crit: int | None = None
    oldest: float | None = None  # seconds
    kind: str = "ticket"
    show: str | None = None  # None: the instance's mode
    count_only: bool = False
    table: str = ""  # the source's table or kind, for a source that has several (ServiceNow)
    project: str = ""  # the project of this queue, where the source's queries run in one (Azure DevOps)


@dataclass(frozen=True)
class Options:
    """Instance options the severity logic needs."""

    show: str = "ids"
    show_assignee: bool = False
    acked_when: str = "assigned"  # assigned | never
    unassigned_after: float | None = None
    severity: Mapping[str, str] = field(default_factory=lambda: dict(SEVERITY_DEFAULTS))


@dataclass
class QueueResult:
    """One queue's answer: ``total`` open tickets of which ``tickets`` were read, in the order to list them: all count,
    the first ``max`` become items. ``error`` set: the source rejected the query."""

    queue: Queue
    tickets: list[Ticket] = field(default_factory=list)
    total: int = 0
    error: str = ""


class RateLimited(Exception):
    """The source asked to wait (HTTP 429 or the like). Not an authentication failure."""

    def __init__(self, until: float = 0.0) -> None:
        super().__init__("rate limited")
        self.until = until


class Backoff:
    """Rate limit handling of one instance: nothing is asked again before ``Retry-After``, and the last good answer is
    kept (with the fact ``rate_limited``) for ``GRACE_POLLS`` intervals before the source counts as failed."""

    def __init__(self, what: str) -> None:
        self.what = what
        self.not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None

    def hit(self, retry_after: str | None, now: float) -> None:
        text = (retry_after or "").strip()
        wait = float(text) if text.isdigit() else 60.0
        self.not_before = now + min(3600.0, max(5.0, wait))
        raise RateLimited(self.not_before)

    async def run(self, now: float, interval: float, collect: Callable[[], Awaitable[Snapshot]]) -> Snapshot:
        try:
            if self.not_before > now:
                raise RateLimited(self.not_before)
            snap = await collect()
        except RateLimited:
            if self._last is not None and now - self._last[1] < GRACE_POLLS * interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by {self.what} (retry in {max(0, int(self.not_before - now))} s)") from None
        self._last = (snap, now)
        return snap


def parse_duration(text: Any, where: str = "duration") -> float:
    """``90``, ``45s``, ``30m``, ``4h``, ``2d`` -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", str(text))
    if not m:
        raise ValueError(f"{where}: needs a duration such as 30m, 4h or 2d")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def parse_queues(lines: Any, *, max_rows: int = 100, limit: int = MAX_QUEUES,
                 extra: Mapping[str, Any] | None = None) -> list[Queue]:
    """``name | options | query`` per line (the query is the rest of the line). Errors name the line, never the text."""
    out: list[Queue] = []
    for n, line in enumerate(lines or [], 1):
        where = f"queues line {n}"
        parts = str(line).split("|", 2)
        if len(parts) != 3 or not parts[2].strip():
            raise ValueError(f"{where}: expected 'name | options | query'")
        name = parts[0].strip()
        if not re.match(NAME_RE, name):
            raise ValueError(f"{where}: the name must be lowercase letters, digits and _")
        if any(q.name == name for q in out):
            raise ValueError(f"{where}: name {name!r} is used twice")
        o = parse_options(parts[1], {**QUEUE_OPTIONS, **(extra or {})}, where)
        mx = o.get("max", min(25, max_rows))
        if not 1 <= mx <= max_rows:
            raise ValueError(f"{where}: max must be 1 to {max_rows}")
        for k in ("warn", "crit"):
            if k in o and o[k] < 0:
                raise ValueError(f"{where}: {k} must not be negative")
        oldest = parse_duration(o["oldest"], f"{where}: oldest") if "oldest" in o else None
        query = parts[2].strip()
        kind = o.get("kind") or ("pr" if re.search(r"\bis:pr\b", query, re.I) else "ticket")
        out.append(Queue(name, query, o.get("title") or "", mx, o.get("warn"), o.get("crit"), oldest, kind,
                         o.get("show"), o.get("count_only") == "yes", o.get("table") or "",
                         o.get("project") or ""))
    if len(out) > limit:
        raise ValueError(f"queues: at most {limit} queues per source")
    return out


def parse_priority_map(lines: Any, defaults: Mapping[str, str]) -> dict[str, str]:
    """``label = p1`` lines over ``defaults`` (both keyed by lower-case label)."""
    out = {k.lower(): v for k, v in defaults.items()}
    for n, line in enumerate(lines or [], 1):
        label, eq, pri = str(line).rpartition("=")
        pri = pri.strip().lower()
        if not eq or not label.strip() or pri not in PRIORITIES:
            raise ValueError(f"priority_map line {n}: expected 'label = p1' (p1 to p5)")
        out[label.strip().lower()] = pri
    return out


def priority_of(labels: Sequence[str], pmap: Mapping[str, str]) -> str:
    """The most urgent mapped priority among ``labels`` ('' when none maps)."""
    found = [pmap[x.lower()] for x in labels if x.lower() in pmap]
    return min(found) if found else ""


def due_state(due: float, now: float, warn_within: float) -> str:
    """A deadline (epoch seconds) -> "breached" once passed, "risk" within ``warn_within`` seconds of it, else ""."""
    left = due - now
    return "breached" if left <= 0 else "risk" if left <= warn_within else ""


def worst_sla(*states: str) -> str:
    return "breached" if "breached" in states else "risk" if "risk" in states else ""


def sla_properties(order: int, title: str, description: str, within: str = "1h") -> dict[str, Any]:
    """The options ``sla`` (opt-in) and ``sla_warn_within`` of a source with due times."""
    return {
        "sla": {"type": "boolean", "default": False, "title": title, "description": description,
                "x-ttywall": {"order": order, "advanced": True}},
        "sla_warn_within": {"type": "string", "default": within, "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                            "title": "Due soon within", "description": "e.g. 30m, 4h or 2d",
                            "x-ttywall": {"order": order + 1, "advanced": True}},
    }


def sla_severities() -> dict[str, Any]:
    """The two SLA entries of a ``severity`` option."""
    return {k: {"enum": ["ok", "info", "warn", "crit"], "default": SEVERITY_DEFAULTS[k], "title": t}
            for k, t in (("sla_breached", "due time passed"), ("sla_risk", "due soon"))}


def sla_within(config: Mapping[str, Any], default: str = "1h") -> float:
    return parse_duration(str(config.get("sla_warn_within") or "").strip() or default)


def sla_facts(items: Sequence[Item], facts: dict[str, Any]) -> None:
    """Totals over the listed tickets."""
    for word in ("breached", "risk"):
        facts[f"sla_{word}"] = sum(1 for i in items if i.labels.get("sla") == word)


def common_properties(order: int = 10) -> dict[str, Any]:
    """The options every ticket queue adapter has, for its ``config_schema`` (``order``: of the first)."""
    return {
        "show": {"enum": list(SHOW_MODES), "default": "ids", "title": "What to show",
                 "description": "ids: id, priority, age; titles adds the title; counts: only per queue",
                 "x-ttywall": {"order": order}},
        "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                       "description": "assigned: a ticket somebody is assigned to does not flash",
                       "x-ttywall": {"order": order + 1, "advanced": True}},
        "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                             "title": "Unassigned too long after", "description": "e.g. 4h or 1d; empty: off",
                             "x-ttywall": {"order": order + 2, "advanced": True}},
        "show_assignee": {"type": "boolean", "default": False, "title": "Show the assignee",
                          "x-ttywall": {"order": order + 3, "advanced": True}},
    }


def severity_property(names: Mapping[str, str], order: int) -> dict[str, Any]:
    """The ``severity`` option: ``names`` maps a condition to its form title."""
    return {"type": "object", "additionalProperties": False, "title": "Severity mapping",
            "description": "What each condition means here",
            "properties": {k: {"enum": ["ok", "info", "warn", "crit"], "default": SEVERITY_DEFAULTS[k], "title": t}
                           for k, t in names.items()},
            "x-ttywall": {"order": order, "advanced": True}}


def options_of(config: Mapping[str, Any]) -> Options:
    """``Options`` from a source's configuration (``common_properties`` and ``severity``)."""
    ua = str(config.get("unassigned_after") or "").strip()
    return Options(show=config.get("show") or "ids", show_assignee=bool(config.get("show_assignee")),
                   acked_when=config.get("acked_when") or "assigned",
                   unassigned_after=parse_duration(ua) if ua else None,
                   severity={**SEVERITY_DEFAULTS, **(config.get("severity") or {})})


def worst_first(tickets: Sequence[Ticket], now: float, o: Options) -> list[Ticket]:
    """Most severe (then oldest) first, for a source that cannot sort that way itself."""
    return sorted(tickets, key=lambda t: (-int(ticket_severity(t, now, o)), t.priority or "p9", t.opened, t.id))


def snapshot_parts(results: Sequence[QueueResult], now: float, o: Options,
                   history: dict[str, list[int]]) -> tuple[list[Item], dict[str, Any]]:
    """Items and facts of all queues, with totals and history."""
    items: list[Item] = []
    facts: dict[str, Any] = {}
    taken: set[str] = set()
    for res in results:
        qi, qf = queue_result(res, now, o, taken)
        items += qi
        facts.update(qf)
    totals(results, facts)
    record_history(history, results, facts)
    return items, facts


def clean(text: Any, limit: int = TITLE_MAX) -> str:
    """Printable characters only, whitespace collapsed, cut to ``limit`` (text from a source is untrusted)."""
    s = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return s[:limit]


def effective_show(q: Queue, o: Options) -> str:
    """A queue may be stricter than the instance, never looser."""
    order = {"counts": 0, "ids": 1, "titles": 2}
    mine = q.show or o.show
    return mine if order[mine] <= order[o.show] else o.show


def sev(o: Options, name: str) -> Severity:
    return Severity.parse(o.severity.get(name) or SEVERITY_DEFAULTS.get(name, "info"))


def ticket_severity(t: Ticket, now: float, o: Options) -> Severity:
    s = sev(o, t.priority or "none")
    if (o.unassigned_after is not None and not t.assigned and t.opened and now - t.opened > o.unassigned_after):
        s = max(s, sev(o, "unassigned_long"))
    if t.sla == "breached":
        s = max(s, sev(o, "sla_breached"))
    elif t.sla == "risk":
        s = max(s, sev(o, "sla_risk"))
    return s


def _tag(t: Ticket) -> str:
    return t.priority.upper() if t.priority else "-"


def queue_result(res: QueueResult, now: float, o: Options, taken: set[str]) -> tuple[list[Item], dict[str, Any]]:
    """Items and facts of one queue. ``taken`` holds the item keys already used by an earlier queue: a ticket in two
    queues is listed once, under the first."""
    q = res.queue
    name = q.name
    title = q.title or q.name
    if res.error:
        return ([Item(f"queue/{name}", title, Severity.UNKNOWN, res.error[:80],
                      labels={"kind": "queue", "queue": name, "error": "1"})], {})
    show = effective_show(q, o)
    tickets = res.tickets
    counts = {p: sum(1 for t in tickets if t.priority == p) for p in PRIORITIES}
    unassigned = [t for t in tickets if not t.assigned]
    pool = tickets if q.kind == "pr" else unassigned
    oldest_age = max((now - t.opened for t in pool if t.opened), default=0.0)
    worst = Severity.OK
    items: list[Item] = []
    listed = min(len(tickets), q.max)
    for n, t in enumerate(tickets):
        s = ticket_severity(t, now, o)
        worst = max(worst, s)
        if n >= listed or show == "counts" or q.count_only:
            continue
        key = f"{t.kind}/{t.id}"
        if key in taken:
            continue
        taken.add(key)
        alert = t.kind == "alert"  # an alert is acknowledged, not assigned
        acked_word = ("acknowledged" if alert else "assigned") if t.assigned else ("unacknowledged" if alert else "unassigned")
        detail = " - ".join(x for x in (_tag(t), t.group, acked_word,
                                        "on hold" if t.on_hold else "in progress" if t.in_progress else "",
                                        {"risk": "SLA at risk", "breached": "SLA breached"}.get(t.sla, "")) if x)
        state = "on_hold" if t.on_hold else "in_progress" if t.in_progress else ("acknowledged" if alert else "assigned") if t.assigned else "open"
        labels = {"kind": t.kind, "queue": name, "priority": t.priority or "none", "id": t.id, "group": t.group,
                  "state": state, "assigned": "yes" if t.assigned else "no"}
        if t.sla:
            labels["sla"] = t.sla
        if show == "titles" and t.title:
            labels["title"] = clean(t.title)
        if o.show_assignee and t.assignee:
            labels["assignee"] = clean(t.assignee, 40)
        label_title = f"{t.id} {clean(t.title)}" if show == "titles" and t.title else t.id
        items.append(Item(key, label_title, s, detail[:80], since=t.opened or None,
                          upstream_ack=t.on_hold or ((t.assigned or t.in_progress) and o.acked_when == "assigned" and not t.sla),  # a service level at stake still flashes
                          labels=labels))
    qs = Severity.OK
    if q.crit is not None and res.total >= q.crit:
        qs = Severity.CRIT
    elif q.warn is not None and res.total >= q.warn:
        qs = Severity.WARN
    if q.oldest is not None and oldest_age > q.oldest:
        qs = max(qs, Severity.WARN)
    if show == "counts":
        qs = max(qs, worst)
    bits = [f"{res.total} open"]
    if counts["p1"]:
        bits.append(f"{counts['p1']} P1")
    if unassigned and not q.count_only:
        bits.append(f"{len(unassigned)} {'unacknowledged' if unassigned[0].kind == 'alert' else 'unassigned'}")
    items.append(Item(f"queue/{name}", title, qs, ", ".join(bits)[:80],
                      labels={"kind": "queue", "queue": name, "open": str(res.total)}))
    facts: dict[str, Any] = {f"{name}_open": res.total, f"{name}_truncated": 1 if res.total > listed else 0}
    if not q.count_only:
        for p in PRIORITIES:
            facts[f"{name}_{p}"] = counts[p]
        facts[f"{name}_unassigned"] = len(unassigned)
        facts[f"{name}_oldest_age"] = int(oldest_age)
        if show != "counts":
            facts[f"{name}_more"] = max(0, res.total - listed)  # found by the search, not listed
    return items, facts


def record_history(store: dict[str, list[int]], results: Sequence[QueueResult], facts: dict[str, Any]) -> None:
    """Append each good queue's open count to ``store`` (kept by the adapter, which may save it: ``load_history``) and publish the last
    ``HISTORY_POINTS`` as the fact ``<queue>_history``. A queue no longer configured is forgotten."""
    names = {r.queue.name for r in results}
    for gone in [k for k in store if k not in names]:
        del store[gone]
    for r in results:
        h = store.setdefault(r.queue.name, [])
        if not r.error:  # a failed poll adds no point, but the history so far stays published
            h.append(r.total)
            del h[:-HISTORY_POINTS]
        if h:
            facts[f"{r.queue.name}_history"] = list(h)


def load_history(saved: Any) -> dict[str, list[int]]:
    """The history ``record_history`` filled, as read back from ``ctx.load_state()``; anything odd is dropped."""
    out: dict[str, list[int]] = {}
    for name, points in (saved.items() if isinstance(saved, dict) else ()):
        if isinstance(name, str) and isinstance(points, list):
            out[name] = [p for p in points if isinstance(p, int) and not isinstance(p, bool) and p >= 0][-HISTORY_POINTS:]
    return out


def totals(results: Sequence[QueueResult], facts: dict[str, Any]) -> None:
    ok = [r for r in results if not r.error]
    facts["open"] = sum(r.total for r in ok)
    facts["p1"] = sum(1 for r in ok for t in r.tickets if t.priority == "p1")
    facts["unassigned"] = sum(1 for r in ok for t in r.tickets if not t.assigned)
    facts["queues"] = len(results)
    facts["queues_failed"] = len(results) - len(ok)


# ---- widgets -------------------------------------------------------------------------------------------------------

TICKET_COLUMNS = (
    Column("ID", 8, 10, "l", 30),
    Column("PRI", 3, 9),
    Column("AGE", 3, 8, "r"),
    Column("TITLE", 10, 5),
    Column("QUEUE", 6, 3, "l", 14),
    Column("STATE", 6, 2),
    Column("ASSIGNEE", 8, 1, "l", 16),
)
QUEUE_COLUMNS = (
    Column("QUEUE", 8, 10, "l", 24),
    Column("OPEN", 4, 9, "r"),
    Column("P1", 2, 8, "r"),
    Column("P2", 2, 6, "r"),
    Column("P3+", 3, 4, "r"),
    Column("UNASS", 5, 7, "r"),
    Column("OLDEST", 6, 5, "r"),
)
RUN_COLUMNS = (
    Column("REPO", 10, 8, "l", 30),
    Column("WORKFLOW", 8, 10, "l", 22),
    Column("BRANCH", 6, 5, "l", 16),
    Column("RESULT", 6, 9),
    Column("AGE", 3, 7, "r"),
)


def _opt_int(options: Mapping[str, Any] | None, key: str) -> int | None:
    v = (options or {}).get(key)
    return int(v) if v else None


class TicketsWidget:
    """Open tickets and pull requests, worst first. Options: ``queue`` (name), ``max``, ``sort`` (severity|age),
    ``only`` (all|problems|unassigned)."""

    size_hints = SizeHints((32, 8), (80, 16), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.queue = str(o.get("queue") or "")
        self.max = _opt_int(o, "max")
        self.sort = o.get("sort") if o.get("sort") in ("severity", "age") else "severity"
        self.only = o.get("only") if o.get("only") in ("all", "problems", "unassigned") else "all"

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = [i for i in view.items if i.labels.get("kind") in ("ticket", "pr", "alert")]
        if self.queue:
            items = [i for i in items if i.labels.get("queue") == self.queue]
        if self.only == "problems":
            items = [i for i in items if i.severity >= Severity.WARN]
        elif self.only == "unassigned":
            items = [i for i in items if i.labels.get("assigned") == "no"]
        oldest_first = lambda i: i.since or view.now  # noqa: E731
        if self.sort == "age":
            items.sort(key=lambda i: (oldest_first(i), i.key))
        else:
            items.sort(key=lambda i: (-int(i.severity), oldest_first(i), i.key))
        if self.max:
            items = items[: self.max]
        if not items:
            notice(canvas, view, "no tickets" if view.items else "no data")
            return
        more = 0  # tickets the search found but did not list (over the queue's max)
        if self.only == "all":
            names = [self.queue] if self.queue else [i.labels.get("queue", "") for i in view.items
                                                     if i.labels.get("kind") == "queue"]
            more = sum(int(view.facts.get(f"{n}_more", 0) or 0) for n in names)
        rows = []
        owners = {lb.get("id", "").split("/", 1)[0] for lb in (i.labels for i in items) if "/" in lb.get("id", "")}
        strip = len(owners) == 1 and all("/" in i.labels.get("id", "") for i in items)  # one owner: drop it
        for i in items:
            lb = i.labels
            pri = lb.get("priority", "none")
            tid = lb.get("id", i.title)
            rows.append((Cell(tid.split("/", 1)[1] if strip else tid, SEV_FG.get(i.severity, C_GREY), i.severity >= Severity.WARN),
                         Cell("-" if pri == "none" else pri.upper(), SEV_FG.get(i.severity, C_GREY)),
                         fmt_age(view.now - i.since) if i.since else "-", Cell(lb.get("title", ""), C_WHITE),
                         lb.get("queue", ""), lb.get("state", "").replace("_", " "), lb.get("assignee", "")))
        if not more or canvas.h < 3:
            draw_table(canvas, TICKET_COLUMNS, rows)
            return
        # one last line for everything not shown: rows the box has no room for plus what the search did not list
        body = canvas.sub(0, 0, canvas.w, canvas.h - 1)
        room = body.h - (1 if body.h > 1 else 0)
        if len(rows) > room:
            more += len(rows) - room
            rows = rows[:room]
        y = draw_table(body, TICKET_COLUMNS, rows)
        canvas.text_ellipsis(0, y, f"+{more} more", canvas.w, C_DIM)


class QueuesWidget:
    """One row per queue, coloured by the queue's severity. Options: ``max``."""

    size_hints = SizeHints((32, 6), (80, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.max = _opt_int(options, "max")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        qs = [i for i in view.items if i.labels.get("kind") == "queue"]
        qs.sort(key=lambda i: (-int(i.severity), i.title))
        if self.max:
            qs = qs[: self.max]
        if not qs:
            notice(canvas, view, "no queues")
            return
        f = view.facts
        rows = []
        for i in qs:
            n = i.labels.get("queue", "")
            fg = SEV_FG.get(i.severity, C_GREY)
            if i.labels.get("error"):
                rows.append((Cell(i.title, fg, True), Cell("?", fg), "", "", "", "", ""))
                continue
            p3 = sum(int(f.get(f"{n}_{p}", 0) or 0) for p in ("p3", "p4", "p5"))
            oldest = f.get(f"{n}_oldest_age")
            rows.append((Cell(i.title, fg, i.severity >= Severity.WARN), Cell(str(f.get(f"{n}_open", "-")), fg, True),
                         str(f.get(f"{n}_p1", "-")), str(f.get(f"{n}_p2", "-")),
                         str(p3) if f"{n}_p3" in f else "-", str(f.get(f"{n}_unassigned", "-")),
                         fmt_age(oldest) if oldest else "-"))
        draw_table(canvas, QUEUE_COLUMNS, rows)


def tile_note(facts: Mapping[str, Any], name: str) -> str:
    """The note line of a queue's tile: ``3 unassigned, oldest 4d`` (nothing for a queue that only counts)."""
    bits = []
    unassigned, oldest = facts.get(f"{name}_unassigned"), facts.get(f"{name}_oldest_age")
    if unassigned:
        bits.append(f"{unassigned} unassigned")
    if oldest:
        bits.append(f"oldest {fmt_age(oldest)}")
    return ", ".join(bits)


class TilesWidget:
    """One tile per queue: the open count, coloured by the queue's severity, with its history. Options: ``queue``
    (only this one), ``max``, ``size`` (auto|small|big), ``note`` (a line with the unassigned count and the oldest age)."""

    size_hints = SizeHints((24, 4), (80, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.queue = str(o.get("queue") or "")
        self.max = _opt_int(o, "max")
        self.size = o.get("size") if o.get("size") in ("auto", "small", "big") else "auto"
        self.note = bool(o.get("note"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        qs = [i for i in view.items if i.labels.get("kind") == "queue"]
        if self.queue:
            qs = [i for i in qs if i.labels.get("queue") == self.queue]
        if self.max:
            qs = qs[: self.max]
        if not qs:
            notice(canvas, view, "no queues")
            return
        tiles = []
        for i in qs:
            n = i.labels.get("queue", "")
            fg = SEV_FG.get(i.severity, C_GREY)
            if i.labels.get("error"):
                tiles.append(KpiTile(i.title, "?", fg, dim=True))
                continue
            total = int(view.facts.get(f"{n}_open", 0) or 0)
            p1 = int(view.facts.get(f"{n}_p1", 0) or 0)
            hist = [float(v) for v in view.facts.get(f"{n}_history") or () if isinstance(v, (int, float))]
            tiles.append(KpiTile(f"{i.title} ({p1} P1)" if p1 else i.title, str(total), fg, number=str(total),
                                 series=hist, note=tile_note(view.facts, n) if self.note else ""))
        draw_tile_grid(canvas, tiles, min_w=20, size=self.size)


class RunsWidget:
    """CI runs (the latest completed run per workflow). Options: ``max``, ``only_problems``."""

    size_hints = SizeHints((32, 6), (80, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = _opt_int(o, "max")
        self.only_problems = bool(o.get("only_problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        runs = [i for i in view.items if i.labels.get("kind") == "run"]
        if self.only_problems:
            runs = [i for i in runs if i.severity >= Severity.WARN]
        runs.sort(key=lambda i: (-int(i.severity), i.key))
        if self.max:
            runs = runs[: self.max]
        if not runs:
            notice(canvas, view, "no runs" if not self.only_problems else "all runs fine")
            return
        rows = []
        owners = {i.labels.get("repo", "").split("/", 1)[0] for i in runs}
        strip = len(owners) == 1  # one owner: drop it
        for i in runs:
            lb = i.labels
            fg = SEV_FG.get(i.severity, C_GREY)
            repo = lb.get("repo", "")
            rows.append((Cell(repo.split("/", 1)[1] if strip and "/" in repo else repo, C_WHITE), lb.get("workflow", ""), Cell(lb.get("branch", ""), C_DIM),
                         Cell(lb.get("result", SEV_WORD[i.severity]), fg, i.severity >= Severity.WARN),
                         fmt_age(view.now - i.since) if i.since else "-"))
        draw_table(canvas, RUN_COLUMNS, rows)


def widgets() -> dict[str, Any]:
    return {"tickets": TicketsWidget, "queues": QueuesWidget, "tiles": TilesWidget, "runs": RunsWidget,
            "problems": ProblemsWidget}
