"""jsm_ops plugin: Jira Service Management Operations alerts (the successor of Opsgenie), docs/plugins/jsm_ops.md.
Read-only: a closed allow-list of ``GET`` requests (the alert list), checked before every request. It never
acknowledges, closes or snoozes an alert and never adds a note."""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import replace
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, parse_options, read_capped

MAX_BODY = 4 * 1024 * 1024
MAX_ROWS = 100
PAGE = 100  # the largest page of the alert list; only the first page is ever read
GRACE_POLLS = 3
API_BASE = "https://api.atlassian.com/jsm/ops/api"
CLOUD_ID_RE = r"^[A-Za-z0-9-]{8,64}$"
TINY_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
PRIORITY_RE = re.compile(r"^P([1-5])$", re.I)
STATUS_RE = re.compile(r"\bstatus\s*[:=]", re.I)
SEV_CHOICES = ["ok", "info", "warn", "crit"]

# the closed allow-list: every request is a GET to one of these paths
ALLOWED = (re.compile(r"^/v1/alerts$"),)


class RateLimited(Exception):
    def __init__(self, until: float) -> None:
        super().__init__("rate limited by Jira Service Management")
        self.until = until


class JsmOpsPlugin(Plugin):
    api = 1
    name = "jsm_ops"
    title = "JSM Operations alerts"
    category = "ticketing"
    summary = "Open alerts of Jira Service Management Operations (the successor of Opsgenie), read-only."
    keywords = ("alerts", "opsgenie", "jsm", "atlassian", "on-call", "incident")
    default_interval = 30.0
    secrets = {"token": "An API token of the account in `email`. The account needs only to view alerts"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "cloud_id": {"type": "string", "pattern": CLOUD_ID_RE, "title": "Cloud ID",
                         "description": "The cloud id of the site (https://example.atlassian.net/_edge/tenant_info)",
                         "x-ttywall": {"order": 1}},
            "email": {"type": "string", "maxLength": 200, "title": "Account email",
                      "description": "The account the API token belongs to", "x-ttywall": {"order": 2}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | alert search, e.g. "
                                      "netops | title=NetOps warn=5 | priority: (P1 OR P2) AND responders: netops. "
                                      "Options: title max (1-100) warn crit oldest=4h show=ids|titles|counts "
                                      "count_only=yes. `status: open` is added when the search has no status",
                       "x-ttywall": {"order": 3}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: tiny id, priority, age; titles adds the alert message; "
                                    "counts: only per queue", "x-ttywall": {"order": 4}},
            "acked_when": {"enum": ["acknowledged", "never"], "default": "acknowledged",
                           "title": "Counts as acknowledged",
                           "description": "acknowledged: an acknowledged or snoozed alert does not flash",
                           "x-ttywall": {"order": 5, "advanced": True}},
            "unacked_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                              "title": "Unacknowledged too long after",
                              "description": "e.g. 15m or 1h; empty: off", "x-ttywall": {"order": 6, "advanced": True}},
            "api_url": {"type": "string", "format": "uri", "title": "API base",
                        "description": f"Default {API_BASE}; the cloud id is appended",
                        "x-ttywall": {"order": 7, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each priority means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority P1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority P2"},
                             "p3": {"enum": SEV_CHOICES, "default": "info", "title": "priority P3"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unacknowledged for too long"}},
                         "x-ttywall": {"order": 8, "advanced": True}},
        },
        "required": ["cloud_id", "email"],
    }
    widgets = {k: v for k, v in T.widgets().items() if k != "runs"}

    def __init__(self) -> None:
        self.now = time.time
        self._history: dict[str, list[int]] = {}
        self._not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        try:
            T.parse_queues(options.get("queues"), max_rows=MAX_ROWS)
        except ValueError as e:
            return ["queues"], str(e)
        for n, line in enumerate(options.get("queues") or [], 1):  # every queue lists alerts: no kind=ticket|pr
            if "kind" in parse_options(str(line).split("|", 2)[1], T.QUEUE_OPTIONS, f"queues line {n}"):
                return ["queues"], f"queues line {n}: kind is not an option here"
        if not options.get("queues"):
            return ["queues"], "give at least one queue"
        text = str(options.get("unacked_after") or "").strip()
        if text:
            try:
                T.parse_duration(text)
            except ValueError as e:
                return ["unacked_after"], str(e)
        return None

    def _options(self, ctx: Context) -> T.Options:
        sev = {**T.SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ua = str(ctx.config.get("unacked_after") or "").strip()
        return T.Options(show=ctx.config.get("show") or "ids", show_assignee=False,
                         acked_when="never" if ctx.config.get("acked_when") == "never" else "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> tuple[int, Any]:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no token configured")
        email = str(ctx.config.get("email") or "")
        headers = {"Accept": "application/json", "User-Agent": "ttywall",
                   "Authorization": "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()}
        base = str(ctx.config.get("api_url") or API_BASE).rstrip("/")
        url = f"{base}/{ctx.config.get('cloud_id')}{path}"
        async with ctx.http().get(url, params=params, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Jira Service Management rejected the credentials (HTTP {r.status})")
            if r.status == 429:
                ra = r.headers.get("retry-after", "")
                wait = float(ra) if ra.isdigit() else 60.0
                self._not_before = self.now() + min(3600.0, max(5.0, wait))
                raise RateLimited(self._not_before)
            if r.status == 400:
                return 400, None
            if r.status != 200:
                raise ConnectionError(f"Jira Service Management answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Jira Service Management answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("Jira Service Management answered non-JSON") from None

    def _alert(self, raw: Any, show: str) -> T.Ticket | None:
        """One alert -> a Ticket; None for a closed one. Never reads description, details, notes or responders."""
        try:
            tiny = str(raw["tinyId"])
            if not TINY_RE.match(tiny):
                raise KeyError("tinyId")
            if str(raw.get("status") or "open").lower() == "closed":
                return None
            created = parse_iso(raw["createdAt"])
            if created is None:
                raise KeyError("createdAt")
            m = PRIORITY_RE.match(str(raw.get("priority") or ""))
            acked = raw.get("acknowledged") is True or raw.get("snoozed") is True
            title = str(raw.get("message") or "") if show == "titles" else ""
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from Jira Service Management (alerts)") from None
        return T.Ticket(tiny, "alert", f"p{m.group(1)}" if m else "", acked, "", created.timestamp(), title)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options) -> tuple[T.QueueResult, bool]:
        show = T.effective_show(q, o)
        query = q.query if STATUS_RE.search(q.query) else f"status: open AND ({q.query})"
        params = {"query": query, "size": str(PAGE), "sort": "createdAt", "order": "asc"}
        status, body = await self._get(ctx, "/v1/alerts", params)
        if status != 200:
            return T.QueueResult(q, error="query rejected (HTTP 400)"), False
        try:
            values = body["values"]
            if not isinstance(values, list):
                raise TypeError
            # the next-page link: "paging" (Opsgenie) or "links" (VERIFY which one JSM Operations sends)
            capped = any(isinstance(body.get(k), dict) and bool(body[k].get("next")) for k in ("paging", "links"))
        except (KeyError, TypeError, AttributeError):
            raise ValueError("unexpected answer from Jira Service Management (alerts)") from None
        alerts = [a for a in (self._alert(v, show) for v in values) if a is not None]
        tickets = [] if q.count_only else alerts[: q.max]
        return T.QueueResult(q, tickets, len(alerts)), capped

    async def poll(self, ctx: Context) -> Snapshot:
        now = self.now()
        try:
            if self._not_before > now:
                raise RateLimited(self._not_before)
            snap = await self._collect(ctx, now)
        except RateLimited as e:
            if self._last is not None and now - self._last[1] < GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by Jira Service Management (retry in {max(0, int(e.until - now))} s)") from None
        self._last = (snap, now)
        return snap

    async def _collect(self, ctx: Context, now: float) -> Snapshot:
        o = self._options(ctx)
        # every queue lists alerts (a search with "is:pr" must not make it a pull-request queue)
        queues = [replace(q, kind="alert") for q in T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)]
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        for q in queues:
            res, capped = await self._queue(ctx, q, o)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
            if capped and not res.error:
                facts[f"{q.name}_capped"] = 1
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        status, body = await self._get(ctx, "/v1/alerts", {"query": "status: open", "size": "1"})
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("values"), list):
            raise ValueError("unexpected answer from Jira Service Management (alerts)")
        return "connected; Jira Service Management Operations, credentials accepted"
