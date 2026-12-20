"""gitlab plugin: issues, incidents, merge requests and pipelines (docs/plugins/gitlab.md). Read-only: a closed
allow-list of ``GET`` requests under ``/api/v4``, checked before every request."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from urllib.parse import parse_qsl, quote, urljoin, urlsplit

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

DEFAULT_URL = "https://gitlab.com"
MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100  # GitLab's per_page limit
GRACE_POLLS = 3
EXPIRY_WARN = 14 * 86400
EXPIRY_TTL = 3600.0  # seconds the token's expiry date is trusted
DEFAULT_BRANCH_TTL = 3600.0

ID = r"[\w.%-]+"
# the closed allow-list: every request is a GET to one of these paths (relative to <url>/api/v4)
ALLOWED = (
    re.compile(rf"^/(projects/{ID}/|groups/{ID}/)?(issues|merge_requests|issues_statistics)$"),
    re.compile(rf"^/projects/{ID}/pipelines$"),
    re.compile(rf"^/projects/{ID}$"),  # the default branch of a project
    re.compile(r"^/personal_access_tokens/self$"),
)

# the filter names a queue query may carry; everything else fails the line
FILTERS = frozenset({
    "labels", "milestone", "assignee_username", "assignee_id", "author_username", "reviewer_username",
    "issue_type", "severity", "search", "in", "confidential", "created_after", "created_before", "updated_after",
    "updated_before", "target_branch", "source_branch", "wip", "draft", "not[labels]", "environment",
})
SCOPES = ("group", "project")
PATH_RE = re.compile(r"^[\w.-]+(/[\w.-]+)*$")
REF_RE = re.compile(r"^[\w./-]{1,100}$")
PROJECT_RE = re.compile(r"^[\w.-]+(/[\w.-]+)+$")

DEFAULT_PRIORITY_MAP = {
    "P0": "p1", "P1": "p1", "priority::1": "p1", "severity::1": "p1", "priority::critical": "p1",
    "P2": "p2", "priority::2": "p2", "severity::2": "p2", "priority::high": "p2",
    "P3": "p3", "priority::3": "p3", "severity::3": "p3", "priority::medium": "p3",
    "P4": "p4", "priority::4": "p4", "severity::4": "p4", "priority::low": "p4",
}
INCIDENT_SEVERITY = {"CRITICAL": "p1", "HIGH": "p2", "MEDIUM": "p3", "LOW": "p4"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
CI_FAILED = {"failed"}
CI_OTHER = {"canceled", "canceling", "skipped", "manual"}


def parse_scope(query: str, where: str = "query") -> tuple[str, str, dict[str, str]]:
    """``group=example-group&labels=prod`` -> (``group``|``project``, path, filters). Errors name the line, never the
    value."""
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise ValueError(f"{where}: the query must be name=value pairs joined by &") from None
    scope, path, filters = "", "", {}
    for k, v in pairs:
        if k in SCOPES:
            if scope:
                raise ValueError(f"{where}: give either group= or project=, once")
            if not PATH_RE.match(v) or any(set(x) <= {"."} for x in v.split("/")):
                raise ValueError(f"{where}: {k}= must be a path such as example-group or example-group/app")
            scope, path = k, v
        elif k in FILTERS:
            if k in filters:
                raise ValueError(f"{where}: filter {k!r} is given twice")
            if len(v) > 200:
                raise ValueError(f"{where}: the value of {k!r} is too long")
            filters[k] = v
        else:
            raise ValueError(f"{where}: unknown filter {k[:30]!r}")
    if not scope:
        raise ValueError(f"{where}: needs group=... or project=...")
    return scope, path, filters


def parse_pipelines(lines: Any) -> list[dict[str, str]]:
    """``group/project [ref]`` per line (an empty ref: the project's default branch)."""
    out = []
    for n, line in enumerate(lines or [], 1):
        where = f"pipelines line {n}"
        parts = str(line).split()
        if not 1 <= len(parts) <= 2 or not PROJECT_RE.match(parts[0]) or any(
                set(x) <= {"."} for x in parts[0].split("/")):
            raise ValueError(f"{where}: expected 'group/project [ref]'")
        if len(parts) == 2 and not REF_RE.match(parts[1]):
            raise ValueError(f"{where}: cannot read {parts[1][:30]!r} as a branch or tag")
        out.append({"project": parts[0], "ref": parts[1] if len(parts) == 2 else ""})
    return out


def due_state(value: Any, now: float) -> str:
    """GitLab's ``due_date`` (``YYYY-MM-DD``, a date without a time) -> "" | "risk" (due today) | "breached" (past the
    end of that day). Days are the server's local days; anything that is not a date is ignored."""
    if not isinstance(value, str):
        return ""
    try:
        day = datetime.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        return ""
    end = (day + timedelta(days=1)).timestamp()  # naive: the end of the day in the server's time zone
    if now >= end:
        return "breached"
    return "risk" if now >= day.timestamp() else ""


class RateLimited(Exception):
    """GitLab answered 429 or has no requests left. Not an authentication failure."""

    def __init__(self, until: float) -> None:
        super().__init__("rate limited by GitLab")
        self.until = until


class GitLabPlugin(Plugin):
    api = 1
    name = "gitlab"
    title = "GitLab"
    category = "ticketing"
    summary = "Open issues, incidents, merge requests and pipelines from GitLab (gitlab.com or self-managed)."
    keywords = ("issues", "incidents", "merge requests", "ci", "pipelines", "tickets")
    default_interval = 60.0
    secrets = {"token": "Project or group access token (role Reporter, scope read_api) or a personal access token "
                        "with read_api; optional for public projects"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "GitLab URL",
                    "description": "https://gitlab.com, or the address of a self-managed instance such as "
                                   "https://gitlab.example.com", "x-ttywall": {"order": 1}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | filters, e.g. "
                                      "incidents | title=Incidents | group=example-group&issue_type=incident&labels=prod "
                                      "(project=example-group/app for one project; kind=pr in the options for merge "
                                      "requests). Options: title max (1-100) warn crit oldest=4h kind=ticket|pr "
                                      "show=ids|titles|counts count_only=yes",
                       "x-ttywall": {"order": 2}},
            "pipelines": {"type": "array", "maxItems": 50,
                          "items": {"type": "string", "maxLength": 200}, "title": "Pipelines",
                          "description": "One per line: group/project [ref]. The latest finished pipeline on the ref "
                                         "(default: the project's default branch)", "x-ttywall": {"order": 3}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: id, priority, age; titles adds the title; counts: only per queue",
                     "x-ttywall": {"order": 4}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: a ticket somebody is assigned to does not flash",
                           "x-ttywall": {"order": 5, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Unassigned too long after",
                                 "description": "e.g. 4h or 1d; empty: off", "x-ttywall": {"order": 6, "advanced": True}},
            "show_assignee": {"type": "boolean", "default": False, "title": "Show the assignee",
                              "x-ttywall": {"order": 7, "advanced": True}},
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority labels",
                             "description": "One per line: label = p1 (p1 to p5); adds to the defaults "
                                            "(P1, priority::1, severity::1 = p1; P2, priority::2 ... = p2 ...). "
                                            "Incidents use their own severity",
                             "x-ttywall": {"order": 8, "advanced": True}},
            "in_progress_labels": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 100},
                                   "title": "In-progress labels",
                                   "description": "One label per line (case-insensitive), e.g. workflow::in progress: "
                                                  "a ticket carrying one has the state in progress and counts as "
                                                  "acknowledged like an assigned one",
                                   "x-ttywall": {"order": 10, "advanced": True}},
            "due_date_as_sla": {"type": "boolean", "default": False, "title": "Due date as SLA",
                                "description": "An issue due today is SLA at risk, one past the end of its due day "
                                               "(server time zone) SLA breached",
                                "x-ttywall": {"order": 11, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority p1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority p2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             "ci_failed": {"enum": SEV_CHOICES, "default": "warn", "title": "pipeline failed"},
                             "ci_cancelled": {"enum": SEV_CHOICES, "default": "info", "title": "pipeline cancelled"},
                             "token_expiry": {"enum": SEV_CHOICES, "default": "warn",
                                              "title": "token expires within 14 days"},
                             "sla_breached": {"enum": SEV_CHOICES, "default": "crit",
                                              "title": "past the due date (due_date_as_sla)"},
                             "sla_risk": {"enum": SEV_CHOICES, "default": "warn",
                                          "title": "due today (due_date_as_sla)"}},
                         "x-ttywall": {"order": 9, "advanced": True}},
        },
    }
    widgets = T.widgets()

    def __init__(self) -> None:
        self.now = time.time
        self._not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None
        self._expiry: tuple[str, float] | None = None  # (expires_at date or "", looked up at)
        self._history: dict[str, list[int]] = {}
        self._default_branch: dict[str, tuple[str, float]] = {}

    # ---- configuration --------------------------------------------------------------------------------------

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        for field, parse in (("queues", cls._parse_queues), ("pipelines", parse_pipelines),
                             ("priority_map", lambda v: T.parse_priority_map(v, {}))):
            try:
                parse(options.get(field))
            except ValueError as e:
                return [field], str(e)
        if not (options.get("queues") or options.get("pipelines")):
            return ["queues"], "give at least one queue or one pipelines line"
        ua = str(options.get("unassigned_after") or "").strip()
        if ua:
            try:
                T.parse_duration(ua)
            except ValueError as e:
                return ["unassigned_after"], str(e)
        return None

    @staticmethod
    def _parse_queues(lines: Any) -> list[T.Queue]:
        queues = T.parse_queues(lines, max_rows=MAX_ROWS)
        for n, q in enumerate(queues, 1):
            parse_scope(q.query, f"queues line {n}")
        return queues

    def _options(self, ctx: Context) -> T.Options:
        sev = {**T.SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ua = str(ctx.config.get("unassigned_after") or "").strip()
        return T.Options(show=ctx.config.get("show") or "ids", show_assignee=bool(ctx.config.get("show_assignee")),
                         acked_when=ctx.config.get("acked_when") or "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> tuple[int, Any, str]:
        """GET ``<url>/api/v4<path>`` -> (status, JSON body or None, X-Total header). Redirects are followed only
        within the same scheme and host, so the token never travels to another host."""
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        now = self.now()
        if self._not_before > now:
            raise RateLimited(self._not_before)
        headers = {"Accept": "application/json", "User-Agent": "ttywall"}
        token = ctx.secret("token")
        if token:
            headers["PRIVATE-TOKEN"] = token
        base = str(ctx.config.get("url") or DEFAULT_URL).rstrip("/")
        url = f"{base}/api/v4{path}"
        origin = urlsplit(url)[:2]
        q: Mapping[str, str] | None = params
        for _ in range(4):
            async with ctx.http().get(url, params=q, headers=headers, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308):
                    nxt = urljoin(url, r.headers.get("Location") or "")
                    if urlsplit(nxt)[:2] != origin:
                        raise ConnectionError("GitLab redirected to another host (not followed)")
                    url, q = nxt, None
                    continue
                rem, reset = r.headers.get("RateLimit-Remaining"), r.headers.get("RateLimit-Reset")
                if r.status == 429 or (rem == "0" and r.status == 200):
                    ra = r.headers.get("Retry-After")
                    wait = 60.0
                    if ra and ra.isdigit():
                        wait = float(ra)
                    elif reset and reset.isdigit():
                        wait = float(reset) - now
                    self._not_before = now + min(3600.0, max(5.0, wait))
                    if r.status == 429:
                        raise RateLimited(self._not_before)
                if r.status == 401:
                    raise AuthError("GitLab rejected the token (HTTP 401)")
                if r.status in (400, 403, 404):  # a refused query or an unreadable project: the caller decides
                    return r.status, None, ""
                if r.status != 200:
                    raise ConnectionError(f"GitLab answered HTTP {r.status}")
                total = r.headers.get("X-Total", "")
                raw = await read_capped(r, MAX_BODY, "the GitLab answer")
            try:
                return 200, json.loads(raw), total
            except ValueError:
                raise ValueError("GitLab answered non-JSON") from None
        raise ConnectionError("GitLab redirected too often")

    # ---- queues ---------------------------------------------------------------------------------------------

    @staticmethod
    def _refused(path: str, status: int) -> str:
        if status == 400:
            return f"{path}: GitLab refused the query (HTTP 400, check the filter values)"
        return f"{path}: not found or not permitted (HTTP {status})"

    def _priority(self, raw: Mapping[str, Any], labels: list[str], pmap: Mapping[str, str]) -> str:
        found = [x for x in (T.priority_of(labels, pmap),
                             INCIDENT_SEVERITY.get(str(raw.get("severity") or "").upper(), "")) if x]
        return min(found) if found else ""

    def _ticket(self, raw: Any, kind: str, show: str, o: T.Options, pmap: Mapping[str, str],
                progress: frozenset[str] = frozenset(), due_sla: bool = False, now: float = 0.0) -> T.Ticket:
        try:
            full = str(raw["references"]["full"])
            m = re.fullmatch(r"(.+?)[#!](\d+)", full)
            if not m:
                raise KeyError("references")
            opened = parse_iso(raw["created_at"])
            labels = [str(x) for x in raw.get("labels") or [] if isinstance(x, str)]
            assignees = raw.get("assignees") or ([raw["assignee"]] if raw.get("assignee") else [])
            assignee = str(assignees[0].get("username") or "") if assignees and o.show_assignee else ""
            title = str(raw.get("title") or "") if show == "titles" else ""  # dropped here in every other mode
            if opened is None:
                raise KeyError("created_at")
            pri = self._priority(raw, labels, pmap)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from GitLab (list)") from None
        busy = bool(progress) and any(x.lower() in progress for x in labels)
        sla = due_state(raw.get("due_date"), now) if due_sla else ""
        return T.Ticket(full, kind, pri, bool(assignees), m.group(1), opened.timestamp(), title, assignee, sla, busy)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str]) -> T.QueueResult:
        scope, path, filters = parse_scope(q.query)
        what = "merge_requests" if q.kind == "pr" else "issues"
        prefix = f"/{scope}s/{quote(path, safe='')}" if scope else ""
        params = {"state": "opened", "scope": "all", "order_by": "created_at", "sort": "asc",
                  "per_page": "1" if q.count_only else str(q.max), **filters}
        if q.kind == "pr" and "wip" not in filters and "draft" not in filters:
            params["wip"] = "no"  # drafts are left out unless the query asks for them
        status, body, total_h = await self._get(ctx, f"{prefix}/{what}", params)
        if status != 200:
            return T.QueueResult(q, error=self._refused(path, status))
        if not isinstance(body, list):
            raise ValueError("unexpected answer from GitLab (list)")
        show = T.effective_show(q, o)
        progress = frozenset(str(x).strip().lower() for x in ctx.config.get("in_progress_labels") or [] if str(x).strip())
        due_sla = bool(ctx.config.get("due_date_as_sla"))
        now = self.now()
        tickets = [] if q.count_only else [self._ticket(x, q.kind, show, o, pmap, progress, due_sla, now)
                                           for x in body[: q.max]]
        if total_h.isdigit():
            total = int(total_h)
        elif len(body) < (1 if q.count_only else q.max):
            total = len(body)
        else:  # X-Total is absent above 10,000 rows: the statistics endpoint still counts issues
            total = len(body)
            if what == "issues":
                sp = {k: v for k, v in params.items() if k not in ("per_page", "order_by", "sort", "state")}
                st, sb, _ = await self._get(ctx, f"{prefix}/issues_statistics", sp)
                try:
                    if st == 200:
                        total = max(total, int(sb["statistics"]["counts"]["opened"]))
                except (KeyError, TypeError, ValueError):
                    pass
        return T.QueueResult(q, tickets, total)

    # ---- pipelines ------------------------------------------------------------------------------------------

    async def _default_branch_of(self, ctx: Context, project: str) -> str:
        hit = self._default_branch.get(project)
        if hit is not None and self.now() - hit[1] < DEFAULT_BRANCH_TTL:
            return hit[0]
        status, body, _ = await self._get(ctx, f"/projects/{quote(project, safe='')}")
        name = body.get("default_branch") if status == 200 and isinstance(body, dict) else None
        if isinstance(name, str) and REF_RE.match(name):
            self._default_branch[project] = (name, self.now())
            return name
        return hit[0] if hit is not None else "main"

    async def _pipeline(self, ctx: Context, line: Mapping[str, str], o: T.Options) -> list[Item]:
        project = line["project"]
        ref = line["ref"] or await self._default_branch_of(ctx, project)
        status, body, _ = await self._get(ctx, f"/projects/{quote(project, safe='')}/pipelines",
                                          {"ref": ref, "scope": "finished", "order_by": "id", "sort": "desc",
                                           "per_page": "1"})
        key = f"run/{project}/pipeline@{ref}"
        labels = {"kind": "run", "repo": project, "workflow": "pipeline", "branch": ref}
        if status != 200:
            return [Item(f"{key}/error", f"{project} {ref}", Severity.UNKNOWN, self._refused(project, status),
                         labels={**labels, "result": "?"})]
        if not isinstance(body, list):
            raise ValueError("unexpected answer from GitLab (pipelines)")
        if not body:
            return [Item(key, f"{project} pipeline", Severity.INFO, "no finished pipeline",
                         labels={**labels, "result": "none"})]
        try:
            p = body[0]
            result = str(p["status"])
            at = parse_iso(p.get("updated_at") or p.get("created_at"))
        except (KeyError, TypeError, AttributeError):
            raise ValueError("unexpected answer from GitLab (pipelines)") from None
        sev = Severity.OK
        if result in CI_FAILED:
            sev = Severity.parse(o.severity.get("ci_failed") or "warn")
        elif result in CI_OTHER:
            sev = Severity.parse(o.severity.get("ci_cancelled") or "info")
        return [Item(key, f"{project} pipeline", sev, result, since=at.timestamp() if at else None,
                     labels={**labels, "result": "cancelled" if result == "canceled" else result})]

    # ---- token expiry ---------------------------------------------------------------------------------------

    async def _expiry_item(self, ctx: Context, o: T.Options, now: float) -> Item | None:
        if not ctx.secret("token"):
            return None
        if self._expiry is None or now - self._expiry[1] > EXPIRY_TTL:
            status, body, _ = await self._get(ctx, "/personal_access_tokens/self")  # unreadable: no item
            exp = body.get("expires_at") if status == 200 and isinstance(body, dict) else None
            self._expiry = (exp if isinstance(exp, str) else "", now)
        if not self._expiry[0]:
            return None
        try:
            end = datetime.strptime(self._expiry[0][:10], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() + 86400
        except ValueError:
            return None
        left = end - now
        sev = Severity.parse(o.severity.get("token_expiry") or "warn") if left < EXPIRY_WARN else Severity.OK
        return Item("token/expiry", "GitLab token expiry", sev,
                    f"expires {self._expiry[0][:10]}" if left > 0 else "expired", labels={"kind": "token"})

    # ---- the poll -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        o = self._options(ctx)
        queues = self._parse_queues(ctx.config.get("queues"))
        pipelines = parse_pipelines(ctx.config.get("pipelines"))
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        now = self.now()
        try:
            snap = await self._collect(ctx, o, queues, pipelines, pmap, now)
        except RateLimited as e:
            if self._last is not None and now - self._last[1] < GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by GitLab (retry in {max(0, int(e.until - now))} s)") from None
        self._last = (snap, now)
        return snap

    async def _collect(self, ctx: Context, o: T.Options, queues: list[T.Queue], pipelines: list[dict[str, str]],
                       pmap: Mapping[str, str], now: float) -> Snapshot:
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        for q in queues:
            res = await self._queue(ctx, q, o, pmap)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        runs: list[Item] = []
        for line in pipelines:
            runs += await self._pipeline(ctx, line, o)
        items += runs
        if pipelines:
            facts["runs_total"] = len(runs)
            facts["runs_failed"] = sum(1 for i in runs if i.labels.get("result") in CI_FAILED)
        exp = await self._expiry_item(ctx, o, now)
        if exp:
            items.append(exp)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        parts = []
        if ctx.secret("token"):
            status, body, _ = await self._get(ctx, "/personal_access_tokens/self")
            if status != 200:  # older versions, or a token type that cannot describe itself
                parts.append("token not checked (GitLab does not describe it)")
            elif not isinstance(body, dict):
                raise ValueError("unexpected answer from GitLab (token)")
            else:
                scopes = body.get("scopes") if isinstance(body.get("scopes"), list) else []
                extra = [s for s in scopes if s not in ("read_api", "read_user", "read_repository")]
                parts.append("token accepted")
                if extra:
                    parts.append(f"WARNING: scope {', '.join(map(str, extra))[:60]} allows more than reading")
                if body.get("expires_at"):
                    parts.append(f"expires {str(body['expires_at'])[:10]}")
        else:
            parts.append("no token: public data only")
        # every queue and pipelines project once, one row each: a project the token cannot read is named here
        bad: list[str] = []
        for q in self._parse_queues(ctx.config.get("queues")):
            scope, path, filters = parse_scope(q.query)
            params = {"state": "opened", "per_page": "1", **filters}
            what = "merge_requests" if q.kind == "pr" else "issues"
            status, _, _ = await self._get(ctx, f"/{scope}s/{quote(path, safe='')}/{what}", params)
            if status != 200:
                bad.append(f"{q.name}: {self._refused(path, status)}")
        for line in parse_pipelines(ctx.config.get("pipelines")):
            status, _, _ = await self._get(ctx, f"/projects/{quote(line['project'], safe='')}/pipelines",
                                           {"per_page": "1"})
            if status != 200:
                bad.append(self._refused(line["project"], status))
        if bad:
            raise ValueError("; ".join(bad)[:300])
        return "connected; " + ", ".join(parts)
