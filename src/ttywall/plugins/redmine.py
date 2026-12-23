"""redmine plugin: Redmine issues by filter (docs/plugins/redmine.md). Read-only: a closed allow-list of ``GET``
requests (``issues.json`` and ``users/current.json``), checked before every request."""

from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Mapping
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100

ALLOWED = (re.compile(r"^/issues\.json$"), re.compile(r"^/users/current\.json$"))
# parameters ttywall sets itself or that would widen what is fetched
FORBIDDEN_PARAMS = {"key", "limit", "offset", "include", "format", "set_filter", "c[]", "group_by"}

DEFAULT_PRIORITY_MAP = {"immediate": "p1", "urgent": "p1", "high": "p2", "normal": "p3", "low": "p4"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]


def parse_filter(text: str) -> list[tuple[str, str]]:
    """A queue's filter ``status_id=open&project_id=ops`` as parameters; refuses what ttywall owns."""
    pairs = parse_qsl(text.strip().lstrip("?"), keep_blank_values=True)
    if not pairs:
        raise ValueError("expected a filter such as status_id=open&project_id=ops")
    for k, _ in pairs:
        if k.lower() in FORBIDDEN_PARAMS:
            raise ValueError(f"the parameter {k} is set by ttywall and not allowed in a filter")
    return pairs


class RedminePlugin(Plugin):
    api = 1
    name = "redmine"
    title = "Redmine"
    category = "ticketing"
    summary = "Open Redmine issues by filter, read-only."
    keywords = ("issues", "tickets", "helpdesk", "project")
    default_interval = 60.0
    secrets = {"api_key": "The REST API key of a Redmine user (My account, API access key); the user needs only "
                          "to view the issues"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Redmine URL",
                    "description": "https://redmine.example.com (with a path if Redmine is in a sub-URI)",
                    "x-ttywall": {"order": 1}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | filter, e.g. "
                                      "bugs | title=Bugs warn=10 | project_id=ops&status_id=open&tracker_id=1. "
                                      "The filter is the query string of the issues list. Options: title max (1-100) "
                                      "warn crit oldest=4h show=ids|titles|counts count_only=yes",
                       "x-ttywall": {"order": 2}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: number, priority, age; titles adds the subject; counts: only per queue",
                     "x-ttywall": {"order": 3}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: an issue somebody is assigned to does not flash",
                           "x-ttywall": {"order": 4, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Unassigned too long after",
                                 "description": "e.g. 4h or 1d; empty: off", "x-ttywall": {"order": 5, "advanced": True}},
            "show_assignee": {"type": "boolean", "default": False, "title": "Show the assignee",
                              "x-ttywall": {"order": 6, "advanced": True}},
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority names",
                             "description": "One per line: Redmine priority name = p1 (p1 to p5); adds to the defaults "
                                            "(Immediate, Urgent = p1; High = p2; Normal = p3; Low = p4)",
                             "x-ttywall": {"order": 7, "advanced": True}},
            **T.sla_properties(8, "Judge the due date",
                               "An open issue past its due date is breached, one close to it at risk (the date ends "
                               "at midnight)", within="1d"),
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone of due dates",
                         "x-ttywall": {"order": 10, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority p1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority p2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             **T.sla_severities()},
                         "x-ttywall": {"order": 11, "advanced": True}},
        },
        "required": ["url"],
    }
    widgets = {k: v for k, v in T.widgets().items() if k != "runs"}

    def __init__(self) -> None:
        self.now = time.time
        self._history: dict[str, list[int]] = {}

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        for field, parse in (("queues", lambda v: T.parse_queues(v, max_rows=MAX_ROWS)),
                             ("priority_map", lambda v: T.parse_priority_map(v, {}))):
            try:
                parse(options.get(field))
            except ValueError as e:
                return [field], str(e)
        if not options.get("queues"):
            return ["queues"], "give at least one queue"
        for n, q in enumerate(T.parse_queues(options.get("queues"), max_rows=MAX_ROWS), 1):
            try:
                parse_filter(q.query)
            except ValueError as e:
                return ["queues"], f"queues line {n}: {e}"
        for field in ("unassigned_after", "sla_warn_within"):
            text = str(options.get(field) or "").strip()
            if text:
                try:
                    T.parse_duration(text)
                except ValueError as e:
                    return [field], str(e)
        return None

    def _options(self, ctx: Context) -> T.Options:
        sev = {**T.SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ua = str(ctx.config.get("unassigned_after") or "").strip()
        return T.Options(show=ctx.config.get("show") or "ids", show_assignee=bool(ctx.config.get("show_assignee")),
                         acked_when=ctx.config.get("acked_when") or "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    async def _get(self, ctx: Context, path: str, params: Any = None) -> tuple[int, Any]:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        key = ctx.secret("api_key")
        if not key:
            raise AuthError("no API key configured")
        headers = {"Accept": "application/json", "User-Agent": "ttywall", "X-Redmine-API-Key": key}
        base = str(ctx.config.get("url") or "").rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Redmine rejected the credentials (HTTP {r.status})")
            if r.status == 422:
                return 422, None
            if r.status != 200:
                raise ConnectionError(f"Redmine answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Redmine answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("unexpected answer from Redmine (not JSON)") from None

    def _ticket(self, raw: Any, show: str, o: T.Options, pmap: Mapping[str, str],
                due: tuple[float, float, ZoneInfo] | None) -> T.Ticket:
        try:
            num = raw["id"]
            if not isinstance(num, int) or isinstance(num, bool):
                raise KeyError("id")
            opened = parse_iso(raw["created_on"])
            if opened is None:
                raise KeyError("created_on")
            pri = raw.get("priority")
            name = str(pri.get("name") or "") if isinstance(pri, dict) else ""
            who = raw.get("assigned_to")
            project = raw.get("project")
            group = T.clean(project.get("name") or "", 40) if isinstance(project, dict) else ""
            title = str(raw.get("subject") or "") if show == "titles" else ""
            person = T.clean(who.get("name") or "", 40) if o.show_assignee and isinstance(who, dict) else ""
            sla = ""
            status = raw.get("status")
            closed = isinstance(status, dict) and status.get("is_closed") is True
            if due is not None and raw.get("due_date") and not closed:
                now, within, zone = due
                end = date.fromisoformat(raw["due_date"]) + timedelta(days=1)  # the whole due day is in time
                sla = T.due_state(datetime(end.year, end.month, end.day, tzinfo=zone).timestamp(), now, within)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            raise ValueError("unexpected answer from Redmine (issue list)") from None
        return T.Ticket(str(num), "ticket", T.priority_of([name], pmap), isinstance(who, dict), group,
                        opened.timestamp(), title, person, sla)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str],
                     due: tuple[float, float, ZoneInfo] | None) -> T.QueueResult:
        try:
            params = parse_filter(q.query)
        except ValueError:  # check_config refuses it on save; a bootstrap file may still carry one
            return T.QueueResult(q, error="bad filter")
        if not any(k == "sort" for k, _ in params):
            params.append(("sort", "created_on:asc"))
        params += [("limit", "1" if q.count_only else str(q.max)), ("offset", "0")]
        status, body = await self._get(ctx, "/issues.json", params)
        if status != 200:
            return T.QueueResult(q, error="query rejected (HTTP 422)")
        try:
            issues, total = body["issues"], int(body["total_count"])
            if not isinstance(issues, list):
                raise TypeError
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from Redmine (issue list)") from None
        show = T.effective_show(q, o)
        tickets = [] if q.count_only else [self._ticket(x, show, o, pmap, due) for x in issues[: q.max]]
        return T.QueueResult(q, tickets, total)

    async def poll(self, ctx: Context) -> Snapshot:
        now = self.now()
        o = self._options(ctx)
        queues = T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        due = ((now, T.sla_within(ctx.config, "1d"), ZoneInfo(str(ctx.config.get("timezone") or "UTC")))
               if ctx.config.get("sla") else None)
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        for q in queues:
            res = await self._queue(ctx, q, o, pmap, due)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        if ctx.config.get("sla"):
            T.sla_facts(items, facts)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        status, body = await self._get(ctx, "/users/current.json")
        if status != 200 or not isinstance(body, dict):
            raise ValueError("unexpected answer from Redmine (users/current)")
        return "connected; Redmine, credentials accepted"
