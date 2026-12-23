"""zammad plugin: Zammad tickets by search query (docs/plugins/zammad.md). Read-only: a closed allow-list of ``GET``
requests (the ticket search and ``users/me``), checked before every request."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100
PAGE = 100
COUNT_CAP = 500  # the search has no total: count up to this many (5 pages), then say "500+"
# default states in which a due time no longer counts (finished) or is stopped (pending)
NO_DUE_STATES = ("closed", "merged", "pending reminder", "pending close")
SYSTEM_USER = 1  # Zammad's owner of a ticket nobody has taken

ALLOWED = (re.compile(r"^/api/v1/tickets/search$"), re.compile(r"^/api/v1/users/me$"))

# Zammad's default priorities "1 low", "2 normal", "3 high", plus the common "4 very high"; priority_map adds more
DEFAULT_PRIORITY_MAP = {"1 low": "p4", "2 normal": "p3", "3 high": "p2", "4 very high": "p1", "low": "p4", "normal": "p3", "high": "p2",
                        "very high": "p1", "urgent": "p1"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]


class ZammadPlugin(Plugin):
    api = 1
    name = "zammad"
    title = "Zammad"
    category = "ticketing"
    summary = "Open Zammad tickets by search query (self-hosted or cloud), read-only."
    keywords = ("tickets", "helpdesk", "support", "service desk")
    default_interval = 60.0
    secrets = {"token": "An access token of a Zammad user (Profile, Token Access) with the permission ticket.agent; "
                        "it is only used to read"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Zammad URL",
                    "description": "https://zammad.example.com", "x-ttywall": {"order": 1}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | search, e.g. "
                                      "support | title=Support warn=10 | state.name:(new OR open) AND group.name:Support. "
                                      "Options: title max (1-100) warn crit oldest=4h show=ids|titles|counts "
                                      "count_only=yes", "x-ttywall": {"order": 2}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: number, priority, age; titles adds the ticket title; counts: only per queue",
                     "x-ttywall": {"order": 3}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: a ticket with an owner does not flash",
                           "x-ttywall": {"order": 4, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Unassigned too long after",
                                 "description": "e.g. 4h or 1d; empty: off", "x-ttywall": {"order": 5, "advanced": True}},
            "show_assignee": {"type": "boolean", "default": False, "title": "Show the owner",
                              "x-ttywall": {"order": 6, "advanced": True}},
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority names",
                             "description": "One per line: Zammad priority name = p1 (p1 to p5); adds to the defaults "
                                            "(1 low = p4, 2 normal = p3, 3 high = p2, 4 very high = p1)",
                             "x-ttywall": {"order": 7, "advanced": True}},
            **T.sla_properties(8, "Judge the escalation time",
                               "A ticket past its escalation_at (Zammad SLAs) is breached, one close to it at risk"),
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

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> tuple[int, Any]:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no token configured")
        headers = {"Accept": "application/json", "User-Agent": "ttywall", "Authorization": f"Token token={token}"}
        base = str(ctx.config.get("url") or "").rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Zammad rejected the credentials (HTTP {r.status})")
            if r.status in (400, 422):
                return r.status, None
            if r.status != 200:
                raise ConnectionError(f"Zammad answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Zammad answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("unexpected answer from Zammad (not JSON)") from None

    def _ticket(self, raw: Any, show: str, o: T.Options, pmap: Mapping[str, str],
                due_within: float | None, now: float) -> T.Ticket:
        try:
            number = str(raw["number"])
            opened = parse_iso(raw["created_at"])
            if opened is None or not re.fullmatch(r"\d{1,20}", number):
                raise KeyError("number")
            owner_id = raw.get("owner_id")
            assigned = isinstance(owner_id, int) and not isinstance(owner_id, bool) and owner_id > SYSTEM_USER
            pri = raw.get("priority")  # present with expand=true
            group = raw.get("group")
            title = str(raw.get("title") or "") if show == "titles" else ""
            # expand=true gives the owner's login, often an e-mail address: only the part before "@" is kept
            who = str(raw.get("owner") or "").split("@", 1)[0] if o.show_assignee and assigned else ""
            sla = ""
            state = str(raw.get("state") or "").strip().lower()  # the name, with expand=true
            if due_within is not None and state not in NO_DUE_STATES:
                due = parse_iso(raw.get("escalation_at"))  # null: nothing is due
                sla = T.due_state(due.timestamp(), now, due_within) if due else ""
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from Zammad (ticket search)") from None
        return T.Ticket(number, "ticket", T.priority_of([str(pri or "")], pmap), assigned,
                        T.clean(group, 40) if isinstance(group, str) else "", opened.timestamp(), title, who, sla)

    async def _search(self, ctx: Context, q: T.Queue) -> tuple[list[Any], int, bool]:
        issues: list[Any] = []
        per = PAGE  # count_only too: the search has no total, so counting means reading the pages
        last = False
        for page in range(1, COUNT_CAP // PAGE + 1):
            params = {"query": q.query, "per_page": str(per), "page": str(page), "expand": "true",
                      "sort_by": "created_at", "order_by": "asc"}
            status, body = await self._get(ctx, "/api/v1/tickets/search", params)
            if status != 200:
                return [], -1, False
            if not isinstance(body, list):
                raise ValueError("unexpected answer from Zammad (ticket search)")
            issues += body
            last = len(body) < per
            if last:
                break
        return issues[: q.max], len(issues), not last

    async def poll(self, ctx: Context) -> Snapshot:
        now = self.now()
        o = self._options(ctx)
        queues = T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        within = T.sla_within(ctx.config) if ctx.config.get("sla") else None
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        for q in queues:
            found, total, capped = await self._search(ctx, q)
            if total < 0:
                res = T.QueueResult(q, error="query rejected")
            else:
                show = T.effective_show(q, o)
                tickets = [] if q.count_only else [self._ticket(x, show, o, pmap, within, now) for x in found]
                res = T.QueueResult(q, tickets, total)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
            if capped and not res.error:
                facts[f"{q.name}_capped"] = 1
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        if ctx.config.get("sla"):
            T.sla_facts(items, facts)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        status, body = await self._get(ctx, "/api/v1/users/me")
        if status != 200 or not isinstance(body, dict):
            raise ValueError("unexpected answer from Zammad (users/me)")
        return "connected; Zammad, credentials accepted"
