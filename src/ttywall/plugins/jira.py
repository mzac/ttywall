"""jira plugin: Jira and Jira Service Management issues by JQL, with SLA (docs/plugins/jira.md). Read-only: a closed
allow-list, checked before every request: ``GET`` of the search endpoints, the field list and ``myself``, and on Cloud
the one ``POST`` ``/rest/api/3/search/approximate-count`` (it only counts the issues of a JQL query)."""

from __future__ import annotations

import base64
import json
import re
import time
from datetime import date, datetime, timezone
from typing import Any, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100
PAGE = 100  # issues per request on Cloud (the largest page with fields)
COUNT_CAP = 500  # Cloud's search has no total: count up to this many (5 pages), then say "500+"
GRACE_POLLS = 3  # a rate-limited poll keeps the last good answer for this many intervals
SLA_FIELD_RE = r"^customfield_\d{3,8}$"
# a field id, or a field name (not a bare number and not a mistyped id)
SLA_ENTRY_RE = r"^(customfield_\d{3,8}|(?!customfield_)(?!\s*\d*\s*$)[^\x00-\x1f]+)$"
FIELDS_TTL = 3600  # how long the ids found for SLA field names are kept
FIELDS_RETRY = 300  # after a field list that could not be read
COUNT_PAUSE = 300  # after an SLA count that failed on the way (timeout, HTTP 5xx, 429)
COUNT_KEEP = 3600  # how long the last good SLA counts stand in for failed ones
COUNT_RETRY = 3600  # a queue whose SLA counts Jira refused is not asked again before this
COUNT_PATH = "/rest/api/3/search/approximate-count"
GROUPS = {"project": "project", "component": "components", "issuetype": "issuetype"}  # group_by -> Jira field
EXPIRY_WARN = 14 * 86400

# the closed allow-list: every request is a GET to one of these paths
ALLOWED = (
    re.compile(r"^/rest/api/3/search/jql$"),  # Cloud
    re.compile(r"^/rest/api/2/search$"),  # Data Center / Server
    re.compile(r"^/rest/api/[23]/myself$"),
    re.compile(r"^/rest/api/[23]/field$"),  # the field list, to find SLA fields by name
)
POSTABLE = re.compile(r"^/rest/api/3/search/approximate-count$")  # a read; the only POST

DEFAULT_PRIORITY_MAP = {
    "highest": "p1", "blocker": "p1", "critical": "p1", "urgent": "p1",
    "high": "p2", "major": "p2",
    "medium": "p3", "normal": "p3",
    "low": "p4", "minor": "p4",
    "lowest": "p5", "trivial": "p5",
}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
ORDER_RE = re.compile(r"\border\s+by\b", re.I)


def without_order(jql: str) -> str:
    """The query without its ORDER BY (the count endpoint only filters). "order by" inside quotes is text."""
    bare = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', lambda m: "_" * len(m.group(0)), jql)
    m = ORDER_RE.search(bare)
    return jql[: m.start()].strip() if m else jql


def sla_state(value: Any, warn_within_ms: float) -> str:
    """One JSM SLA field value -> "", "risk" or "breached". Only the running cycle counts: a finished cycle (even a
    breached one) is history, and a paused clock is neither."""
    if not isinstance(value, dict):
        return ""
    cycle = value.get("ongoingCycle")
    if not isinstance(cycle, dict):
        return ""
    if cycle.get("breached") is True:
        return "breached"
    if cycle.get("paused") is True:
        return ""
    rem = cycle.get("remainingTime")
    millis = rem.get("millis") if isinstance(rem, dict) else None
    if isinstance(millis, (int, float)) and not isinstance(millis, bool):
        if millis < 0:
            return "breached"
        if millis <= warn_within_ms:
            return "risk"
    return ""


def match_fields(names: list[str], fields: Any) -> dict[str, list[str]]:
    """SLA field names -> custom field ids from Jira's field list (case does not matter). Where several fields share a
    name, the SLA ones win. A name that matches nothing, or only fields of another type, is absent from the result."""
    if not isinstance(fields, list):
        raise ValueError("unexpected answer from Jira (field list)")
    found: dict[str, list[tuple[str, str]]] = {}
    for f in fields:
        if not isinstance(f, dict):
            continue
        fid, name, schema = str(f.get("id") or ""), str(f.get("name") or ""), f.get("schema")
        if re.match(SLA_FIELD_RE, fid):
            kind = str(schema.get("custom") or "").lower() if isinstance(schema, dict) else ""
            if "sla" in kind or not kind:
                found.setdefault(name.strip().casefold(), []).append((kind, fid))
    out: dict[str, list[str]] = {}
    for name in names:
        hits = found.get(name.strip().casefold())
        if hits:
            out[name] = [fid for kind, fid in hits if kind or not any(h[0] for h in hits)]
    return out


def sla_jql(query: str, ids: list[str], within_s: float, on_hold: list[str]) -> tuple[str, str]:
    """(issues of ``query`` with a breached SLA or one about to breach, those with a breached one): the same rules as
    ``sla_state``, in the SLA functions of Jira Service Management. No negations: those drop issues without the field."""
    breached, risk = [], []
    for fid in ids:
        c = f"cf[{fid.removeprefix('customfield_')}]"
        breached.append(f"({c} = breached() AND ({c} = running() OR {c} = paused()))")
        risk.append(f'({c} = running() AND {c} <= remaining("{max(1, int(within_s // 60))}m"))')
    base = without_order(query)
    head = f"({base})" if base.strip() else ""
    held = ", ".join('"' + x.replace("\\", "\\\\").replace('"', '\\"') + '"' for x in on_hold)
    tail = [f"status not in ({held})"] if held else []
    return tuple(" AND ".join(p for p in [head, f"({' OR '.join(c)})", *tail] if p)
                 for c in (breached + risk, breached))


class RateLimited(Exception):
    """Jira answered 429. Not an authentication failure."""

    def __init__(self, until: float) -> None:
        super().__init__("rate limited by Jira")
        self.until = until


class JiraPlugin(Plugin):
    api = 1
    name = "jira"
    title = "Jira"
    category = "ticketing"
    summary = "Open Jira and Jira Service Management issues by JQL, with SLA (Cloud and Data Center)."
    keywords = ("issues", "tickets", "jsm", "service desk", "sla", "atlassian")
    default_interval = 60.0
    secrets = {"token": "Cloud: an API token of the account in `email`; Data Center: a personal access token. "
                        "The account needs only Browse projects (read)"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Jira URL",
                    "description": "https://example.atlassian.net (Cloud) or https://jira.example.com (Data Center)",
                    "x-ttywall": {"order": 1}},
            "flavour": {"enum": ["cloud", "datacenter"], "default": "cloud", "title": "Edition",
                        "description": "cloud: email + API token (basic auth); datacenter: personal access token "
                                       "(bearer)", "x-ttywall": {"order": 2}},
            "email": {"type": "string", "maxLength": 200, "title": "Account email",
                      "description": "Cloud only: the account the API token belongs to", "x-ttywall": {"order": 3}},
            "queues": {"type": "array", "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | JQL, e.g. "
                                      "incidents | title=Incidents warn=5 | project = OPS AND statusCategory != Done. "
                                      "Options: title max (1-100) warn crit oldest=4h show=ids|titles|counts "
                                      "count_only=yes. ORDER BY created ASC is added when the JQL has no ORDER BY",
                       "x-ttywall": {"order": 4}},
            "show": {"enum": list(T.SHOW_MODES), "default": "ids", "title": "What to show",
                     "description": "ids: key, priority, age; titles adds the summary (only then requested); "
                                    "counts: only per queue", "x-ttywall": {"order": 5}},
            "sla_fields": {"type": "array", "maxItems": 5,
                           "items": {"type": "string", "maxLength": 100, "pattern": SLA_ENTRY_RE},
                           "title": "SLA fields",
                           "description": "Jira Service Management: one SLA field per line, by name (Time to "
                                          "resolution) or by custom field id (customfield_10030). A breached SLA "
                                          "counts as a problem, one close to breaching as a warning",
                           "x-ttywall": {"order": 6}},
            "sla_warn_within": {"type": "string", "default": "30m", "pattern": r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$",
                                "title": "SLA at risk within", "description": "e.g. 30m or 2h",
                                "x-ttywall": {"order": 7, "advanced": True}},
            "on_hold_statuses": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 100},
                                 "title": "On-hold statuses",
                                 "description": "One status name per line (Waiting for customer). An issue in one of "
                                                "them counts as acknowledged and its SLA is not judged",
                                 "x-ttywall": {"order": 9, "advanced": True}},
            "acked_when": {"enum": ["assigned", "never"], "default": "assigned", "title": "Counts as acknowledged",
                           "description": "assigned: an issue somebody is assigned to does not flash (not when its "
                                          "SLA is at stake)", "x-ttywall": {"order": 8, "advanced": True}},
            "unassigned_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                                 "title": "Unassigned too long after",
                                 "description": "e.g. 4h or 1d; empty: off", "x-ttywall": {"order": 10, "advanced": True}},
            "show_assignee": {"type": "boolean", "default": False, "title": "Show the assignee",
                              "x-ttywall": {"order": 11, "advanced": True}},
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority names",
                             "description": "One per line: Jira priority name = p1 (p1 to p5); adds to the defaults "
                                            "(Highest, Blocker, Critical = p1; High, Major = p2; Medium = p3; "
                                            "Low, Minor = p4; Lowest, Trivial = p5)",
                             "x-ttywall": {"order": 12, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority p1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority p2"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unassigned for too long"},
                             "sla_breached": {"enum": SEV_CHOICES, "default": "crit", "title": "SLA breached"},
                             "sla_risk": {"enum": SEV_CHOICES, "default": "warn", "title": "SLA at risk"},
                             "token_expiry": {"enum": SEV_CHOICES, "default": "warn",
                                              "title": "token expires within 14 days"}},
                         "x-ttywall": {"order": 13, "advanced": True}},
            "group_by": {"enum": list(GROUPS), "default": "project", "title": "Group by",
                         "description": "What the group shown with each issue is: the project key, its components "
                                        "or its issue type", "x-ttywall": {"order": 14, "advanced": True}},
            "token_expires": {"type": "string", "pattern": r"^(\d{4}-\d{2}-\d{2})?$", "title": "Token expires on",
                              "description": "YYYY-MM-DD, as shown when you created the token (Jira does not tell). "
                                             "An item warns 14 days before", "x-ttywall": {"order": 15, "advanced": True}},
        },
        "required": ["url"],
    }
    widgets = {k: v for k, v in T.widgets().items() if k != "runs"}  # no CI runs in Jira

    def __init__(self) -> None:
        self.now = time.time
        self._history: dict[str, list[int]] = {}
        self._not_before = 0.0  # Retry-After of the last 429
        self._last: tuple[Snapshot, float] | None = None
        self._named: tuple[tuple[str, ...], dict[str, list[str]], float] | None = None  # names, their ids, until
        self._no_sla_count: dict[str, float] = {}  # queue name -> do not ask Jira to count before
        self._sla_seen: dict[str, tuple[tuple[int, int], float]] = {}  # queue name -> last good SLA counts, when

    # ---- configuration --------------------------------------------------------------------------------------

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
        if str(options.get("token_expires") or "").strip():
            try:
                date.fromisoformat(str(options["token_expires"]).strip())
            except ValueError:
                return ["token_expires"], "not a date (YYYY-MM-DD)"
        if (options.get("flavour") or "cloud") == "cloud" and not str(options.get("email") or "").strip():
            return ["email"], "Jira Cloud needs the account email of the API token"
        return None

    def _options(self, ctx: Context) -> T.Options:
        sev = {**T.SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        ua = str(ctx.config.get("unassigned_after") or "").strip()
        return T.Options(show=ctx.config.get("show") or "ids", show_assignee=bool(ctx.config.get("show_assignee")),
                         acked_when=ctx.config.get("acked_when") or "assigned",
                         unassigned_after=T.parse_duration(ua) if ua else None, severity=sev)

    def _cloud(self, ctx: Context) -> bool:
        return (ctx.config.get("flavour") or "cloud") == "cloud"

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None,
                   body: Mapping[str, str] | None = None) -> tuple[int, Any]:
        """A GET, or with ``body`` the one allowed POST (the approximate count)."""
        if not (any(p.match(path) for p in ALLOWED) if body is None else POSTABLE.match(path)):  # read-only
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no token configured")
        headers = {"Accept": "application/json", "User-Agent": "ttywall"}
        if self._cloud(ctx):
            email = str(ctx.config.get("email") or "")
            headers["Authorization"] = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        else:
            headers["Authorization"] = f"Bearer {token}"
        base = str(ctx.config.get("url") or "").rstrip("/")
        method = "GET" if body is None else "POST"  # POST only for COUNT_PATH (checked above), a read
        async with ctx.http().request(method, f"{base}{path}", params=params, headers=headers,
                                      json=None if body is None else dict(body),
                                      allow_redirects=body is None) as r:
            if r.status in (401, 403):
                raise AuthError(f"Jira rejected the credentials (HTTP {r.status})")
            if r.status == 429:
                ra = r.headers.get("retry-after", "")
                wait = float(ra) if ra.isdigit() else 60.0
                self._not_before = self.now() + min(3600.0, max(5.0, wait))
                raise RateLimited(self._not_before)
            if r.status == 400 or (body is not None and r.status in (404, 405)):
                return r.status, None
            if r.status != 200:
                raise ConnectionError(f"Jira answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Jira answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("Jira answered non-JSON") from None

    # ---- queues ---------------------------------------------------------------------------------------------

    async def _sla_ids(self, ctx: Context) -> tuple[list[str], list[str]]:
        """(custom field ids of ``sla_fields``, the names Jira's field list does not have). The list is only read when
        a name is configured, and kept for an hour. When it cannot be read, the ids found before stay in use (a
        breached SLA must not resolve because of it); without any, the named fields are left out."""
        entries = [str(x).strip() for x in ctx.config.get("sla_fields") or []]
        names = tuple(x for x in entries if not re.match(SLA_FIELD_RE, x))
        known: dict[str, list[str]] = {}
        if names:
            if self._named is not None and self._named[0] == names:
                known = self._named[1]
            if self._named is None or self._named[0] != names or self._named[2] <= self.now():
                ttl = FIELDS_RETRY
                try:
                    status, body = await self._get(ctx, f"/rest/api/{3 if self._cloud(ctx) else 2}/field")
                    if status == 200:
                        known, ttl = match_fields(list(names), body), FIELDS_TTL
                except (AuthError, OSError, aiohttp.ClientError, ValueError):
                    pass  # a wrong token fails on the searches anyway
                self._named = (names, known, self.now() + ttl)
        ids: list[str] = []
        for x in entries:
            ids += [i for i in ([x] if x not in names else known.get(x, [])) if i not in ids]
        return ids, [x for x in names if x not in known]

    async def _count_query(self, ctx: Context, jql: str) -> int | None:
        """How many issues a query of ours has, or None when Jira refuses it. Raises when the request failed."""
        try:
            if self._cloud(ctx):
                status, body = await self._get(ctx, COUNT_PATH, body={"jql": jql})
                n = body.get("count") if status == 200 and isinstance(body, dict) else None
            else:
                status, body = await self._get(ctx, "/rest/api/2/search",
                                               {"jql": jql, "fields": "key", "startAt": "0", "maxResults": "0"})
                n = body.get("total") if status == 200 and isinstance(body, dict) else None
        except AuthError:
            return None
        return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None

    async def _sla_counts(self, ctx: Context, res: T.QueueResult, ids: list[str]) -> tuple[int, int] | None:
        """(breached, at risk) of a whole queue as Jira counts them: one query, a second one only when the first
        finds something. A failed request never fails the poll: the last good counts stand in for a while."""
        q = res.queue
        seen = self._sla_seen.get(q.name)
        last = seen[0] if seen and self.now() - seen[1] < COUNT_KEEP else None
        if max(self._no_sla_count.get(q.name, 0.0), self._not_before) > self.now():
            return last
        on_hold = [str(x).strip() for x in ctx.config.get("on_hold_statuses") or [] if str(x).strip()]
        within = T.parse_duration(ctx.config.get("sla_warn_within") or "30m")
        both, breached_jql = sla_jql(q.query, ids, within, on_hold)
        try:
            stake = await self._count_query(ctx, both)
            breached = await self._count_query(ctx, breached_jql) if stake else stake
        except (RateLimited, OSError, aiohttp.ClientError, ValueError):
            self._no_sla_count[q.name] = self.now() + COUNT_PAUSE
            return last
        if stake is None or breached is None:
            self._no_sla_count[q.name] = self.now() + COUNT_RETRY
            self._sla_seen.pop(q.name, None)
            return None
        counts = breached, max(0, stake - breached)
        self._sla_seen[q.name] = counts, self.now()
        return counts

    def _fields(self, ctx: Context, show: str, count_only: bool, sla_fields: list[str]) -> str:
        if count_only:
            return "key"
        f = ["priority", "assignee", "created", "project"]
        if ctx.config.get("on_hold_statuses"):
            f.append("status")
        group = GROUPS.get(str(ctx.config.get("group_by") or "project"), "project")
        if group != "project":
            f.append(group)
        if show == "titles":
            f.append("summary")  # not requested in any other mode
        f += sla_fields
        return ",".join(f)

    def _ticket(self, raw: Any, show: str, o: T.Options, pmap: Mapping[str, str], sla_fields: list[str],
                warn_ms: float, on_hold: frozenset[str] = frozenset(), group_by: str = "project") -> T.Ticket:
        try:
            key = str(raw["key"])
            f = raw["fields"]
            opened = parse_iso(f["created"])
            if opened is None or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*-\d+", key):
                raise KeyError("key")
            pri = f.get("priority")
            name = str(pri.get("name") or "") if isinstance(pri, dict) else ""
            assignee = f.get("assignee")
            project = f.get("project")
            group = str(project.get("key") or "") if isinstance(project, dict) else key.rsplit("-", 1)[0]
            if group_by == "component":
                names = [str(c.get("name") or "") for c in f.get("components") or [] if isinstance(c, dict)]
                group = T.clean(", ".join(n for n in names if n), 40) or "no component"
            elif group_by == "issuetype":
                kind = f.get("issuetype")
                group = (T.clean(kind.get("name") or "", 40) if isinstance(kind, dict) else "") or "no type"
            title = str(f.get("summary") or "") if show == "titles" else ""
            who = ""
            if o.show_assignee and isinstance(assignee, dict):
                who = str(assignee.get("displayName") or "")
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from Jira (search result)") from None
        states = [sla_state(f.get(c), warn_ms) for c in sla_fields]
        sla = "breached" if "breached" in states else "risk" if "risk" in states else ""
        st = f.get("status")
        held = isinstance(st, dict) and str(st.get("name") or "").strip().lower() in on_hold
        if held:  # waiting on somebody else: acknowledged, and the clock is not our problem
            sla = ""
        return T.Ticket(key, "ticket", T.priority_of([name], pmap), bool(assignee), group, opened.timestamp(), title,
                        who, sla, on_hold=held)

    async def _count(self, ctx: Context, q: T.Queue) -> int | None:
        """Cloud's approximate count of a query; None when the site does not answer it."""
        status, body = await self._get(ctx, COUNT_PATH, body={"jql": without_order(q.query)})
        n = body.get("count") if status == 200 and isinstance(body, dict) else None
        return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None

    async def _search(self, ctx: Context, q: T.Queue, fields: str) -> tuple[list[Any], int, str]:
        """(issues to list, total, how good the total is: "" exact, "approximate", "capped" = a lower bound)."""
        jql = q.query if ORDER_RE.search(q.query) else f"{q.query} ORDER BY created ASC"
        if not self._cloud(ctx):
            params = {"jql": jql, "fields": fields, "startAt": "0", "maxResults": "1" if q.count_only else str(q.max)}
            status, body = await self._get(ctx, "/rest/api/2/search", params)
            if status != 200:
                return [], -1, ""
            try:
                issues, total = body["issues"], int(body["total"])
                if not isinstance(issues, list):
                    raise TypeError
            except (KeyError, TypeError, ValueError):
                raise ValueError("unexpected answer from Jira (search)") from None
            return issues[: q.max], total, ""
        if q.count_only and (n := await self._count(ctx, q)) is not None:
            return [], n, "approximate"
        issues: list[Any] = []
        token = ""
        last = False
        asked = q.count_only  # already tried above
        for _ in range(COUNT_CAP // PAGE):
            params = {"jql": jql, "fields": fields, "maxResults": str(PAGE)}
            if token:
                params["nextPageToken"] = token
            status, body = await self._get(ctx, "/rest/api/3/search/jql", params)
            if status != 200:
                return [], -1, ""
            try:
                page = body["issues"]
                if not isinstance(page, list):
                    raise TypeError
                nxt = body.get("nextPageToken")
                last = bool(body.get("isLast")) or not nxt or not page
            except (KeyError, TypeError, AttributeError):
                raise ValueError("unexpected answer from Jira (search)") from None
            issues += page
            if last:
                break
            if not asked and len(issues) >= q.max:  # enough to list: ask for the count instead of paging on
                asked = True
                if (n := await self._count(ctx, q)) is not None:
                    return issues[: q.max], max(n, len(issues)), "approximate"
            token = str(nxt)
        return issues[: q.max], len(issues), "" if last else "capped"

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str],
                     sla_fields: list[str]) -> tuple[T.QueueResult, str]:
        show = T.effective_show(q, o)
        warn_ms = T.parse_duration(ctx.config.get("sla_warn_within") or "30m") * 1000
        issues, total, count = await self._search(ctx, q, self._fields(ctx, show, q.count_only, sla_fields))
        if total < 0:
            return T.QueueResult(q, error="query rejected (HTTP 400)"), ""
        on_hold = frozenset(str(x).strip().lower() for x in ctx.config.get("on_hold_statuses") or [] if str(x).strip())
        group_by = str(ctx.config.get("group_by") or "project")
        tickets = [] if q.count_only else [self._ticket(x, show, o, pmap, sla_fields, warn_ms, on_hold, group_by)
                                           for x in issues]
        return T.QueueResult(q, tickets, total), count

    # ---- the poll -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        now = self.now()
        try:
            if self._not_before > now:  # Jira asked to wait: do not ask again before Retry-After
                raise RateLimited(self._not_before)
            snap = await self._collect(ctx, now)
        except RateLimited as e:
            if self._last is not None and now - self._last[1] < GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by Jira (retry in {max(0, int(e.until - now))} s)") from None
        self._last = (snap, now)
        return snap

    async def _collect(self, ctx: Context, now: float) -> Snapshot:
        o = self._options(ctx)
        queues = T.parse_queues(ctx.config.get("queues"), max_rows=MAX_ROWS)
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        items: list[Item] = []
        facts: dict[str, Any] = {}
        results = []
        taken: set[str] = set()
        sla_ids, missing = await self._sla_ids(ctx)
        for q in queues:
            res, count = await self._queue(ctx, q, o, pmap, sla_ids)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
            if count and not res.error:
                facts[f"{q.name}_{count}"] = 1
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        if missing:
            facts["sla_fields_missing"] = len(missing)
        if sla_ids:
            facts["sla_breached"] = sum(1 for i in items if i.labels.get("sla") == "breached")
            facts["sla_risk"] = sum(1 for i in items if i.labels.get("sla") == "risk")
            for res in results:  # per queue; a failed queue gets no facts (not a false 0)
                if res.error:
                    continue
                q = res.queue
                listed = [sum(1 for t in res.tickets if t.sla == word) for word in ("breached", "risk")]
                counted = None
                if q.count_only or res.total > len(res.tickets):  # not all read: Jira has to count
                    counted = await self._sla_counts(ctx, res, sla_ids)
                if counted is None and q.count_only:
                    continue
                for n, key in enumerate(("sla_breached", "sla_risk")):
                    facts[f"{q.name}_{key}"] = max(listed[n], counted[n] if counted else 0)
        expiry = self._expiry_item(ctx, o, now)
        if expiry:
            items.append(expiry)
        return Snapshot(items=tuple(items), facts=facts)

    def _expiry_item(self, ctx: Context, o: T.Options, now: float) -> Item | None:
        text = str(ctx.config.get("token_expires") or "").strip()
        if not text:
            return None
        day = date.fromisoformat(text)
        end = datetime.combine(day, datetime.min.time(), timezone.utc).timestamp() + 86400  # valid through that day
        left = end - now
        sev = Severity.parse(o.severity.get("token_expiry") or "warn") if left < EXPIRY_WARN else Severity.OK
        return Item("token/expiry", "Jira token expiry", sev, f"expires {text}" if left > 0 else "expired",
                    labels={"kind": "token"})

    async def test(self, ctx: Context) -> str:
        status, body = await self._get(ctx, "/rest/api/3/myself" if self._cloud(ctx) else "/rest/api/2/myself")
        if status != 200 or not isinstance(body, dict):
            raise ValueError("unexpected answer from Jira (myself)")
        _, missing = await self._sla_ids(ctx)
        note = f"; SLA field not found: {', '.join(missing)}" if missing else ""
        return ("connected; " + ("Jira Cloud" if self._cloud(ctx) else "Jira Data Center")
                + ", credentials accepted" + note)
