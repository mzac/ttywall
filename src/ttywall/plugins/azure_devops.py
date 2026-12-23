"""azure_devops plugin: work items (WIQL queues) and pipeline builds of Azure DevOps Services and Server
(docs/plugins/azure_devops.md). Read-only: a closed allow-list of requests, checked before every request. The only
POST is the WIQL query endpoint, which runs a ``SELECT`` statement and changes nothing."""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100  # listed per queue
PAGE = 1000  # asked for per WIQL query, and the most the open count can say
BATCH = 200  # work items per read: the API's maximum
MAX_BUILDS = 50
MAX_WIQL = 2000
API_VERSIONS = ("7.1", "7.0", "6.0")  # 7.1: Services and Server 2022.1; 7.0: Server 2022; 6.0: Server 2020

SEGMENT = r"/[^/?#]+"  # one project, percent-encoded
# the closed allow-list: nothing else is ever requested
ALLOWED = (
    ("POST", re.compile(rf"^{SEGMENT}/_apis/wit/wiql$")),  # runs a query; WIQL cannot write
    ("GET", re.compile(r"^/_apis/wit/workitems$")),
    ("GET", re.compile(rf"^{SEGMENT}/_apis/build/builds$")),
)

PRIORITY_FIELD = "Microsoft.VSTS.Common.Priority"
# the values of the Priority field (1 to 4) and of the Severity field ("1 - Critical" ...)
DEFAULT_PRIORITY_MAP = {"1": "p1", "2": "p2", "3": "p3", "4": "p4",
                        "1 - critical": "p1", "2 - high": "p2", "3 - medium": "p3", "4 - low": "p4"}
# "Active" is left out on purpose: in the Agile process a new bug is already Active, and in progress counts as acked
DEFAULT_IN_PROGRESS = ("In Progress", "Doing", "Committed")

PROJECT_RE = re.compile(r'^(?!_)(?!\.+$)[^/\\?#%*:"<>|\x00-\x1f]{1,64}$')
FIELD_RE = r"^[A-Za-z][A-Za-z0-9_.]{0,127}$"
BRANCH_RE = re.compile(r"^[^\s\x00-\x1f\\?*:~^\[]{1,200}$")
# the form without a project is tried first: "12 release/5" is definition 12 on branch release/5
BUILD_TAIL = r"(?P<id>[0-9]{1,9})(?:\s+(?P<branch>\S+))?\s*$"
BUILD_LINE_RE = re.compile(r"^\s*" + BUILD_TAIL)
BUILD_PROJECT_LINE_RE = re.compile(r"^\s*(?P<project>[^/]+)/" + BUILD_TAIL)
SELECT_RE = re.compile(r"^\s*select\b", re.I)
LITERAL_RE = re.compile(r"'[^']*'|\"[^\"]*\"")

BUILD_RESULTS = {"succeeded": "success", "partiallysucceeded": "partial", "failed": "failure",
                 "canceled": "cancelled"}


def check_wiql(query: str, where: str = "query") -> None:
    """A queue's WIQL statement: a flat ``SELECT ... FROM WorkItems``. Errors name the line, never the text."""
    if len(query) > MAX_WIQL or not query.isprintable():
        raise ValueError(f"{where}: the query is too long or has control characters")
    if not SELECT_RE.match(query):
        raise ValueError(f"{where}: the query must be a WIQL statement that starts with SELECT")
    bare = LITERAL_RE.sub("''", query).lower()
    if not re.search(r"\bfrom\s+workitems\b", bare):
        raise ValueError(f"{where}: the query must read FROM WorkItems (flat queries only, not WorkItemLinks)")


def parse_builds(lines: Any, default_project: str = "") -> list[dict[str, str]]:
    """``[project/]definition-id [branch]`` per line."""
    out: list[dict[str, str]] = []
    for n, line in enumerate(lines or [], 1):
        where = f"builds line {n}"
        m = BUILD_LINE_RE.match(str(line)) or BUILD_PROJECT_LINE_RE.match(str(line))
        if not m:
            raise ValueError(f"{where}: expected '[project/]definition-id [branch]' (the id is a number)")
        project = (m.groupdict().get("project") or "").strip() or default_project
        if project and not PROJECT_RE.match(project):
            raise ValueError(f"{where}: not a project name")
        branch = m["branch"] or ""
        if branch and not BRANCH_RE.match(branch):
            raise ValueError(f"{where}: cannot read the branch name")
        entry = {"project": project, "id": str(int(m["id"])), "branch": branch}
        if entry in out:
            raise ValueError(f"{where}: given twice")
        out.append(entry)
    if len(out) > MAX_BUILDS:
        raise ValueError(f"builds: at most {MAX_BUILDS} lines")
    return out


def _chunks(seq: list[int], size: int) -> list[list[int]]:
    return [seq[i:i + size] for i in range(0, len(seq), size)]


class AzureDevOpsPlugin(Plugin):
    api = 1
    name = "azure_devops"
    title = "Azure DevOps"
    category = "ticketing"
    summary = "Work items (WIQL queues) and pipeline builds from Azure DevOps Services or Server."
    keywords = ("azure", "devops", "tfs", "vsts", "boards", "pipelines", "work items", "wiql", "ci", "tickets")
    default_interval = 60.0
    secrets = {"token": "Personal access token with only Work Items (Read), and Build (Read) for builds"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "required": ["url", "project"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Organization URL",
                    "description": "https://dev.azure.com/example-org, or for Azure DevOps Server the collection, "
                                   "e.g. https://tfs.example.com/tfs/DefaultCollection", "x-ttywall": {"order": 1}},
            "project": {"type": "string", "minLength": 1, "maxLength": 64, "title": "Project",
                        "description": "The project the queries and builds run in (a queue or builds line may name "
                                       "another)", "x-ttywall": {"order": 2}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | WIQL, e.g. bugs | title=Bugs | SELECT "
                                      "[System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND "
                                      "[System.State] <> 'Closed'. Options: title project max (1-100) warn crit "
                                      "oldest=4h show=ids|titles|counts count_only=yes",
                       "x-ttywall": {"order": 3}},
            "builds": {"type": "array", "maxItems": MAX_BUILDS, "items": {"type": "string", "maxLength": 300},
                       "title": "Builds",
                       "description": "One per line: [project/]definition-id [branch]. The latest finished build of "
                                      "that pipeline (no branch: of any branch)", "x-ttywall": {"order": 4}},
            **T.common_properties(5),
            "priority_field": {"type": "string", "pattern": FIELD_RE, "default": PRIORITY_FIELD,
                               "title": "Priority field",
                               "description": "Reference name, e.g. Microsoft.VSTS.Common.Severity",
                               "x-ttywall": {"order": 9, "advanced": True}},
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority values",
                             "description": "One per line: value = p1 (p1 to p5); adds to the defaults "
                                            "(1 to 4 = p1 to p4, the same for the Severity values)",
                             "x-ttywall": {"order": 10, "advanced": True}},
            "in_progress_states": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 100},
                                   "title": "In-progress states",
                                   "description": "One per line (case-insensitive); empty: In Progress, Doing, "
                                                  "Committed", "x-ttywall": {"order": 11, "advanced": True}},
            "api_version": {"enum": list(API_VERSIONS), "default": "7.1", "title": "REST API version",
                            "description": "7.1: Services and Server 2022.1; 7.0: Server 2022; 6.0: Server 2020",
                            "x-ttywall": {"order": 12, "advanced": True}},
            "severity": T.severity_property({"p1": "priority p1", "p2": "priority p2",
                                             "unassigned_long": "unassigned for too long"}, 13),
        },
    }
    config_schema["properties"]["severity"]["properties"].update({
        "ci_failed": {"enum": ["ok", "info", "warn", "crit"], "default": "warn", "title": "build failed"},
        "ci_partial": {"enum": ["ok", "info", "warn", "crit"], "default": "warn", "title": "build partly succeeded"},
        "ci_cancelled": {"enum": ["ok", "info", "warn", "crit"], "default": "info", "title": "build cancelled"}})
    widgets = T.widgets()

    def __init__(self) -> None:
        self.now = time.time
        self._backoff = T.Backoff("Azure DevOps")
        self._slow = 0.0  # a Retry-After sent with a good answer: the service asks to wait before the next poll
        self._history: dict[str, list[int]] = {}

    # ---- configuration --------------------------------------------------------------------------------------

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        project = str(options.get("project") or "")
        if project and not PROJECT_RE.match(project):
            return ["project"], "not a project name"
        for field, parse in (("queues", cls._parse_queues), ("builds", lambda v: parse_builds(v, project)),
                             ("priority_map", lambda v: T.parse_priority_map(v, {}))):
            try:
                parse(options.get(field))
            except ValueError as e:
                return [field], str(e)
        if not (options.get("queues") or options.get("builds")):
            return ["queues"], "give at least one queue or one builds line"
        ua = str(options.get("unassigned_after") or "").strip()
        if ua:
            try:
                T.parse_duration(ua)
            except ValueError as e:
                return ["unassigned_after"], str(e)
        return None

    @staticmethod
    def _parse_queues(lines: Any) -> list[T.Queue]:
        queues = T.parse_queues(lines, max_rows=MAX_ROWS, extra={"project": str})
        for n, q in enumerate(queues, 1):
            if q.kind != "ticket":
                raise ValueError(f"queues line {n}: a queue reads work items only (no kind=pr)")
            if q.project and not PROJECT_RE.match(q.project):
                raise ValueError(f"queues line {n}: not a project name")
            check_wiql(q.query, f"queues line {n}")
        return queues

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _request(self, ctx: Context, method: str, path: str, params: Mapping[str, str],
                       body: Mapping[str, str] | None = None) -> tuple[int, Any]:
        """``<method> <url><path>`` -> (status, JSON body or None). Redirects are not followed."""
        if not any(m == method and p.match(path) for m, p in ALLOWED):  # read-only
            raise RuntimeError("request outside the read-only allow-list")
        now = self.now()
        if self._backoff.not_before > now:
            raise T.RateLimited(self._backoff.not_before)
        pat = base64.b64encode(f":{ctx.secret('token', required=True)}".encode()).decode()
        headers = {"Accept": "application/json", "User-Agent": "ttywall", "Authorization": f"Basic {pat}"}
        url = str(ctx.config.get("url") or "").rstrip("/") + path
        query = {**params, "api-version": str(ctx.config.get("api_version") or "7.1")}
        async with ctx.http().request(method, url, params=query, json=body, headers=headers,
                                      allow_redirects=False) as r:
            retry = r.headers.get("Retry-After", "")
            if r.status == 429:
                self._backoff.hit(retry, now)
            # a bad or expired token is answered with 401, a 203 sign-in page or a redirect to the sign-in page
            if r.status in (401, 203) or (r.status in (302, 303) and "signin" in r.headers.get("Location", "").lower()):
                raise AuthError(f"Azure DevOps rejected the token (HTTP {r.status}): expired, revoked or a scope "
                                "is missing")
            if r.status in (400, 403, 404):  # a refused query or project: this queue only
                return r.status, None
            if r.status != 200:
                raise ConnectionError(f"Azure DevOps answered HTTP {r.status}")
            if retry.isdigit():
                self._slow = max(self._slow, float(retry))
            raw = await read_capped(r, MAX_BODY, "the Azure DevOps answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("Azure DevOps answered non-JSON") from None

    @staticmethod
    def _path(project: str, tail: str) -> str:
        if not PROJECT_RE.match(project):
            raise ValueError("not a project name")
        return f"/{quote(project, safe='')}{tail}"

    @staticmethod
    def _refused(status: int) -> str:
        return {400: "the server refused the request (HTTP 400, check the query and field names)",
                403: "not permitted (HTTP 403)", 404: "project not found or not permitted (HTTP 404)"}[status]

    # ---- queues ---------------------------------------------------------------------------------------------

    async def _wiql(self, ctx: Context, q: T.Queue, top: int) -> tuple[int, list[int]]:
        project = q.project or str(ctx.config.get("project") or "")
        status, body = await self._request(ctx, "POST", self._path(project, "/_apis/wit/wiql"),
                                           {"$top": str(top)}, {"query": q.query})
        if status != 200:
            return status, []
        try:
            return 200, list(dict.fromkeys(int(x["id"]) for x in body["workItems"]))[:top]
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from Azure DevOps (query)") from None

    def _ticket(self, raw: Any, show: str, o: T.Options, pmap: Mapping[str, str], priority_field: str,
                progress: frozenset[str]) -> T.Ticket:
        try:
            number = int(raw["id"])
            f = raw["fields"]
            opened = parse_iso(f["System.CreatedDate"])
            if opened is None:
                raise KeyError("System.CreatedDate")
            value = f.get(priority_field)
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            group = T.clean(f.get("System.TeamProject") or "", 40)
            state = str(f.get("System.State") or "").lower()
            who = f.get("System.AssignedTo")
            assignee = ""
            if who and o.show_assignee:  # the name only: the identity also carries the sign-in address
                assignee = (str(who.get("displayName") or "") if isinstance(who, dict)
                            else str(who).split("<")[0].strip())
            title = str(f.get("System.Title") or "") if show == "titles" else ""
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from Azure DevOps (work items)") from None
        priority = T.priority_of([str(value)], pmap) if value is not None else ""
        return T.Ticket(f"#{number}", "ticket", priority, bool(who), group, opened.timestamp(), title, assignee, "",
                        state in progress)

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str],
                     now: float) -> T.QueueResult:
        status, ids = await self._wiql(ctx, q, PAGE)
        if status != 200:
            return T.QueueResult(q, error=self._refused(status))
        if q.count_only or not ids:
            return T.QueueResult(q, total=len(ids))
        show = T.effective_show(q, o)
        priority_field = str(ctx.config.get("priority_field") or PRIORITY_FIELD)
        fields = ["System.CreatedDate", "System.State", "System.TeamProject", "System.AssignedTo", priority_field]
        if show == "titles":  # not shown: not asked for
            fields.append("System.Title")
        states = ctx.config.get("in_progress_states") or DEFAULT_IN_PROGRESS
        progress = frozenset(str(x).strip().lower() for x in states if str(x).strip())
        tickets: list[T.Ticket] = []
        missing = 0
        for chunk in _chunks(ids, BATCH):
            status, body = await self._request(ctx, "GET", "/_apis/wit/workitems",
                                               {"ids": ",".join(map(str, chunk)), "fields": ",".join(fields),
                                                "errorPolicy": "omit"})
            if status != 200:
                return T.QueueResult(q, error=self._refused(status))
            rows = body.get("value") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise ValueError("unexpected answer from Azure DevOps (work items)")
            got = [x for x in rows if x is not None]  # null: deleted or not readable by this token
            missing += len(chunk) - len(got)
            tickets += [self._ticket(x, show, o, pmap, priority_field, progress) for x in got]
        return T.QueueResult(q, T.worst_first(tickets, now, o), len(ids) - missing)

    # ---- builds ---------------------------------------------------------------------------------------------

    async def _build(self, ctx: Context, line: Mapping[str, str], o: T.Options) -> Item:
        project, definition, branch = line["project"], line["id"], line["branch"]
        params = {"definitions": definition, "statusFilter": "completed", "queryOrder": "finishTimeDescending",
                  "$top": "1"}
        if branch:
            params["branchName"] = branch if branch.startswith("refs/") else f"refs/heads/{branch}"
        status, body = await self._request(ctx, "GET", self._path(project, "/_apis/build/builds"), params)
        key = f"run/{project}/{definition}@{branch or '*'}"
        labels = {"kind": "run", "repo": project, "workflow": f"definition {definition}", "branch": branch}
        if status != 200:
            return Item(f"{key}/error", f"{project} {definition}", Severity.UNKNOWN, self._refused(status)[:120],
                        labels={**labels, "result": "?"})
        try:
            rows = body["value"]
            if not rows:
                return Item(key, f"{project} {labels['workflow']}", Severity.INFO, "no finished build",
                            labels={**labels, "result": "none"})
            run = rows[0]
            name = T.clean((run.get("definition") or {}).get("name") or "", 60) or labels["workflow"]
            raw = str(run.get("result") or "none")
            at = parse_iso(run.get("finishTime")) if run.get("finishTime") else None
            ran_on = T.clean(str(run.get("sourceBranch") or "").removeprefix("refs/heads/"), 60)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            raise ValueError("unexpected answer from Azure DevOps (builds)") from None
        result = BUILD_RESULTS.get(raw.lower(), "none")
        sev = {"success": Severity.OK, "none": Severity.INFO}.get(result)
        if sev is None:
            option, default = {"failure": ("ci_failed", "warn"), "partial": ("ci_partial", "warn"),
                               "cancelled": ("ci_cancelled", "info")}[result]
            sev = Severity.parse(o.severity.get(option) or default)
        return Item(key, f"{project} {name}", sev, result, since=at.timestamp() if at else None,
                    labels={**labels, "workflow": name, "branch": branch or ran_on, "result": result})

    # ---- the poll -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        o = T.options_of(ctx.config)
        queues = self._parse_queues(ctx.config.get("queues"))
        builds = parse_builds(ctx.config.get("builds"), str(ctx.config.get("project") or ""))
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        now = self.now()

        async def collect() -> Snapshot:
            self._slow = 0.0
            results = [await self._queue(ctx, q, o, pmap, now) for q in queues]
            items, facts = T.snapshot_parts(results, now, o, self._history)
            runs = [await self._build(ctx, line, o) for line in builds]
            if builds:
                facts["runs_total"] = len(runs)
                facts["runs_failed"] = sum(1 for i in runs if i.labels.get("result") == "failure")
            return Snapshot(items=tuple(items + runs), facts=facts)

        snap = await self._backoff.run(now, ctx.interval, collect)
        if self._slow:  # never so long that the source fails over a hint
            self._backoff.not_before = now + min(self._slow, (T.GRACE_POLLS - 1) * ctx.interval)
            self._slow = 0.0
        return snap

    async def test(self, ctx: Context) -> str:
        queues = self._parse_queues(ctx.config.get("queues"))
        builds = parse_builds(ctx.config.get("builds"), str(ctx.config.get("project") or ""))
        bad = []
        for q in queues:
            status, _ = await self._wiql(ctx, q, 1)
            if status != 200:
                bad.append(f"{q.name}: {self._refused(status)}")
        o = T.options_of(ctx.config)
        for line in builds:
            item = await self._build(ctx, line, o)
            if item.severity is Severity.UNKNOWN:
                bad.append(f"build {line['id']}: {item.detail}")
        if bad:
            raise ValueError("; ".join(bad)[:300])
        return f"connected; {len(queues)} queue(s) and {len(builds)} build line(s) answered"
