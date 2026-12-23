"""github plugin: issues, pull requests and Actions runs (docs/plugins/github.md). Read-only: a closed allow-list of
``GET`` requests (search, Actions runs, ``/user``, ``/rate_limit``), checked before every request."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

DEFAULT_URL = "https://api.github.com"
MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100  # the search API's per_page limit
SEARCH_BUDGET = 20  # search requests per minute the base accepts (GitHub: 30 per token, 10 without one)
SEARCH_BUDGET_ANON = 8
DEFAULT_BRANCH_TTL = 3600.0  # seconds a looked-up default branch is trusted
GRACE_POLLS = 3
EXPIRY_WARN = 14 * 86400
EXPIRY_HEADER = "github-authentication-token-expiration"

# the closed allow-list: every request is a GET to one of these paths
ALLOWED = (
    re.compile(r"^/search/issues$"),
    re.compile(r"^/repos/[\w.-]+/[\w.-]+/actions/runs$"),
    re.compile(r"^/repos/[\w.-]+/[\w.-]+/actions/workflows$"),
    re.compile(r"^/repos/[\w.-]+/[\w.-]+$"),  # the default branch of a repository
    re.compile(r"^/rate_limit$"),
    re.compile(r"^/user$"),
)

DEFAULT_PRIORITY_MAP = {
    "P0": "p1", "P1": "p1", "priority: critical": "p1", "sev1": "p1",
    "P2": "p2", "priority: high": "p2", "sev2": "p2",
    "P3": "p3", "priority: medium": "p3", "sev3": "p3",
    "P4": "p4", "priority: low": "p4", "sev4": "p4",
}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
FAILED = {"failure", "timed_out", "startup_failure"}
ACTION_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
BRANCH_RE = re.compile(r"^[\w./-]{1,100}$")
FILE_RE = re.compile(r"^[\w.-]+\.ya?ml$")
REPO_URL_RE = re.compile(r"/repos/([\w.-]+/[\w.-]+)$")


def parse_actions(lines: Any) -> list[dict[str, str]]:
    """``owner/repo [branch] [workflow file]`` per line (an empty branch: the repository's default branch)."""
    out = []
    for n, line in enumerate(lines or [], 1):
        where = f"actions line {n}"
        parts = str(line).split()
        if not 1 <= len(parts) <= 3 or not ACTION_RE.match(parts[0]) or any(
                set(x) <= {"."} for x in parts[0].split("/")):
            raise ValueError(f"{where}: expected 'owner/repo [branch] [workflow.yml]'")
        branch, wf = "", ""
        for p in parts[1:]:
            if FILE_RE.match(p) and not wf:
                wf = p
            elif BRANCH_RE.match(p) and not branch:
                branch = p
            else:
                raise ValueError(f"{where}: cannot read {p[:30]!r} as a branch or a workflow file")
        out.append({"repo": parts[0], "branch": branch, "workflow": wf})
    return out


def parse_expiry(text: str) -> datetime | None:
    """The token-expiry header: ``2026-03-01 12:00:00 UTC``, ``2026-03-01 12:00:00 -0800`` or ISO 8601."""
    t = " ".join(str(text).split())
    for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M %z", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(t, fmt)
        except ValueError:
            continue
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return parse_iso(t)


class RateLimited(Exception):
    """GitHub asked to wait (primary or secondary limit). Not an authentication failure."""

    def __init__(self, until: float) -> None:
        super().__init__("rate limited by GitHub")
        self.until = until


class GitHubPlugin(Plugin):
    api = 1
    name = "github"
    title = "GitHub"
    category = "code"
    summary = "Open issues, pull requests and Actions runs from GitHub."
    keywords = ("issues", "pull requests", "ci", "actions", "tickets")
    default_interval = 60.0
    secrets = {"token": "Fine-grained personal access token, read only (Issues, Pull requests, Actions: read); "
                        "optional for public repositories"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "API URL",
                    "description": "https://api.github.com, or https://github.example.com/api/v3 for GitHub "
                                   "Enterprise Server", "x-ttywall": {"order": 1}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | GitHub search query, e.g. "
                                      "reviews | title=\"Review\" kind=pr | is:pr is:open review:required org:example-org. "
                                      "Options: title max (1-100) warn crit oldest=4h kind=ticket|pr "
                                      "show=ids|titles|counts count_only=yes",
                       "x-ttywall": {"order": 2}},
            "actions": {"type": "array", "maxItems": 50,
                        "items": {"type": "string", "maxLength": 200}, "title": "Actions runs",
                        "description": "One per line: owner/repo [branch] [workflow file]. The latest completed run "
                                       "per workflow on the branch (default: the repository's default branch)", "x-ttywall": {"order": 3}},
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
                                            "(P0, P1, priority: critical, sev1 = p1; P2, priority: high, sev2 = p2 ...)",
                             "x-ttywall": {"order": 8, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority p1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority p2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             "ci_failed": {"enum": SEV_CHOICES, "default": "warn", "title": "run failed"},
                             "ci_cancelled": {"enum": SEV_CHOICES, "default": "info", "title": "run cancelled"},
                             "token_expiry": {"enum": SEV_CHOICES, "default": "warn",
                                              "title": "token expires within 14 days"}},
                         "x-ttywall": {"order": 9, "advanced": True}},
        },
    }
    widgets = T.widgets()

    def __init__(self) -> None:
        self.now = time.time
        self._not_before = 0.0
        self._etags: dict[str, tuple[str, Any]] = {}
        self._last: tuple[Snapshot, float] | None = None
        self._expiry: str = ""
        self._remaining: dict[str, int] = {}
        self._history: dict[str, list[int]] | None = None  # loaded from the saved state at the first poll
        self._default_branch: dict[str, tuple[str, float]] = {}  # repo -> (branch, looked up at)

    # ---- configuration --------------------------------------------------------------------------------------

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        for field, parse in (("queues", lambda v: T.parse_queues(v, max_rows=MAX_ROWS)), ("actions", parse_actions),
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
        if interval is not None:  # the token is not known here: the larger budget; poll() checks the real one
            try:
                n = len(T.parse_queues(options.get("queues"), max_rows=MAX_ROWS))
            except ValueError:
                n = 0
            if n * 60.0 / max(1.0, interval) > SEARCH_BUDGET:
                return ["queues"], "search-budget"
        return None

    @classmethod
    def check_saved(cls, options: Mapping[str, Any], *, has_secrets: frozenset[str], interval: float) -> tuple[list[str | int], str] | None:
        """Save time, when the secrets are known: without a token GitHub allows fewer search requests a minute."""
        if "token" in has_secrets or any(options.get(k) for k in ("token_file", "token_env")):
            return None
        try:
            n = len(T.parse_queues(options.get("queues"), max_rows=MAX_ROWS))
        except ValueError:
            return None
        if n * 60.0 / max(1.0, interval) > SEARCH_BUDGET_ANON:
            return ["queues"], (f"{n} queues every {interval:g} s need more than {SEARCH_BUDGET_ANON} search requests "
                                "a minute without a token: add a token, raise the interval or drop queues")
        return None

    def _options(self, ctx: Context) -> T.Options:
        sev = {**T.SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ua = str(ctx.config.get("unassigned_after") or "").strip()
        return T.Options(show=ctx.config.get("show") or "ids", show_assignee=bool(ctx.config.get("show_assignee")),
                         acked_when=ctx.config.get("acked_when") or "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None,
                   cache: bool = False, soft403: bool = False) -> tuple[int, Any]:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        now = self.now()
        if self._not_before > now:
            raise RateLimited(self._not_before)
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "ttywall"}
        token = ctx.secret("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        base = str(ctx.config.get("url") or DEFAULT_URL).rstrip("/")
        ck = path + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        if cache and ck in self._etags:
            headers["If-None-Match"] = self._etags[ck][0]
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            res = r.headers.get("x-ratelimit-resource", "")
            rem, reset = r.headers.get("x-ratelimit-remaining"), r.headers.get("x-ratelimit-reset")
            if rem is not None and rem.isdigit():
                self._remaining[res or "core"] = int(rem)
            exp = r.headers.get(EXPIRY_HEADER)
            if exp:
                self._expiry = exp
            if r.status == 304 and ck in self._etags:
                return 200, self._etags[ck][1]
            if r.status in (403, 429):
                text = (await r.content.read(2048)).decode("utf-8", "replace").lower()
                ra = r.headers.get("retry-after")
                if ra or rem == "0" or "rate limit" in text:
                    wait = 60.0
                    if ra and ra.isdigit():
                        wait = float(ra)
                    elif reset and reset.isdigit():
                        wait = float(reset) - now
                    self._not_before = now + min(3600.0, max(5.0, wait))
                    raise RateLimited(self._not_before)
                if soft403:  # e.g. a token without Actions: read for this repository: only that line fails
                    return r.status, None
                raise AuthError(f"GitHub refused the token (HTTP {r.status})")
            if r.status == 401:
                raise AuthError("GitHub rejected the token (HTTP 401)")
            if r.status in (404, 422):
                return r.status, None
            if r.status != 200:
                raise ConnectionError(f"GitHub answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the GitHub answer")
            etag = r.headers.get("ETag")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("GitHub answered non-JSON") from None
        if rem == "0" and reset and reset.isdigit():  # nothing left: wait for the reset before the next request
            self._not_before = max(self._not_before, float(reset))
        if cache and etag:
            if len(self._etags) > 100:
                self._etags.clear()
            self._etags[ck] = (etag, body)
        return 200, body

    # ---- queues ---------------------------------------------------------------------------------------------

    def _ticket(self, raw: Any, show: str, o: T.Options, pmap: Mapping[str, str]) -> T.Ticket | None:
        try:
            m = REPO_URL_RE.search(str(raw["repository_url"]))
            repo = m.group(1) if m else ""
            number = int(raw["number"])
            opened = parse_iso(raw["created_at"])
            labels = [str(x["name"]) for x in raw.get("labels") or [] if isinstance(x, dict) and "name" in x]
            assignees = raw.get("assignees") or ([raw["assignee"]] if raw.get("assignee") else [])
            assignee = str(assignees[0].get("login") or "") if assignees and o.show_assignee else ""
            is_pr = isinstance(raw.get("pull_request"), dict)
            title = str(raw.get("title") or "") if show == "titles" else ""  # dropped here in every other mode
            if not repo or opened is None:
                raise KeyError("repository_url")
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from GitHub (search result)") from None
        return T.Ticket(f"{repo}#{number}", "pr" if is_pr else "ticket", T.priority_of(labels, pmap),
                        bool(assignees), repo, opened.timestamp(), title, assignee)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str]) -> T.QueueResult:
        query = q.query
        if re.search(r"\bis:pr\b", query, re.I) and "draft:" not in query.lower():
            query += " draft:false"  # draft pull requests are left out unless the query asks for them
        params = {"q": query, "sort": "created", "order": "asc", "per_page": "1" if q.count_only else str(q.max)}
        status, body = await self._get(ctx, "/search/issues", params)
        if status != 200:
            return T.QueueResult(q, error=f"query rejected (HTTP {status})")
        try:
            total = int(body["total_count"])
            raws = body["items"]
            if not isinstance(raws, list):
                raise TypeError
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from GitHub (search)") from None
        show = T.effective_show(q, o)
        tickets = [] if q.count_only else [self._ticket(x, show, o, pmap) for x in raws[: q.max]]
        return T.QueueResult(q, [t for t in tickets if t], total)

    # ---- Actions --------------------------------------------------------------------------------------------

    async def _default_branch_of(self, ctx: Context, repo: str) -> str:
        """The repository's default branch (one GET /repos/{owner}/{repo}, cached and looked up again after
        ``DEFAULT_BRANCH_TTL``, so a renamed default branch is followed); ``main`` when it cannot be read."""
        hit = self._default_branch.get(repo)
        if hit is not None and self.now() - hit[1] < DEFAULT_BRANCH_TTL:
            return hit[0]
        status, body = await self._get(ctx, f"/repos/{quote(repo, safe='/')}", soft403=True)
        name = body.get("default_branch") if status == 200 and isinstance(body, dict) else None
        if isinstance(name, str) and BRANCH_RE.match(name):
            self._default_branch[repo] = (name, self.now())
            return name
        if hit is not None:
            return hit[0]  # a failed refresh keeps the last known branch
        return "main"  # not cached: tried again on the next poll

    async def _workflow_files(self, ctx: Context, repo: str) -> list[str]:
        """File names of the repository's active workflows (``GET /repos/{owner}/{repo}/actions/workflows``);
        empty when the list cannot be read (the runs alone are used then)."""
        status, body = await self._get(ctx, f"/repos/{quote(repo, safe='/')}/actions/workflows",
                                       {"per_page": "100"}, cache=True, soft403=True)
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("workflows"), list):
            return []
        files = []
        for w in body["workflows"]:
            if not isinstance(w, dict) or w.get("state", "active") != "active":
                continue
            file = str(w.get("path") or "").rsplit("/", 1)[-1]
            if FILE_RE.match(file) and file not in files:
                files.append(file)
        return files

    async def _runs(self, ctx: Context, line: Mapping[str, str], o: T.Options) -> list[Item]:
        repo, wf = line["repo"], line["workflow"]
        branch = line["branch"] or await self._default_branch_of(ctx, repo)
        path = f"/repos/{quote(repo, safe='/')}/actions/runs"
        status, body = await self._get(ctx, path, {"branch": branch, "status": "completed", "per_page": "100",
                                                   "exclude_pull_requests": "true"}, cache=True,
                                     soft403=True)
        key = f"run/{repo}/{wf or '*'}@{branch}/error"
        if status != 200:
            return [Item(key, f"{repo} {branch}", Severity.UNKNOWN, f"not found or not permitted (HTTP {status})",
                         labels={"kind": "run", "repo": repo, "workflow": wf, "branch": branch, "result": "?"})]
        try:
            runs = body["workflow_runs"]
            seen: set[str] = set()
            items = []
            for r in runs:  # newest first: the first completed run of each workflow is the latest
                if r.get("status") != "completed":
                    continue
                file = str(r.get("path") or r.get("name") or "").split("@")[0].rsplit("/", 1)[-1]
                if not file or file in seen or (wf and file != wf):
                    continue
                seen.add(file)
                result = str(r.get("conclusion") or "unknown")
                sev = Severity.OK
                if result in FAILED:
                    sev = Severity.parse(o.severity.get("ci_failed") or "warn")
                elif result in ("cancelled", "action_required"):
                    sev = Severity.parse(o.severity.get("ci_cancelled") or "info")
                at = parse_iso(r.get("updated_at") or r.get("created_at"))
                items.append(Item(f"run/{repo}/{file}@{branch}", f"{repo} {file}", sev, result,
                                  since=at.timestamp() if at else None,
                                  labels={"kind": "run", "repo": repo, "workflow": file, "branch": branch,
                                          "result": result}))
        except (KeyError, TypeError, AttributeError):
            raise ValueError("unexpected answer from GitHub (runs)") from None
        none_labels = {"kind": "run", "repo": repo, "branch": branch, "result": "none"}
        if not wf:  # every workflow of the repository, also one with no completed run among the newest 100
            for file in await self._workflow_files(ctx, repo):
                if file not in seen:
                    seen.add(file)
                    items.append(Item(f"run/{repo}/{file}@{branch}", f"{repo} {file}", Severity.INFO,
                                      "no completed run", labels={**none_labels, "workflow": file}))
        elif wf not in seen:  # a named workflow with no completed run among the newest 100 on the branch
            items.append(Item(f"run/{repo}/{wf}@{branch}", f"{repo} {wf}", Severity.INFO, "no completed run",
                              labels={**none_labels, "workflow": wf}))
        return items

    # ---- the poll -------------------------------------------------------------------------------------------

    def _expiry_item(self, o: T.Options, now: float) -> Item | None:
        if not self._expiry:
            return None
        dt = parse_expiry(self._expiry)
        if dt is None:
            return None
        left = dt.timestamp() - now
        sev = Severity.parse(o.severity.get("token_expiry") or "warn") if left < EXPIRY_WARN else Severity.OK
        when = dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
        return Item("token/expiry", "GitHub token expiry", sev, f"expires {when}" if left > 0 else "expired",
                    labels={"kind": "token"})

    async def poll(self, ctx: Context) -> Snapshot:
        o = self._options(ctx)
        queues = T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)
        actions = parse_actions(ctx.config.get("actions"))
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        budget = SEARCH_BUDGET if ctx.secret("token") else SEARCH_BUDGET_ANON
        if len(queues) * 60.0 / max(1.0, ctx.interval) > budget:
            raise ValueError(f"{len(queues)} queues every {ctx.interval:g} s need more than {budget} search requests "
                             "a minute: raise the interval or drop queues")
        now = self.now()
        try:
            snap = await self._collect(ctx, o, queues, actions, pmap, now)
        except RateLimited as e:
            if self._last is not None and now - self._last[1] < GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by GitHub (retry in {max(0, int(e.until - now))} s)") from None
        self._last = (snap, now)
        return snap

    async def _collect(self, ctx: Context, o: T.Options, queues: list[T.Queue], actions: list[dict[str, str]],
                       pmap: Mapping[str, str], now: float) -> Snapshot:
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        self._remaining = {}
        for q in queues:
            res = await self._queue(ctx, q, o, pmap)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
        T.totals(results, facts)
        if self._history is None:
            saved = ctx.load_state()
            self._history = T.load_history(saved.get("history") if isinstance(saved, dict) else None)
        before = {k: list(v) for k, v in self._history.items()}
        T.record_history(self._history, results, facts)
        if self._history != before:
            ctx.save_state({"history": self._history})
        runs: list[Item] = []
        for line in actions:
            runs += await self._runs(ctx, line, o)
        items += runs
        if actions:
            facts["runs_total"] = len(runs)
            facts["runs_failed"] = sum(1 for i in runs if i.labels.get("result") in FAILED)
        exp = self._expiry_item(o, now)
        if exp:
            items.append(exp)
        if "search" in self._remaining:
            facts["rate_remaining"] = self._remaining["search"]
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        parts = []
        if ctx.secret("token"):
            status, _ = await self._get(ctx, "/user")
            if status != 200:
                raise AuthError("GitHub did not accept the token")
            parts.append("token accepted")
        else:
            parts.append("no token: public data only")
        status, body = await self._get(ctx, "/rate_limit")
        if status != 200:  # GitHub Enterprise Server with rate limiting off answers 404
            body = {"resources": {"search": {"remaining": 0, "limit": 0}}} if status == 404 else None
        try:
            s = body["resources"]["search"]
            parts.append(f"search limit {int(s['remaining'])}/{int(s['limit'])} left" if int(s["limit"])
                         else "no rate limit reported")
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from GitHub (rate limit)") from None
        if self._expiry:
            parts.append(f"token expires {self._expiry}")
        return "connected; " + ", ".join(parts)
