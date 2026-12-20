"""pagerduty plugin: open incidents and who is on call (docs/plugins/pagerduty.md). Read-only: a closed allow-list of
``GET`` requests (incidents, on-calls, abilities), checked before every request."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
import ttywall.plugins._tickets as T
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, SEV_FG, Cell, draw_table, fmt_age, notice, parse_iso,
                                     parse_options, read_capped)

DEFAULT_URL = "https://api.pagerduty.com"
MAX_BODY = 8 * 1024 * 1024
PAGE = 100  # PagerDuty's largest page
MAX_ROWS = 200  # incidents listed per queue
MAX_PAGES = 5
MAX_ONCALLS = 20
GRACE_POLLS = 3

# the closed allow-list: every request is a GET to one of these paths
ALLOWED = (re.compile(r"^/incidents$"), re.compile(r"^/oncalls$"), re.compile(r"^/abilities$"))

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SEV_CHOICES = ["ok", "info", "warn", "crit"]
NAMES = ("full", "initials", "hidden")
PRIO_RE = re.compile(r"^P([1-5])$", re.I)
INCIDENT_FILTERS = {"services": "service_ids[]", "teams": "team_ids[]", "urgency": "urgencies[]"}
ONCALL_FILTERS = {"schedules": "schedule_ids[]", "policies": "escalation_policy_ids[]"}
ONCALL_OPTIONS: dict[str, Any] = {"title": str, "level": int}
DEFAULT_SEVERITY = {**T.SEVERITY_DEFAULTS, "p3": "info", "nobody_oncall": "warn"}


def parse_filter(text: str, allowed: Mapping[str, str], where: str) -> list[tuple[str, str]]:
    """``services=ID,ID teams=ID urgency=high`` (or ``*``: no filter) -> request parameters. Errors name the line."""
    text = text.strip()
    if text in ("*", "all"):
        return []
    out: list[tuple[str, str]] = []
    for tok in text.split():
        k, eq, v = tok.partition("=")
        if not eq or k not in allowed:
            raise ValueError(f"{where}: unknown filter {k[:30]!r} (known: {', '.join(allowed)})")
        for x in (y for y in v.split(",") if y):
            if k == "urgency":
                if x not in ("high", "low"):
                    raise ValueError(f"{where}: urgency is high or low")
            elif not ID_RE.match(x):
                raise ValueError(f"{where}: {k} takes PagerDuty ids separated by commas")
            out.append((allowed[k], x))
    if not out:
        raise ValueError(f"{where}: give a filter or * for everything")
    return out


@dataclass(frozen=True)
class OnCallLine:
    name: str
    params: tuple[tuple[str, str], ...]
    title: str = ""
    level: int = 1


def parse_oncalls(lines: Any) -> list[OnCallLine]:
    """``name | options | schedules=ID,ID policies=ID`` per line."""
    out: list[OnCallLine] = []
    for n, line in enumerate(lines or [], 1):
        where = f"oncalls line {n}"
        parts = str(line).split("|", 2)
        if len(parts) != 3 or not parts[2].strip():
            raise ValueError(f"{where}: expected 'name | options | schedules=ID policies=ID'")
        name = parts[0].strip()
        if not re.match(T.NAME_RE, name):
            raise ValueError(f"{where}: the name must be lowercase letters, digits and _")
        if any(o.name == name for o in out):
            raise ValueError(f"{where}: name {name!r} is used twice")
        o = parse_options(parts[1], ONCALL_OPTIONS, where)
        level = o.get("level", 1)
        if not 1 <= level <= 10:
            raise ValueError(f"{where}: level must be 1 to 10")
        out.append(OnCallLine(name, tuple(parse_filter(parts[2], ONCALL_FILTERS, where)), o.get("title") or "", level))
    if len(out) > MAX_ONCALLS:
        raise ValueError(f"oncalls: at most {MAX_ONCALLS} lines per source")
    return out


def person(name: str, mode: str) -> str:
    """A person's name under the privacy mode (``hidden``: no name at all)."""
    name = T.clean(name, 40)
    if mode == "hidden" or not name:
        return ""
    if mode == "initials":
        return "".join(w[0].upper() + "." for w in name.split()[:3] if w[0].isalnum())
    return name


class RateLimited(Exception):
    def __init__(self, until: float) -> None:
        super().__init__("rate limited by PagerDuty")
        self.until = until


ONCALL_COLUMNS = (
    Column("ON CALL FOR", 8, 10, "l", 30),
    Column("WHO", 3, 9, "l", 24),
    Column("LVL", 3, 4, "r"),
    Column("LEFT", 4, 6, "r"),
)


class OnCallWidget:
    """Who is on call, per schedule or escalation policy. Options: ``line`` (only this oncalls line), ``max``."""

    size_hints = SizeHints((28, 4), (70, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.line = str(o.get("line") or "")
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = [i for i in view.items if i.labels.get("kind") == "oncall"]
        if self.line:
            items = [i for i in items if i.labels.get("line") == self.line]
        items.sort(key=lambda i: (i.labels.get("line", ""), int(i.labels.get("level", "0") or 0), i.key))
        if self.max:
            items = items[: self.max]
        if not items:
            notice(canvas, view, "no on-call data")
            return
        rows = []
        for i in items:
            lb = i.labels
            fg = SEV_FG.get(i.severity, C_GREY)
            if lb.get("nobody"):
                rows.append((Cell(i.title, fg, True), Cell("nobody on call", fg, True), "", ""))
                continue
            until = float(lb["until"]) if lb.get("until") else None
            rows.append((Cell(i.title, C_WHITE), Cell(lb.get("person") or "on call", fg), lb.get("level", ""),
                         Cell(fmt_age(until - view.now) if until else "-", C_DIM)))
        draw_table(canvas, ONCALL_COLUMNS, rows)


class PagerDutyPlugin(Plugin):
    api = 1
    name = "pagerduty"
    title = "PagerDuty"
    category = "ticketing"
    summary = "Open PagerDuty incidents and who is on call."
    keywords = ("incidents", "on-call", "oncall", "alerting", "pager")
    default_interval = 30.0  # incidents are the urgent kind
    secrets = {"api_key": "PagerDuty REST API key, read-only (a General Access REST API key with Read-only access)"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "API URL",
                    "description": "https://api.pagerduty.com, or https://api.eu.pagerduty.com for the EU service "
                                   "region", "x-ttywall": {"order": 1}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Incident queues",
                       "description": "One per line: name | options | filter, e.g. "
                                      "prod | title=Production warn=5 | services=PABC123,PDEF456 urgency=high "
                                      "(filters: services teams urgency; * is everything). Triggered and "
                                      "acknowledged incidents. Options: title max (1-200) warn crit oldest=4h "
                                      "show=ids|titles|counts count_only=yes", "x-ttywall": {"order": 2}},
            "oncalls": {"type": "array", "maxItems": MAX_ONCALLS,
                        "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                        "title": "On call",
                        "description": "One per line: name | options | filter, e.g. "
                                       "primary | title=Primary level=1 | schedules=PSCHED1 (filters: schedules "
                                       "policies; * is everything). Options: title level (deepest escalation "
                                       "level, default 1)", "x-ttywall": {"order": 3}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: number, urgency, service, age; titles adds the incident title; counts: "
                                    "only per queue", "x-ttywall": {"order": 4}},
            "names": {"enum": list(NAMES), "default": "full", "title": "People's names",
                      "description": "How on-call people and assignees appear: full name, initials or not at all",
                      "x-ttywall": {"order": 5}},
            "show_assignee": {"type": "boolean", "default": False, "title": "Show the assignee",
                              "description": "The user an incident is assigned to (subject to People's names)",
                              "x-ttywall": {"order": 6, "advanced": True}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: an acknowledged incident does not flash",
                           "x-ttywall": {"order": 7, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Not acknowledged after",
                                 "description": "e.g. 15m: a triggered incident not acknowledged for this long is "
                                                "raised to the 'unassigned_long' severity; empty: off",
                                 "x-ttywall": {"order": 8, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here. High urgency is p1, low urgency p3; a "
                                        "PagerDuty priority P1 to P5 on the incident wins",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "high urgency / priority P1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority P2"},
                             "p3": {"enum": SEV_CHOICES, "default": "info", "title": "low urgency / priority P3"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "not acknowledged for too long"},
                             "nobody_oncall": {"enum": SEV_CHOICES, "default": "warn",
                                               "title": "nobody on call for a line"}},
                         "x-ttywall": {"order": 9, "advanced": True}},
        },
    }
    widgets = {"tickets": T.TicketsWidget, "queues": T.QueuesWidget, "tiles": T.TilesWidget,
               "problems": T.widgets()["problems"], "oncall": OnCallWidget}

    def __init__(self) -> None:
        self.now = time.time
        self._not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None
        self._history: dict[str, list[int]] = {}

    # ---- configuration --------------------------------------------------------------------------------------

    @staticmethod
    def _queues(lines: Any) -> list[T.Queue]:
        qs = T.parse_queues(lines, max_rows=MAX_ROWS)
        for n, q in enumerate(qs, 1):
            parse_filter(q.query, INCIDENT_FILTERS, f"queues line {n}")
        return qs

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        for field, parse in (("queues", cls._queues), ("oncalls", parse_oncalls)):
            try:
                parse(options.get(field))
            except ValueError as e:
                return [field], str(e)
        if not (options.get("queues") or options.get("oncalls")):
            return ["queues"], "give at least one incident queue or one on-call line"
        ua = str(options.get("unassigned_after") or "").strip()
        if ua:
            try:
                T.parse_duration(ua)
            except ValueError as e:
                return ["unassigned_after"], str(e)
        return None

    def _options(self, ctx: Context) -> T.Options:
        sev = {**DEFAULT_SEVERITY, **(ctx.config.get("severity") or {})}
        ua = str(ctx.config.get("unassigned_after") or "").strip()
        return T.Options(show=ctx.config.get("show") or "ids",
                         show_assignee=bool(ctx.config.get("show_assignee")) and ctx.config.get("names") != "hidden",
                         acked_when=ctx.config.get("acked_when") or "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: list[tuple[str, str]] | None = None) -> Any:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        now = self.now()
        if self._not_before > now:
            raise RateLimited(self._not_before)
        key = ctx.secret("api_key")
        if not key:
            raise AuthError("no API key set")
        headers = {"Accept": "application/vnd.pagerduty+json;version=2", "Authorization": f"Token token={key}",
                   "User-Agent": "ttywall"}
        base = str(ctx.config.get("url") or DEFAULT_URL).rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params or None, headers=headers) as r:
            if r.status == 429:
                wait = 60.0
                for h in ("ratelimit-reset", "retry-after"):
                    v = r.headers.get(h, "")
                    if v.isdigit():
                        wait = float(v)
                        break
                self._not_before = now + min(3600.0, max(5.0, wait))
                raise RateLimited(self._not_before)
            if r.status in (401, 403):
                raise AuthError(f"PagerDuty refused the API key (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"PagerDuty answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the PagerDuty answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("PagerDuty answered non-JSON") from None
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from PagerDuty")
        return body

    async def _pages(self, ctx: Context, path: str, params: list[tuple[str, str]], field: str,
                     want: int) -> tuple[list[Any], int]:
        """Up to ``want`` records of a classic-paginated list and the total PagerDuty reports (at least what was read)."""
        rows: list[Any] = []
        total = 0
        for page in range(MAX_PAGES):
            limit = min(PAGE, want - len(rows))
            if limit <= 0:
                break
            body = await self._get(ctx, path, [*params, ("limit", str(limit)), ("offset", str(len(rows))),
                                               ("total", "true")])
            got = body.get(field)
            if not isinstance(got, list):
                raise ValueError(f"unexpected answer from PagerDuty ({field})")
            rows += got
            t = body.get("total")
            total = max(total, t if isinstance(t, int) else 0)
            if not body.get("more") or not got:
                break
            total = max(total, len(rows) + 1)
        return rows[:want], max(total, min(len(rows), want))

    # ---- incidents ------------------------------------------------------------------------------------------

    def _ticket(self, raw: Any, show: str, o: T.Options, names: str) -> T.Ticket:
        try:
            number = int(raw["incident_number"])
            opened = parse_iso(raw["created_at"])
            if opened is None:
                raise KeyError("created_at")
            prio = PRIO_RE.match(str((raw.get("priority") or {}).get("summary") or ""))
            priority = f"p{prio.group(1)}" if prio else ("p1" if raw.get("urgency") == "high" else "p3")
            acked = raw.get("status") == "acknowledged"
            service = T.clean((raw.get("service") or {}).get("summary") or "", 30) if show != "counts" else ""
            assignee = ""
            if o.show_assignee:
                a = (raw.get("assignments") or [{}])[0].get("assignee") or {}
                assignee = person(str(a.get("summary") or ""), names)
            title = str(raw.get("title") or raw.get("summary") or "") if show == "titles" else ""
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            raise ValueError("unexpected answer from PagerDuty (incident)") from None
        return T.Ticket(f"#{number}", "ticket", priority, acked, service, opened.timestamp(), title, assignee)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, names: str) -> tuple[T.QueueResult, dict[str, int]]:
        params = parse_filter(q.query, INCIDENT_FILTERS, "queue")
        params += [("statuses[]", "triggered"), ("statuses[]", "acknowledged"), ("sort_by", "created_at:asc")]
        if q.count_only:
            body = await self._get(ctx, "/incidents", [*params, ("limit", "1"), ("total", "true")])
            raws = body.get("incidents")
            if not isinstance(raws, list):
                raise ValueError("unexpected answer from PagerDuty (incidents)")
            t = body.get("total")
            return T.QueueResult(q, [], t if isinstance(t, int) else len(raws) + (1 if body.get("more") else 0)), {}
        raws, total = await self._pages(ctx, "/incidents", params, "incidents", q.max)
        show = T.effective_show(q, o)
        tickets = [self._ticket(x, show, o, names) for x in raws]
        # PagerDuty's own counts of the listed incidents (status and urgency, before any priority)
        counts = {"triggered": sum(1 for x in raws if x.get("status") == "triggered"),
                  "acknowledged": sum(1 for x in raws if x.get("status") == "acknowledged"),
                  "high": sum(1 for x in raws if x.get("urgency") == "high"),
                  "low": sum(1 for x in raws if x.get("urgency") == "low")}
        return T.QueueResult(q, tickets, total), counts

    # ---- on call --------------------------------------------------------------------------------------------

    async def _oncall(self, ctx: Context, line: OnCallLine, now: float, names: str,
                      o: T.Options) -> tuple[list[Item], int]:
        params = list(line.params) + [("earliest", "true")]
        raws, _ = await self._pages(ctx, "/oncalls", params, "oncalls", MAX_ROWS)
        title = line.title or line.name
        items: list[Item] = []
        seen: set[str] = set()
        try:
            for r in raws:
                level = int(r.get("escalation_level") or 1)
                if level > line.level:
                    continue
                user = r.get("user") or {}
                uid = str(user.get("id") or "")
                where = T.clean((r.get("schedule") or {}).get("summary")
                                or (r.get("escalation_policy") or {}).get("summary") or title, 40)
                dedup = f"{where}/{level}/{uid}"
                if dedup in seen:
                    continue
                seen.add(dedup)
                # with names hidden the user id stays out of the item too (a count per schedule and level instead)
                key = f"oncall/{line.name}/{where}/{level}/{uid if names != 'hidden' else len(seen)}"
                end = parse_iso(r.get("end")) if r.get("end") else None
                who = person(str(user.get("summary") or ""), names)
                labels = {"kind": "oncall", "line": line.name, "level": str(level), "person": who}
                if end:
                    labels["until"] = str(end.timestamp())
                items.append(Item(key, where, Severity.OK, (who or "on call")[:80], labels=labels))
        except (TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from PagerDuty (on-calls)") from None
        if not items:
            items.append(Item(f"oncall/{line.name}/none", title, Severity.parse(o.severity["nobody_oncall"]),
                              "nobody on call", labels={"kind": "oncall", "line": line.name, "nobody": "1"}))
            return items, 0
        return items, len(items)

    # ---- the poll -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        o = self._options(ctx)
        names = ctx.config.get("names") or "full"
        queues = self._queues(ctx.config.get("queues"))
        lines = parse_oncalls(ctx.config.get("oncalls"))
        now = self.now()
        try:
            snap = await self._collect(ctx, o, names, queues, lines, now)
        except RateLimited as e:
            if self._last is not None and now - self._last[1] < GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by PagerDuty (retry in {max(0, int(e.until - now))} s)") from None
        self._last = (snap, now)
        return snap

    async def _collect(self, ctx: Context, o: T.Options, names: str, queues: list[T.Queue], lines: list[OnCallLine],
                       now: float) -> Snapshot:
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        status = {"triggered": 0, "acknowledged": 0, "high": 0, "low": 0}
        for q in queues:
            res, counts = await self._queue(ctx, q, o, names)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
            for k, n in counts.items():
                facts[f"{q.name}_{k}"] = n
                status[k] += n
        if queues:
            T.totals(results, facts)
            T.record_history(self._history, results, facts)
            facts.update(status)
        empty = 0
        for line in lines:
            li, n = await self._oncall(ctx, line, now, names, o)
            items += li
            facts[f"{line.name}_oncall"] = n
            empty += n == 0
        if lines:
            facts["oncall_lines"] = len(lines)
            facts["oncall_empty"] = empty
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        await self._get(ctx, "/abilities")
        return "connected; API key accepted"
