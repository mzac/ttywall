"""freshservice plugin: Freshservice or Freshdesk tickets by filter query (docs/plugins/freshservice.md). Read-only: a
closed allow-list of ``GET`` requests (the two ticket filters and, for the first-response time, one ticket), checked
before every request."""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import replace
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100
# (path, key of the ticket list, rows per page, most pages read, extra parameters)
PRODUCTS = {
    "freshservice": ("/api/v2/tickets/filter", "tickets", 100, 5, {"per_page": "100"}),
    "freshdesk": ("/api/v2/search/tickets", "results", 30, 10, {}),  # fixed page size, at most 10 pages
}
TICKET_PATH = "/api/v2/tickets/{}"  # both products; with include=stats it says when the first response was given
ALLOWED = (*(re.compile("^" + re.escape(p[0]) + "$") for p in PRODUCTS.values()),
           re.compile(r"^/api/v2/tickets/[0-9]{1,20}$"))
MAX_LOOKUPS = 20  # single tickets read per poll for the first response

# the API's numbers: 1 low, 2 medium, 3 high, 4 urgent
DEFAULT_PRIORITY_MAP = {"1": "p4", "2": "p3", "3": "p2", "4": "p1"}
# statuses that wait on somebody else: 3 pending; Freshdesk also has 6 and 7 (waiting on customer / third party)
DEFAULT_ON_HOLD = {"freshservice": (3,), "freshdesk": (3, 6, 7)}
DONE = (4, 5)  # resolved, closed: the due time no longer matters
SEV_CHOICES = ["ok", "info", "warn", "crit"]


class FreshservicePlugin(Plugin):
    api = 1
    name = "freshservice"
    title = "Freshservice / Freshdesk"
    category = "ticketing"
    summary = "Open Freshservice or Freshdesk tickets by filter query, read-only."
    keywords = ("tickets", "helpdesk", "support", "service desk", "freshdesk", "freshworks")
    default_interval = 120.0
    secrets = {"token": "The API key of an agent whose role only views tickets (there is no read-only key); it is only "
                        "used to read"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Helpdesk URL",
                    "description": "https://example.freshservice.com or https://example.freshdesk.com",
                    "x-ttywall": {"order": 1}},
            "product": {"enum": list(PRODUCTS), "default": "freshservice", "title": "Product", "x-ttywall": {"order": 2}},
            "workspace": {"type": "string", "pattern": r"^\s*(\d{1,18}|all)?\s*$", "title": "Workspace (Freshservice)",
                          "description": "A workspace number, or all. Empty: Freshservice answers with the primary "
                                         "workspace only", "x-ttywall": {"order": 3, "advanced": True}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | filter query, e.g. "
                                      "urgent | title=Urgent warn=5 | status:2 AND priority:4. "
                                      "Options: title max (1-100) warn crit oldest=4h show=ids|titles|counts "
                                      "count_only=yes", "x-ttywall": {"order": 4}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: number, priority, age; titles adds the ticket subject; counts: only per queue",
                     "x-ttywall": {"order": 5}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: a ticket with an agent does not flash",
                           "x-ttywall": {"order": 6, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Unassigned too long after",
                                 "description": "e.g. 4h or 1d; empty: off", "x-ttywall": {"order": 7, "advanced": True}},
            "sla": {"type": "boolean", "default": False, "title": "Judge the due time",
                    "description": "A ticket past its due_by is breached, one close to it at risk (not while waiting)",
                    "x-ttywall": {"order": 8, "advanced": True}},
            "sla_warn_within": {"type": "string", "default": "1h", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                "title": "Due soon within", "description": "e.g. 30m or 4h",
                                "x-ttywall": {"order": 9, "advanced": True}},
            "first_response": {"type": "boolean", "default": False, "title": "Judge the first response time",
                               "description": "With the due time: a ticket past or close to fr_due_by that nobody "
                                              "has answered. One more request per such ticket (at most 20 per poll)",
                               "x-ttywall": {"order": 10, "advanced": True}},
            "on_hold_statuses": {"type": "array", "maxItems": 20,
                                 "items": {"type": "string", "pattern": r"^\s*\d{1,6}\s*$"}, "title": "Waiting statuses",
                                 "description": "Status numbers that count as waiting, one per line. Empty: 3 "
                                                "(Freshdesk: 3, 6, 7)", "x-ttywall": {"order": 11, "advanced": True}},
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority numbers",
                             "description": "One per line: number = p1 (p1 to p5); changes the defaults "
                                            "(4 = p1, 3 = p2, 2 = p3, 1 = p4)",
                             "x-ttywall": {"order": 12, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority p1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority p2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             "sla_breached": {"enum": SEV_CHOICES, "default": "crit", "title": "due time passed"},
                             "sla_risk": {"enum": SEV_CHOICES, "default": "warn", "title": "due soon"}},
                         "x-ttywall": {"order": 13, "advanced": True}},
        },
        "required": ["url"],
    }
    widgets = {k: v for k, v in T.widgets().items() if k != "runs"}

    def __init__(self) -> None:
        self.now = time.time
        self._history: dict[str, list[int]] = {}
        self._backoff = T.Backoff("Freshworks")
        self._answered: set[str] = set()  # tickets with a first response: never read again (memory only)
        self._waiting: set[str] = set()  # tickets last seen without a first response
        self._asked: dict[str, float] = {}  # ticket not known as answered -> when last asked for

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        try:
            queues = T.parse_queues(options.get("queues"), max_rows=MAX_ROWS)
        except ValueError as e:
            return ["queues"], str(e)
        if not queues:
            return ["queues"], "give at least one queue"
        for n, q in enumerate(queues, 1):
            if '"' in _unquoted(q.query):
                return ["queues"], f"queues line {n}: quote values with single quotes, not double quotes"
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

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str]) -> tuple[int, Any]:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no API key configured")
        headers = {"Accept": "application/json", "User-Agent": "ttywall",
                   "Authorization": "Basic " + base64.b64encode(f"{token}:X".encode()).decode()}
        base = str(ctx.config.get("url") or "").rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            single = path[-1].isdigit()  # one ticket: gone or not visible to this agent is not a wrong API key
            if single and r.status in (403, 404):
                return r.status, None
            if r.status in (401, 403):
                raise AuthError(f"the helpdesk rejected the credentials (HTTP {r.status})")
            if r.status == 429:
                self._backoff.hit(r.headers.get("retry-after"), self.now())
            if r.status == 400:
                return r.status, None
            if r.status != 200:
                raise ConnectionError(f"the helpdesk answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the helpdesk answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("unexpected answer from the helpdesk (not JSON)") from None

    def _ticket(self, raw: Any, show: str, ctx: Context, now: float, pmap: Mapping[str, str]) -> T.Ticket:
        product = ctx.config.get("product") or "freshservice"
        waiting = {int(x) for x in ctx.config.get("on_hold_statuses") or []} or set(DEFAULT_ON_HOLD[product])
        try:
            number = str(raw["id"])
            opened = parse_iso(raw["created_at"])
            if opened is None or not re.fullmatch(r"\d{1,20}", number):
                raise KeyError("id")
            status = raw.get("status")
            on_hold = status in waiting
            title = str(raw.get("subject") or "") if show == "titles" else ""
            assigned = raw.get("responder_id") is not None
            priority = T.priority_of([str(raw.get("priority") or "")], pmap)
            sla = ""
            due = parse_iso(raw.get("due_by")) if ctx.config.get("sla") and not on_hold and status not in DONE else None
            if due is not None:
                within = T.parse_duration(str(ctx.config.get("sla_warn_within") or "").strip() or "1h")
                sla = T.due_state(due.timestamp(), now, within)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from the helpdesk (ticket)") from None
        return T.Ticket(number, "ticket", priority, assigned, "", opened.timestamp(), title, sla=sla, on_hold=on_hold)

    def _first_due(self, ctx: Context, rows: list[Any], ids: set[str], now: float) -> dict[str, float]:
        """id -> fr_due_by of the tickets ``ids`` whose first response is overdue or due soon (and not finished)."""
        out: dict[str, float] = {}
        within = T.sla_within(ctx.config)
        for raw in rows:
            number = str(raw["id"])
            if number in ids and raw.get("status") not in DONE:
                due = parse_iso(raw.get("fr_due_by"))
                if due is not None and T.due_state(due.timestamp(), now, within):
                    out[number] = due.timestamp()
        return out

    async def _search(self, ctx: Context, q: T.Queue) -> tuple[list[Any], int, bool]:
        """(rows read, total, total is a lower bound); total -1: query rejected. The filter cannot sort, so the pages are
        read and the caller sorts. Without a ``total`` in the answer the rows are counted."""
        path, key, size, pages, _ = PRODUCTS[ctx.config.get("product") or "freshservice"]
        extra = _extra(ctx.config)
        query = f'"{_unquoted(q.query)}"'  # the API wants the whole query in double quotes
        rows: list[Any] = []
        total: int | None = None
        done = False
        for page in range(1, pages + 1):
            status, body = await self._get(ctx, path, {"query": query, "page": str(page), **extra})
            if status != 200:
                return [], -1, False
            found = body.get(key) if isinstance(body, dict) else None
            if not isinstance(found, list):
                raise ValueError("unexpected answer from the helpdesk (ticket filter)")
            t = body.get("total")
            total = t if isinstance(t, int) and not isinstance(t, bool) and t >= 0 else total
            rows += found
            done = len(found) < size or (total is not None and len(rows) >= total)
            if done or (q.count_only and total is not None):
                break
        if total is not None:
            return rows, max(total, len(rows)), False
        return rows, len(rows), not done

    async def _first_responses(self, ctx: Context, due: Mapping[str, float], now: float) -> dict[str, str]:
        """id -> "breached" | "risk" for the tickets of ``due`` (id -> fr_due_by, at stake) that nobody answered. The
        filter does not say so, so each is read once per poll until it is answered; over ``MAX_LOOKUPS`` the longest
        unread go first and the others keep what was last seen (never read: not judged). A rate limit hit here ends the
        reading, not the poll: the tickets themselves are already known."""
        self._asked = {k: t for k, t in self._asked.items() if k in due}
        self._waiting &= set(due)
        self._answered &= set(due)
        open_ = [k for k in due if k not in self._answered]
        for number in sorted(open_, key=lambda k: (self._asked.get(k, 0.0), due[k]))[:MAX_LOOKUPS]:
            try:
                status, body = await self._get(ctx, TICKET_PATH.format(number), {"include": "stats"})
            except T.RateLimited:
                break
            self._asked[number] = now  # whatever the answer: an unreadable ticket must not keep the others waiting
            if status != 200:
                self._waiting.discard(number)
                continue
            ticket = body.get("ticket", body) if isinstance(body, dict) else None  # Freshservice wraps it
            if not isinstance(ticket, dict):
                raise ValueError("unexpected answer from the helpdesk (ticket)")
            stats = ticket.get("stats")
            stats = stats if isinstance(stats, dict) else ticket
            if "first_responded_at" not in stats:
                continue  # unknown is not "unanswered"
            if stats["first_responded_at"]:
                self._answered.add(number)
                self._waiting.discard(number)
                self._asked.pop(number, None)
            else:
                self._waiting.add(number)
        within = T.sla_within(ctx.config)
        return {k: T.due_state(due[k], now, within) for k in self._waiting}

    async def _collect(self, ctx: Context, now: float) -> Snapshot:
        o = self._options(ctx)
        queues = T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        capped_queues = []
        first_due: dict[str, float] = {}  # listed tickets whose first response time is at stake
        judge_first = bool(ctx.config.get("sla") and ctx.config.get("first_response"))
        for q in queues:
            rows, total, capped = await self._search(ctx, q)
            if total < 0:
                results.append(T.QueueResult(q, error="query rejected"))
                continue
            show = T.effective_show(q, o)
            tickets = [] if q.count_only else [self._ticket(x, show, ctx, now, pmap) for x in rows]
            tickets.sort(key=lambda t: (t.opened, int(t.id)))  # oldest first
            tickets = tickets[: q.max]
            results.append(T.QueueResult(q, tickets, total))
            if capped:
                capped_queues.append(q.name)
            if judge_first:
                first_due.update(self._first_due(ctx, rows, {t.id for t in tickets if not t.on_hold}, now))
        first = await self._first_responses(ctx, first_due, now) if judge_first else {}
        for res in results:
            if first:
                res.tickets = [replace(t, sla=T.worst_sla(t.sla, first[t.id])) if first.get(t.id) else t
                               for t in res.tickets]
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
        for name in capped_queues:
            facts[f"{name}_capped"] = 1
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        if ctx.config.get("sla"):
            T.sla_facts(items, facts)
        return Snapshot(items=tuple(items), facts=facts)

    async def poll(self, ctx: Context) -> Snapshot:
        now = self.now()
        return await self._backoff.run(now, ctx.interval, lambda: self._collect(ctx, now))

    async def test(self, ctx: Context) -> str:
        queues = T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)
        if not queues:
            raise ValueError("give at least one queue")
        product = ctx.config.get("product") or "freshservice"
        path, extra = PRODUCTS[product][0], _extra(ctx.config)
        try:
            status, _body = await self._get(ctx, path, {"query": f'"{_unquoted(queues[0].query)}"', "page": "1", **extra})
        except T.RateLimited:
            raise ConnectionError("rate limited by the helpdesk, try again later") from None
        if status != 200:
            raise ValueError("the helpdesk rejected the first queue's query")
        return f"connected; {product.title()}, credentials accepted"


def _extra(config: Mapping[str, Any]) -> dict[str, str]:
    """The product's fixed parameters plus the workspace (Freshservice only; 0 = every workspace)."""
    product = config.get("product") or "freshservice"
    extra = dict(PRODUCTS[product][4])
    workspace = str(config.get("workspace") or "").strip()
    if workspace and product == "freshservice":
        extra["workspace_id"] = "0" if workspace == "all" else workspace
    return extra


def _unquoted(query: str) -> str:
    """The query without the surrounding double quotes a user may have copied from the API documentation."""
    q = query.strip()
    return q[1:-1].strip() if len(q) >= 2 and q[0] == q[-1] == '"' else q
