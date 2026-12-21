"""gitea plugin: issues, pull requests and Actions runs of Gitea and Forgejo (docs/plugins/gitea.md). Read-only: a
closed allow-list of ``GET`` requests under ``/api/v1``, checked before every request."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Mapping
from urllib.parse import parse_qsl, quote, urljoin, urlsplit

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 50  # Gitea's default (and usual maximum) page size
GRACE_POLLS = 3
DEFAULT_BRANCH_TTL = 3600.0

ID = r"(?a:[\w.-]+)"  # ASCII only: Gitea names are, and a quoted non-ASCII name would leave the allow-list
# the closed allow-list: every request is a GET to one of these paths (relative to <url>/api/v1)
ALLOWED = (
    re.compile(r"^/repos/issues/search$"),
    re.compile(rf"^/repos/{ID}/{ID}/issues$"),
    re.compile(rf"^/repos/{ID}/{ID}/actions/(runs|tasks)$"),
    re.compile(rf"^/repos/{ID}/{ID}$"),  # the default branch of a repository
    re.compile(r"^/version$"),
)

# the filter names a queue query may carry, per scope (the server silently ignores a name it does not know for that
# endpoint, which would list more than asked for); everything else fails the line
COMMON_FILTERS = frozenset({"labels", "milestones", "q", "since", "before"})
SCOPE_FILTERS = {
    "owner": COMMON_FILTERS | {"assigned", "created", "mentioned", "review_requested", "reviewed"},  # issue search
    "repo": COMMON_FILTERS | {"created_by", "assigned_by", "mentioned_by"},  # one repository's issues
}
FILTERS = SCOPE_FILTERS["owner"] | SCOPE_FILTERS["repo"]
SCOPES = ("owner", "repo")
NAME_RE = re.compile(r"^[\w.-]+$", re.ASCII)
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$", re.ASCII)
REF_RE = re.compile(r"^[\w./-]{1,100}$")

DEFAULT_PRIORITY_MAP = {
    "P0": "p1", "P1": "p1", "priority/critical": "p1", "priority: critical": "p1", "priority/p1": "p1",
    "P2": "p2", "priority/high": "p2", "priority: high": "p2", "priority/p2": "p2",
    "P3": "p3", "priority/medium": "p3", "priority: medium": "p3", "priority/p3": "p3",
    "P4": "p4", "priority/low": "p4", "priority: low": "p4", "priority/p4": "p4",
}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
FAILED = {"failure", "failed", "timed_out", "error"}
OTHER = {"cancelled", "canceled", "skipped", "aborted"}
UNFINISHED = {"running", "waiting", "blocked", "queued", "pending", "requested", "in_progress", "unknown", ""}


def _bad_path(value: str) -> bool:
    return any(set(x) <= {"."} for x in value.split("/"))


def parse_scope(query: str, where: str = "query") -> tuple[str, str, dict[str, str]]:
    """``owner=example-org&labels=prod`` -> (``owner``|``repo``, path, filters). Errors name the line, never the
    value."""
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise ValueError(f"{where}: the query must be name=value pairs joined by &") from None
    scope, path, filters = "", "", {}
    for k, v in pairs:
        if k in SCOPES:
            if scope:
                raise ValueError(f"{where}: give either owner= or repo=, once")
            ok = (NAME_RE if k == "owner" else REPO_RE).match(v) and not _bad_path(v)
            if not ok:
                raise ValueError(f"{where}: {k}= must be {'a user or organisation name' if k == 'owner' else 'owner/repo'}")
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
        raise ValueError(f"{where}: needs owner=... or repo=...")
    for k in filters:
        if k not in SCOPE_FILTERS[scope]:
            raise ValueError(f"{where}: filter {k!r} works only with "
                             f"{'repo=' if scope == 'owner' else 'owner='} (the server would ignore it here)")
    return scope, path, filters


def parse_actions(lines: Any) -> list[dict[str, str]]:
    """``owner/repo [branch]`` per line (an empty branch: the repository's default branch)."""
    out = []
    for n, line in enumerate(lines or [], 1):
        where = f"actions line {n}"
        parts = str(line).split()
        if not 1 <= len(parts) <= 2 or not REPO_RE.match(parts[0]) or _bad_path(parts[0]):
            raise ValueError(f"{where}: expected 'owner/repo [branch]'")
        if len(parts) == 2 and not REF_RE.match(parts[1]):
            raise ValueError(f"{where}: cannot read {parts[1][:30]!r} as a branch")
        out.append({"repo": parts[0], "branch": parts[1] if len(parts) == 2 else ""})
    return out


class RateLimited(Exception):
    """The server answered 429. Not an authentication failure."""

    def __init__(self, until: float) -> None:
        super().__init__("rate limited")
        self.until = until


class GiteaPlugin(Plugin):
    api = 1
    name = "gitea"
    title = "Gitea / Forgejo"
    category = "ticketing"
    summary = "Open issues, pull requests and Actions runs from Gitea or Forgejo (self-hosted, Codeberg)."
    keywords = ("forgejo", "codeberg", "issues", "pull requests", "actions", "ci", "tickets")
    default_interval = 60.0
    secrets = {"token": "Access token with read:issue and read:repository (nothing that writes); optional for "
                        "public repositories"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Server URL",
                    "description": "The address of the Gitea or Forgejo server, e.g. https://git.example.com "
                                   "(https://codeberg.org for Codeberg)", "x-ttywall": {"order": 1}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | filters, e.g. "
                                      "bugs | title=Bugs | owner=example-org&labels=bug "
                                      "(repo=example-org/app for one repository; kind=pr in the options for pull "
                                      "requests). Options: title max (1-50) warn crit oldest=4h kind=ticket|pr "
                                      "show=ids|titles|counts count_only=yes",
                       "x-ttywall": {"order": 2}},
            "actions": {"type": "array", "maxItems": 50, "items": {"type": "string", "maxLength": 200},
                        "title": "Actions runs",
                        "description": "One per line: owner/repo [branch]. The latest finished run on the branch "
                                       "(default: the repository's default branch)", "x-ttywall": {"order": 3}},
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
                                            "(P1, priority/critical = p1; P2, priority/high = p2 ...)",
                             "x-ttywall": {"order": 8, "advanced": True}},
            "in_progress_labels": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 100},
                                   "title": "In-progress labels",
                                   "description": "One label per line (case-insensitive), e.g. status/in-progress: "
                                                  "a ticket carrying one has the state in progress and counts as "
                                                  "acknowledged like an assigned one",
                                   "x-ttywall": {"order": 10, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority p1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority p2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             "ci_failed": {"enum": SEV_CHOICES, "default": "warn", "title": "run failed"},
                             "ci_cancelled": {"enum": SEV_CHOICES, "default": "info", "title": "run cancelled"}},
                         "x-ttywall": {"order": 9, "advanced": True}},
        },
    }
    widgets = T.widgets()

    def __init__(self) -> None:
        self.now = time.time
        self._not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None
        self._history: dict[str, list[int]] = {}
        self._default_branch: dict[str, tuple[str, float]] = {}

    # ---- configuration --------------------------------------------------------------------------------------

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        for field, parse in (("queues", cls._parse_queues), ("actions", parse_actions),
                             ("priority_map", lambda v: T.parse_priority_map(v, {}))):
            try:
                parse(options.get(field))
            except ValueError as e:
                return [field], str(e)
        if not (options.get("queues") or options.get("actions")):
            return ["queues"], "give at least one queue or one actions line"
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
        """GET ``<url>/api/v1<path>`` -> (status, JSON body or None, X-Total-Count header). Redirects are followed
        only within the same scheme and host, so the token never travels to another host."""
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        now = self.now()
        if self._not_before > now:
            raise RateLimited(self._not_before)
        headers = {"Accept": "application/json", "User-Agent": "ttywall"}
        token = ctx.secret("token")
        if token:
            headers["Authorization"] = f"token {token}"
        base = str(ctx.config.get("url") or "").rstrip("/")
        url = f"{base}/api/v1{path}"
        origin = urlsplit(url)[:2]
        q: Mapping[str, str] | None = params
        for _ in range(4):
            async with ctx.http().get(url, params=q, headers=headers, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308):
                    nxt = urljoin(url, r.headers.get("Location") or "")
                    if urlsplit(nxt)[:2] != origin:
                        raise ConnectionError("the server redirected to another host (not followed)")
                    url, q = nxt, None
                    continue
                if r.status == 429:
                    ra = r.headers.get("Retry-After")
                    wait = float(ra) if ra and ra.isdigit() else 60.0
                    self._not_before = now + min(3600.0, max(5.0, wait))
                    raise RateLimited(self._not_before)
                if r.status == 401:
                    raise AuthError("the server rejected the token (HTTP 401)")
                if r.status in (400, 403, 404, 422):  # a refused query or an unreadable repository: the caller decides
                    return r.status, None, ""
                if r.status != 200:
                    raise ConnectionError(f"the server answered HTTP {r.status}")
                total = r.headers.get("X-Total-Count", "")
                raw = await read_capped(r, MAX_BODY, "the server's answer")
            try:
                return 200, json.loads(raw), total
            except ValueError:
                raise ValueError("the server answered non-JSON") from None
        raise ConnectionError("the server redirected too often")

    # ---- queues ---------------------------------------------------------------------------------------------

    @staticmethod
    def _refused(path: str, status: int) -> str:
        if status in (400, 422):
            return f"{path}: the server refused the query (HTTP {status}, check the filter values)"
        return f"{path}: not found or not permitted (HTTP {status})"

    def _ticket(self, raw: Any, kind: str, show: str, o: T.Options, pmap: Mapping[str, str], repo: str,
                progress: frozenset[str]) -> T.Ticket:
        try:
            number = int(raw["number"])
            full = str((raw.get("repository") or {}).get("full_name") or repo)
            if not REPO_RE.match(full):
                raise KeyError("repository")
            opened = parse_iso(raw["created_at"])
            if opened is None:
                raise KeyError("created_at")
            labels = [str(x["name"]) for x in raw.get("labels") or [] if isinstance(x, dict) and x.get("name")]
            assignees = raw.get("assignees") or ([raw["assignee"]] if raw.get("assignee") else [])
            assignee = str(assignees[0].get("login") or "") if assignees and o.show_assignee else ""
            title = str(raw.get("title") or "") if show == "titles" else ""  # dropped here in every other mode
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from the server (list)") from None
        busy = bool(progress) and any(x.lower() in progress for x in labels)
        return T.Ticket(f"{full}#{number}", kind, T.priority_of(labels, pmap), bool(assignees), full,
                        opened.timestamp(), title, assignee, "", busy)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str]) -> T.QueueResult:
        scope, path, filters = parse_scope(q.query)
        if scope == "owner":
            url, params = "/repos/issues/search", {"owner": path}
        else:
            url, params = f"/repos/{quote(path, safe='/')}/issues", {}
        params = {**params, "state": "open", "type": "pulls" if q.kind == "pr" else "issues",
                  "limit": "1" if q.count_only else str(q.max), "page": "1", **filters}
        status, body, total_h = await self._get(ctx, url, params)
        if status != 200:
            return T.QueueResult(q, error=self._refused(path, status))
        if not isinstance(body, list):
            raise ValueError("unexpected answer from the server (list)")
        rows = [x for x in body if isinstance(x, dict)]
        if len(rows) != len(body):
            raise ValueError("unexpected answer from the server (list)")
        if q.kind == "pr":  # drafts are not asked for
            rows = [x for x in rows if not (x.get("pull_request") or {}).get("draft")]
        show = T.effective_show(q, o)
        progress = frozenset(str(x).strip().lower() for x in ctx.config.get("in_progress_labels") or [] if str(x).strip())
        repo = path if scope == "repo" else ""
        tickets = [] if q.count_only else sorted(
            (self._ticket(x, q.kind, show, o, pmap, repo, progress) for x in rows[: q.max]), key=lambda t: t.opened)
        total = int(total_h) if total_h.isdigit() else len(rows)
        return T.QueueResult(q, tickets, max(total, len(rows)))

    # ---- Actions runs ---------------------------------------------------------------------------------------

    async def _default_branch_of(self, ctx: Context, repo: str) -> str:
        hit = self._default_branch.get(repo)
        if hit is not None and self.now() - hit[1] < DEFAULT_BRANCH_TTL:
            return hit[0]
        status, body, _ = await self._get(ctx, f"/repos/{quote(repo, safe='/')}")
        name = body.get("default_branch") if status == 200 and isinstance(body, dict) else None
        if isinstance(name, str) and REF_RE.match(name):
            self._default_branch[repo] = (name, self.now())
            return name
        return hit[0] if hit is not None else "main"

    @staticmethod
    def _latest_finished(rows: list[Mapping[str, Any]], branch: str) -> tuple[str, float | None] | None:
        """(result, finished at) of the newest finished run on ``branch``, or None. Rows are runs (Gitea 1.25+:
        ``status`` + ``conclusion``, ``head_branch``; Forgejo 12+: ``status``, ``prettyref``) or, from
        ``actions/tasks``, jobs (``run_number`` groups the jobs of one run, the newest attempt of a job counts)."""
        groups: dict[Any, dict[Any, Mapping[str, Any]]] = {}
        for r in rows:
            if (r.get("head_branch") or r.get("prettyref")) != branch:  # neither server filters every list by branch
                continue
            run_id = r.get("run_number") or r.get("index_in_repo") or r.get("id")
            job = (r.get("workflow_id"), r.get("name")) if "run_number" in r and "name" in r else None
            jobs = groups.setdefault(run_id, {})
            old = jobs.get(job)
            if old is None or int(r.get("id") or 0) > int(old.get("id") or 0):
                jobs[job] = r
        order = sorted(groups.items(), key=lambda g: max(int(r.get("id") or 0) for r in g[1].values()), reverse=True)
        for _, jobs in order:
            results = [str(r.get("conclusion") or r.get("status") or "").lower() for r in jobs.values()]
            if any(x in UNFINISHED for x in results):
                continue  # still running: it does not hide the last result
            if any(x in FAILED for x in results):
                result = "failure"
            elif any(x in OTHER and x != "skipped" for x in results):
                result = "cancelled"
            elif all(x == "skipped" for x in results):
                result = "skipped"
            else:
                result = "success" if "success" in results else results[0]
            at = None
            for r in jobs.values():
                for f in ("completed_at", "stopped", "updated_at", "updated", "started_at", "run_started_at",
                          "created_at", "created"):
                    t = parse_iso(r.get(f)) if isinstance(r.get(f), str) and r.get(f) else None
                    if t and t.timestamp() > 0:  # an unset time is year 1
                        at = max(at or 0.0, t.timestamp())
                        break
            return result, at
        return None

    async def _runs(self, ctx: Context, line: Mapping[str, str], o: T.Options) -> list[Item]:
        repo = line["repo"]
        branch = line["branch"] or await self._default_branch_of(ctx, repo)
        base = f"/repos/{quote(repo, safe='/')}/actions"
        status, body, _ = await self._get(ctx, f"{base}/runs", {"branch": branch, "limit": str(MAX_ROWS)})
        if status == 404:  # Gitea 1.23/1.24 and Forgejo 8-11 list only the jobs ("tasks")
            status, body, _ = await self._get(ctx, f"{base}/tasks", {"limit": str(MAX_ROWS)})
        key = f"run/{repo}/actions@{branch}"
        labels = {"kind": "run", "repo": repo, "workflow": "actions", "branch": branch}
        if status != 200:
            return [Item(f"{key}/error", f"{repo} {branch}", Severity.UNKNOWN,
                         f"{self._refused(repo, status)} (Actions need Gitea 1.23 or Forgejo 8)"[:120],
                         labels={**labels, "result": "?"})]
        try:
            rows = [r for r in body["workflow_runs"] or [] if isinstance(r, dict)]
            found = self._latest_finished(rows, branch)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from the server (runs)") from None
        if found is None:
            return [Item(key, f"{repo} actions", Severity.INFO, "no finished run", labels={**labels, "result": "none"})]
        result, at = found
        sev = Severity.OK
        if result in FAILED:
            sev = Severity.parse(o.severity.get("ci_failed") or "warn")
        elif result in OTHER:
            sev = Severity.parse(o.severity.get("ci_cancelled") or "info")
        norm = "failure" if result in FAILED else "cancelled" if result in OTHER else result
        return [Item(key, f"{repo} actions", sev, norm, since=at, labels={**labels, "result": norm})]

    # ---- the poll -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        o = self._options(ctx)
        queues = self._parse_queues(ctx.config.get("queues"))
        actions = parse_actions(ctx.config.get("actions"))
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        now = self.now()
        try:
            snap = await self._collect(ctx, o, queues, actions, pmap, now)
        except RateLimited as e:
            if self._last is not None and now - self._last[1] < GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by the server (retry in {max(0, int(e.until - now))} s)") from None
        self._last = (snap, now)
        return snap

    async def _collect(self, ctx: Context, o: T.Options, queues: list[T.Queue], actions: list[dict[str, str]],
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
        for line in actions:
            runs += await self._runs(ctx, line, o)
        items += runs
        if actions:
            facts["runs_total"] = len(runs)
            facts["runs_failed"] = sum(1 for i in runs if i.labels.get("result") == "failure")
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        status, body, _ = await self._get(ctx, "/version")
        ver = str(body.get("version") or "")[:40] if status == 200 and isinstance(body, dict) else ""
        parts = [f"server {ver}" if ver else "server reachable"]
        parts.append("token set" if ctx.secret("token") else "no token: public data only")
        # every queue and actions repository once, one row each: one the token cannot read is named here
        bad: list[str] = []
        for q in self._parse_queues(ctx.config.get("queues")):
            scope, path, filters = parse_scope(q.query)
            if scope == "owner":
                url, params = "/repos/issues/search", {"owner": path}
            else:
                url, params = f"/repos/{quote(path, safe='/')}/issues", {}
            params = {**params, "state": "open", "limit": "1", "type": "pulls" if q.kind == "pr" else "issues", **filters}
            status, _, _ = await self._get(ctx, url, params)
            if status != 200:
                bad.append(f"{q.name}: {self._refused(path, status)}")
        for line in parse_actions(ctx.config.get("actions")):
            status, _, _ = await self._get(ctx, f"/repos/{quote(line['repo'], safe='/')}")
            if status != 200:
                bad.append(self._refused(line["repo"], status))
        if bad:
            raise ValueError("; ".join(bad)[:300])
        return "connected; " + ", ".join(parts)
