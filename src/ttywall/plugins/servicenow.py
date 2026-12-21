"""servicenow plugin: ServiceNow incidents, changes, requests with SLA (docs/plugins/servicenow.md). Read-only: a closed
allow-list of ``GET`` requests (Table API, Aggregate API) checked before every request; the only POST is the OAuth
token request, named in the same list."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import replace
import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100
GRACE_POLLS = 3  # a rate-limited poll keeps the last good answer for this many intervals
TABLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SYS_ID_RE = re.compile(r"^[0-9a-f]{32}$")
NUMBER_RE = re.compile(r"^[A-Z]{2,10}\d{4,12}$")

# the closed allow-list: (method, path)
ALLOWED = (
    ("GET", re.compile(r"^/api/now/table/[a-z][a-z0-9_]*$")),
    ("GET", re.compile(r"^/api/now/stats/[a-z][a-z0-9_]*$")),
    ("POST", re.compile(r"^/oauth_token\.do$")),
)

# state values that mean "somebody works on it", per table (VERIFY on a current release); `state_map` adds to them
DEFAULT_IN_PROGRESS = {
    "incident": {"2"}, "sn_si_incident": {"2"}, "problem": {"104"}, "change_request": {"-1"},
    "sc_req_item": {"2"}, "sc_task": {"3"}, "sc_request": {"2"},
}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SLA_FIELDS = "task,stage,has_breached,planned_end_time"


class RateLimited(Exception):
    def __init__(self, until: float) -> None:
        super().__init__("rate limited by ServiceNow")
        self.until = until


def _val(v: Any) -> str:
    """A field value as text, whether the API sent a plain value or {value, display_value}."""
    if isinstance(v, dict):
        v = v.get("value")
    return "" if v is None else str(v)


def parse_state_map(lines: Any) -> dict[str, set[str]]:
    """``table:value = in_progress`` or ``value = in_progress`` (all tables, key ``*``) -> {table: {values}}."""
    out: dict[str, set[str]] = {}
    for n, line in enumerate(lines or [], 1):
        left, eq, right = str(line).rpartition("=")
        table, _, value = left.strip().rpartition(":")
        if (not eq or right.strip().lower() != "in_progress"
                or not re.fullmatch(r"-?\d{1,4}", value.strip()) or (table and not TABLE_RE.match(table.strip()))):
            raise ValueError(f"state_map line {n}: expected 'table:value = in_progress' (value a number)")
        out.setdefault(table.strip() or "*", set()).add(value.strip())
    return out


class ServiceNowPlugin(Plugin):
    api = 1
    name = "servicenow"
    title = "ServiceNow"
    category = "ticketing"
    summary = "ServiceNow incidents, changes and requests by encoded query, with SLA (Table API, read-only)."
    keywords = ("incident", "change", "request", "tickets", "itsm", "sla", "service-now")
    default_interval = 60.0
    secrets = {"password": "Basic auth: the password of the integration user (role snc_read_only)",
               "client_secret": "OAuth: the client secret of the OAuth application"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Instance URL",
                    "description": "https://example.service-now.com", "x-ttywall": {"order": 1}},
            "auth": {"enum": ["basic", "oauth"], "default": "basic", "title": "Sign-in",
                     "description": "basic: user name + password; oauth: OAuth 2.0 client credentials",
                     "x-ttywall": {"order": 2}},
            "username": {"type": "string", "maxLength": 200, "title": "User name",
                         "description": "Basic auth: the integration user", "x-ttywall": {"order": 3}},
            "client_id": {"type": "string", "maxLength": 200, "title": "OAuth client id",
                          "description": "OAuth: the client id of the OAuth application", "x-ttywall": {"order": 4}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | encoded query, e.g. "
                                      "incidents | title=Incidents warn=5 | priority<=2^assignment_group.name=Network. "
                                      "Options: table (default incident; change_request, sc_req_item, ...) title max "
                                      "(1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes. active=true "
                                      "is added unless the query sets active; ORDERBY priority, opened_at unless it "
                                      "has an ORDERBY", "x-ttywall": {"order": 5}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: number, priority, age; titles adds the short description (only then "
                                    "requested); counts: only per queue", "x-ttywall": {"order": 6}},
            "sla": {"type": "boolean", "default": False, "title": "Read the SLAs",
                    "description": "One more request per queue (task_sla): a breached SLA is a problem, one close to "
                                   "breaching a warning. Needs read access to task_sla", "x-ttywall": {"order": 7}},
            "sla_warn_within": {"type": "string", "default": "30m", "pattern": r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$",
                                "title": "SLA at risk within", "description": "e.g. 30m or 2h",
                                "x-ttywall": {"order": 8, "advanced": True}},
            "state_map": {"type": "array", "maxItems": 50, "items": {"type": "string", "maxLength": 80},
                          "title": "In-progress states",
                          "description": "One per line: table:value = in_progress (or value = in_progress for every "
                                         "table); adds to the defaults (incident 2, problem 104, change_request -1, "
                                         "sc_req_item 2, sc_task 3)", "x-ttywall": {"order": 9, "advanced": True}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: a ticket somebody is assigned to does not flash (not when its "
                                          "SLA is at stake)", "x-ttywall": {"order": 10, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Unassigned too long after",
                                 "description": "e.g. 4h or 1d; empty: off",
                                 "x-ttywall": {"order": 11, "advanced": True}},
            "show_assignee": {"type": "boolean", "default": False, "title": "Show the assignee",
                              "x-ttywall": {"order": 12, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority 1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority 2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             "sla_breached": {"enum": SEV_CHOICES, "default": "crit", "title": "SLA breached"},
                             "sla_risk": {"enum": SEV_CHOICES, "default": "warn", "title": "SLA at risk"}},
                         "x-ttywall": {"order": 13, "advanced": True}},
        },
        "required": ["url"],
    }
    widgets = {k: v for k, v in T.widgets().items() if k != "runs"}

    def __init__(self) -> None:
        self.now = time.time
        self._history: dict[str, list[int]] = {}
        self._not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None
        self._token = ""  # OAuth access token: memory only, never logged
        self._token_until = 0.0

    # ---- configuration --------------------------------------------------------------------------------------

    @staticmethod
    def _parse_queues(value: Any) -> list[T.Queue]:
        qs = T.parse_queues(value, max_rows=MAX_ROWS, extra={"table": str})
        for n, q in enumerate(qs, 1):
            if q.table and not TABLE_RE.match(q.table):
                raise ValueError(f"queues line {n}: table must be lowercase letters, digits and _")
        return qs

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        for field, parse in (("queues", cls._parse_queues), ("state_map", parse_state_map)):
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
        if (options.get("auth") or "basic") == "basic":
            if not str(options.get("username") or "").strip():
                return ["username"], "basic sign-in needs the user name of the integration user"
        elif not str(options.get("client_id") or "").strip():
            return ["client_id"], "OAuth sign-in needs the client id"
        return None

    def _options(self, ctx: Context) -> T.Options:
        sev = {**T.SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ua = str(ctx.config.get("unassigned_after") or "").strip()
        return T.Options(show=ctx.config.get("show") or "ids", show_assignee=bool(ctx.config.get("show_assignee")),
                         acked_when=ctx.config.get("acked_when") or "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    def _oauth(self, ctx: Context) -> bool:
        return (ctx.config.get("auth") or "basic") == "oauth"

    # ---- requests -------------------------------------------------------------------------------------------

    def _wait(self, headers: Any) -> float:
        now = self.now()
        wait = 60.0
        ra = str(headers.get("retry-after", "")).strip()
        reset = str(headers.get("x-ratelimit-reset", "")).strip()
        if ra.isdigit():
            wait = float(ra)
        elif reset.isdigit():  # epoch seconds (or seconds from now, when small)
            r = float(reset)
            wait = r - now if r > 1e9 else r
        return now + min(3600.0, max(5.0, wait))

    async def _bearer(self, ctx: Context) -> str:
        if self._token and self._token_until > self.now():
            return self._token
        secret = ctx.secret("client_secret")
        if not secret:
            raise AuthError("no client secret configured")
        base = str(ctx.config.get("url") or "").rstrip("/")
        form = {"grant_type": "client_credentials", "client_id": str(ctx.config.get("client_id") or ""),
                "client_secret": secret}
        if not any(m == "POST" and p.match("/oauth_token.do") for m, p in ALLOWED):  # pragma: no cover
            raise RuntimeError("request outside the read-only allow-list")
        async with ctx.http().request("POST", f"{base}/oauth_token.do", data=form,
                                   headers={"Accept": "application/json", "User-Agent": "ttywall"}) as r:
            if r.status in (400, 401, 403):
                raise AuthError(f"ServiceNow rejected the OAuth credentials (HTTP {r.status})")
            if r.status == 429:
                self._not_before = self._wait(r.headers)
                raise RateLimited(self._not_before)
            if r.status != 200:
                raise ConnectionError(f"ServiceNow answered HTTP {r.status} to the token request")
            raw = await read_capped(r, MAX_BODY, "the token answer")
        try:
            body = json.loads(raw)
            token = str(body["access_token"])
            ttl = float(body.get("expires_in") or 1800)
        except (ValueError, KeyError, TypeError):
            raise ValueError("unexpected answer from ServiceNow (token)") from None
        self._token, self._token_until = token, self.now() + max(30.0, ttl - 60.0)
        return token

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str]) -> tuple[int, Any]:
        """(200, body) or (400|403, None) for a query / table the instance refuses; 401 and the rest raise."""
        if not any(m == "GET" and p.match(path) for m, p in ALLOWED):
            raise RuntimeError("request outside the read-only allow-list")
        headers = {"Accept": "application/json", "User-Agent": "ttywall"}
        if self._oauth(ctx):
            headers["Authorization"] = "Bearer " + await self._bearer(ctx)
        else:
            pw = ctx.secret("password")
            if not pw:
                raise AuthError("no password configured")
            user = str(ctx.config.get("username") or "")
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        base = str(ctx.config.get("url") or "").rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            if r.status == 401:
                self._token = ""  # a revoked token is fetched again next poll
                raise AuthError("ServiceNow rejected the credentials (HTTP 401)")
            if r.status == 403:
                return 403, None
            if r.status == 429:
                self._not_before = self._wait(r.headers)
                raise RateLimited(self._not_before)
            if r.status == 400:
                return 400, None
            if r.status != 200:
                raise ConnectionError(f"ServiceNow answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the ServiceNow answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("ServiceNow answered non-JSON") from None
        if not isinstance(body, dict) or "result" not in body:
            raise ValueError("unexpected answer from ServiceNow")
        return 200, body["result"]

    # ---- queues ---------------------------------------------------------------------------------------------

    @staticmethod
    def _query(q: T.Queue) -> tuple[str, str]:
        """(query for the list, query for the count): active=true added unless the query sets it."""
        # each ^NQ part is a query of its own (they are ORed): every part without an active term gets active=true
        parts = q.query.strip().split("^NQ")
        base = "^NQ".join(p if re.search(r"(^|\^)(OR)?active(=|!=|IN|NOT IN|ISEMPTY|ISNOTEMPTY)", p)
                          else "active=true^" + p for p in parts)
        count = base
        if "ORDERBY" not in base:
            base += "^ORDERBYpriority^ORDERBYopened_at"
        return base, count

    async def _count(self, ctx: Context, table: str, query: str) -> int:
        status, res = await self._get(ctx, f"/api/now/stats/{table}", {
            "sysparm_query": query, "sysparm_count": "true", "sysparm_group_by": "priority"})
        if status != 200:
            return -status
        rows = res if isinstance(res, list) else [res]
        total = 0
        try:
            for row in rows:
                total += int(row["stats"]["count"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from ServiceNow (stats)") from None
        return total

    def _ticket(self, row: Any, table: str, show: str, o: T.Options, progress: set[str]) -> tuple[str, T.Ticket]:
        try:
            number = _val(row["number"])
            sys_id = _val(row.get("sys_id"))
            opened = parse_iso(_val(row["opened_at"]))
            if opened is None or not NUMBER_RE.match(number):
                raise KeyError("number")
            pri = _val(row.get("priority"))
            priority = f"p{pri}" if pri in ("1", "2", "3", "4", "5") else ""
            assigned = bool(_val(row.get("assigned_to")))  # a sys_id: the name is requested only with show_assignee
            who = _val(row.get("assigned_to.name")) if o.show_assignee and assigned else ""
            group = T.clean(_val(row.get("assignment_group.name")), 30)
            title = _val(row.get("short_description")) if show == "titles" else ""
            working = _val(row.get("state")) in progress
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from ServiceNow (table result)") from None
        return sys_id, T.Ticket(number, "ticket", priority, assigned, group or table, opened.timestamp(), title, who,
                                in_progress=working)

    async def _slas(self, ctx: Context, ids: list[str], warn: float, now: float) -> dict[str, str]:
        """sys_id of a ticket -> "breached" | "risk" (the worst of its running SLAs)."""
        ids = [i for i in ids if SYS_ID_RE.match(i)]
        if not ids:
            return {}
        status, rows = await self._get(ctx, "/api/now/table/task_sla", {
            "sysparm_query": "taskIN" + ",".join(ids) + "^active=true", "sysparm_fields": SLA_FIELDS,
            "sysparm_limit": str(len(ids) * 5), "sysparm_display_value": "false",
            "sysparm_exclude_reference_link": "true", "sysparm_no_count": "true"})
        if status != 200:
            raise PermissionError("no read access to task_sla: check the ACL of the integration user")
        if not isinstance(rows, list):
            raise ValueError("unexpected answer from ServiceNow (task_sla)")
        out: dict[str, str] = {}
        for r in rows:
            if not isinstance(r, dict):
                raise ValueError("unexpected answer from ServiceNow (task_sla)")
            task = _val(r.get("task"))
            stage = _val(r.get("stage"))
            state = ""
            if _val(r.get("has_breached")) == "true":
                state = "breached"
            elif stage != "paused":
                end = parse_iso(_val(r.get("planned_end_time")))
                if end is not None:
                    left = end.timestamp() - now
                    state = "breached" if left < 0 else "risk" if left <= warn else ""
            if state and out.get(task) != "breached":
                out[task] = state
        return out

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, progress: dict[str, set[str]], now: float
                     ) -> T.QueueResult:
        table = q.table or "incident"
        show = T.effective_show(q, o)
        listq, countq = self._query(q)
        total = await self._count(ctx, table, countq)
        if total < 0:
            return T.QueueResult(q, error=(f"no access to {table}: check the ACL" if total == -403
                                           else "query rejected (HTTP 400)"))
        if q.count_only:
            return T.QueueResult(q, [], total)
        # display_value=false: values (priority/state numbers, UTC times, a sys_id for the assignee); the two names
        # come from dot-walked fields, the person's only with show_assignee
        fields = ["number", "sys_id", "priority", "state", "assigned_to", "assignment_group.name", "opened_at"]
        if o.show_assignee and show != "counts":
            fields.append("assigned_to.name")
        if show == "titles":
            fields.append("short_description")  # not requested in any other mode
        status, rows = await self._get(ctx, f"/api/now/table/{table}", {
            "sysparm_query": listq, "sysparm_fields": ",".join(fields), "sysparm_limit": str(q.max),
            "sysparm_display_value": "false", "sysparm_exclude_reference_link": "true", "sysparm_no_count": "true"})
        if status != 200:
            return T.QueueResult(q, error=(f"no access to {table}: check the ACL" if status == 403
                                           else "query rejected (HTTP 400)"))
        if not isinstance(rows, list):
            raise ValueError("unexpected answer from ServiceNow (table result)")
        pset = {**{t: set(v) for t, v in DEFAULT_IN_PROGRESS.items()}}
        want = pset.get(table, set()) | progress.get("*", set()) | progress.get(table, set())
        pairs = []
        for r in rows[: q.max]:
            if not isinstance(r, dict):
                raise ValueError("unexpected answer from ServiceNow (table result)")
            pairs.append(self._ticket(r, table, show, o, want))
        if ctx.config.get("sla"):
            warn = T.parse_duration(ctx.config.get("sla_warn_within") or "30m")
            try:
                sla = await self._slas(ctx, [s for s, _ in pairs], warn, now)
            except PermissionError as e:
                return T.QueueResult(q, error=str(e))
            pairs = [(s, replace(t, sla=sla.get(s, ""))) for s, t in pairs]
        return T.QueueResult(q, [t for _, t in pairs], max(total, len(pairs)))

    # ---- the poll -------------------------------------------------------------------------------------------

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
            raise ConnectionError(f"rate limited by ServiceNow (retry in {max(0, int(e.until - now))} s)") from None
        self._last = (snap, now)
        return snap

    async def _collect(self, ctx: Context, now: float) -> Snapshot:
        o = self._options(ctx)
        queues = self._parse_queues(ctx.config.get("queues"))
        progress = parse_state_map(ctx.config.get("state_map"))
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        for q in queues:
            res = await self._queue(ctx, q, o, progress, now)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        if ctx.config.get("sla"):
            facts["sla_breached"] = sum(1 for i in items if i.labels.get("sla") == "breached")
            facts["sla_risk"] = sum(1 for i in items if i.labels.get("sla") == "risk")
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        """Counts every queue, so a filter that matches far too much (ServiceNow ignores a term it does not know)
        shows up as a number."""
        parts = []
        for q in self._parse_queues(ctx.config.get("queues")):
            table = q.table or "incident"
            n = await self._count(ctx, table, self._query(q)[1])
            parts.append(f"{q.name}: " + (f"{n} open" if n >= 0 else
                                          f"no access to {table} (check the ACL)" if n == -403 else "query rejected"))
        return "connected, credentials accepted; " + "; ".join(parts)
