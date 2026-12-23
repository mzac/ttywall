"""zendesk plugin: Zendesk tickets by search query or view (docs/plugins/zendesk.md). Read-only: a closed allow-list of
``GET`` requests (ticket search, a view's tickets and ``users/me``), checked before every request."""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100  # the largest page of the search and of a view

ALLOWED = (re.compile(r"^/api/v2/search\.json$"), re.compile(r"^/api/v2/views/\d{1,20}/tickets\.json$"),
           re.compile(r"^/api/v2/users/me\.json$"))
VIEW_RE = re.compile(r"^view:\s*(\d{1,20})$", re.I)
OTHER_TYPE_RE = re.compile(r"(?<!\w)type:(?!ticket(?!\w))", re.I)  # "ticket_type:" is a different, harmless term

DEFAULT_PRIORITY_MAP = {"urgent": "p1", "high": "p2", "normal": "p3", "low": "p4"}
WAITING = ("pending", "hold")
DONE = ("solved", "closed")
STOPPED = ("paused", "achieved", "fulfilled")  # SLA metric stages with no running clock
SEV_CHOICES = ["ok", "info", "warn", "crit"]


def sla_state(slas: Any, now: float, within: float) -> str:
    """A ticket's side-loaded ``slas`` -> "", "risk" or "breached": the worst of the metrics whose clock runs."""
    metrics = slas.get("policy_metrics") if isinstance(slas, dict) else None
    states = []
    for m in metrics if isinstance(metrics, list) else ():
        if not isinstance(m, dict) or str(m.get("stage") or "").lower() in STOPPED:
            continue
        due = parse_iso(m.get("breach_at"))
        if due is not None:
            states.append(T.due_state(due.timestamp(), now, within))
    return T.worst_sla(*states)


class ZendeskPlugin(Plugin):
    api = 1
    name = "zendesk"
    title = "Zendesk"
    category = "ticketing"
    summary = "Open Zendesk tickets by search query or view, read-only."
    keywords = ("tickets", "helpdesk", "support", "service desk")
    default_interval = 60.0
    secrets = {"token": "An OAuth access token with the scope read (preferred), or, with `email` set, an API token of "
                        "that agent; it is only used to read"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Zendesk URL",
                    "description": "https://example.zendesk.com", "x-ttywall": {"order": 1}},
            "email": {"type": "string", "maxLength": 254, "title": "Agent email (API token only)",
                      "description": "Empty: the token is an OAuth access token. Set: it is an API token of this agent "
                                     "(an API token can also write; prefer OAuth)", "x-ttywall": {"order": 2}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | search or view:ID, e.g. "
                                      "support | title=Support warn=10 | status<solved group:Support. "
                                      "Options: title max (1-100) warn crit oldest=4h show=ids|titles|counts "
                                      "count_only=yes", "x-ttywall": {"order": 3}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: number, priority, age; titles adds the ticket subject; counts: only per queue",
                     "x-ttywall": {"order": 4}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: a ticket with an assignee does not flash",
                           "x-ttywall": {"order": 5, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Unassigned too long after",
                                 "description": "e.g. 4h or 1d; empty: off", "x-ttywall": {"order": 6, "advanced": True}},
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority names",
                             "description": "One per line: Zendesk priority = p1 (p1 to p5); replaces the defaults "
                                            "(urgent = p1, high = p2, normal = p3, low = p4) name by name",
                             "x-ttywall": {"order": 7, "advanced": True}},
            **T.sla_properties(8, "Read the SLA policies",
                               "A ticket with a running SLA metric past its breach time is breached, one close to it "
                               "at risk (side-loaded with the tickets; not while waiting)"),
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority p1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority p2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             **T.sla_severities()},
                         "x-ttywall": {"order": 10, "advanced": True}},
        },
        "required": ["url"],
    }
    widgets = {k: v for k, v in T.widgets().items() if k != "runs"}

    def __init__(self) -> None:
        self.now = time.time
        self._history: dict[str, list[int]] = {}
        self._backoff = T.Backoff("Zendesk")

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        try:
            queues = T.parse_queues(options.get("queues"), max_rows=MAX_ROWS)
        except ValueError as e:
            return ["queues"], str(e)
        if not queues:
            return ["queues"], "give at least one queue"
        for n, q in enumerate(queues, 1):
            if q.query.lower().startswith("view:") and not VIEW_RE.match(q.query):
                return ["queues"], f"queues line {n}: a view is written view:<number>"
            if OTHER_TYPE_RE.search(q.query):  # only tickets: a user search would return people
                return ["queues"], f"queues line {n}: only tickets are searched (leave out type:)"
        try:
            T.parse_priority_map(options.get("priority_map"), {})
        except ValueError as e:
            return ["priority_map"], str(e)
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
        return T.Options(show=ctx.config.get("show") or "ids", acked_when=ctx.config.get("acked_when") or "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> tuple[int, Any]:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no token configured")
        email = str(ctx.config.get("email") or "").strip()
        headers = {"Accept": "application/json", "User-Agent": "ttywall"}
        if email:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{email}/token:{token}".encode()).decode()
        else:
            headers["Authorization"] = f"Bearer {token}"
        base = str(ctx.config.get("url") or "").rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Zendesk rejected the credentials (HTTP {r.status})")
            if r.status == 429:
                self._backoff.hit(r.headers.get("retry-after"), self.now())
            if r.status in (400, 422) or (r.status == 404 and "/views/" in path):
                return r.status, None
            if r.status != 200:
                raise ConnectionError(f"Zendesk answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Zendesk answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("unexpected answer from Zendesk (not JSON)") from None

    def _ticket(self, raw: Any, show: str, pmap: Mapping[str, str], due_within: float | None,
                now: float) -> T.Ticket:
        try:
            number = str(raw["id"])
            opened = parse_iso(raw["created_at"])
            if opened is None or not re.fullmatch(r"\d{1,20}", number):
                raise KeyError("id")
            status = str(raw.get("status") or "").lower()
            title = str(raw.get("subject") or "") if show == "titles" else ""
            assigned = raw.get("assignee_id") is not None
            priority = T.priority_of([str(raw.get("priority") or "")], pmap)
            sla = ""
            if due_within is not None and status not in (*WAITING, *DONE):
                sla = sla_state(raw.get("slas"), now, due_within)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from Zendesk (ticket)") from None
        return T.Ticket(number, "ticket", priority, assigned, "", opened.timestamp(), title,
                        sla=sla, on_hold=status in WAITING)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str],
                     now: float) -> T.QueueResult:
        params = {"per_page": "1" if q.count_only else str(q.max), "sort_by": "created_at", "sort_order": "asc"}
        view = VIEW_RE.match(q.query)
        if view:
            path, key = f"/api/v2/views/{view.group(1)}/tickets.json", "tickets"
            params["sort_by"] = "created"  # a view sorts by its column names, the search by field names
            if ctx.config.get("sla"):
                params["include"] = "slas"
        else:
            if OTHER_TYPE_RE.search(q.query):
                return T.QueueResult(q, error="query rejected")
            path, key = "/api/v2/search.json", "results"
            params["query"] = f"type:ticket {q.query}"
            if ctx.config.get("sla"):
                params["include"] = "tickets(slas)"  # the search names side-loads per result type
        status, body = await self._get(ctx, path, params)
        if status != 200:
            return T.QueueResult(q, error="query rejected")
        rows = body.get(key) if isinstance(body, dict) else None
        total = body.get("count") if isinstance(body, dict) else None
        if not isinstance(rows, list) or not isinstance(total, int) or isinstance(total, bool) or total < 0:
            raise ValueError("unexpected answer from Zendesk (tickets)")
        show = T.effective_show(q, o)
        within = T.sla_within(ctx.config) if ctx.config.get("sla") else None
        tickets = [] if q.count_only else [self._ticket(x, show, pmap, within, now) for x in rows[: q.max]]
        return T.QueueResult(q, tickets, total)

    async def _collect(self, ctx: Context, now: float) -> Snapshot:
        o = self._options(ctx)
        queues = T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        for q in queues:
            res = await self._queue(ctx, q, o, pmap, now)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        if ctx.config.get("sla"):
            T.sla_facts(items, facts)
        return Snapshot(items=tuple(items), facts=facts)

    async def poll(self, ctx: Context) -> Snapshot:
        now = self.now()
        return await self._backoff.run(now, ctx.interval, lambda: self._collect(ctx, now))

    async def test(self, ctx: Context) -> str:
        try:
            status, body = await self._get(ctx, "/api/v2/users/me.json")
        except T.RateLimited:
            raise ConnectionError("rate limited by Zendesk, try again later") from None
        user = body.get("user") if isinstance(body, dict) else None
        if status != 200 or not isinstance(user, dict):
            raise ValueError("unexpected answer from Zendesk (users/me)")
        if user.get("id") is None:  # Zendesk answers 200 with an anonymous user to some unauthenticated requests
            raise AuthError("Zendesk did not accept the credentials (anonymous user)")
        return "connected; Zendesk, credentials accepted"
