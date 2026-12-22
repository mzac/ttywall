"""youtrack plugin: unresolved issues of JetBrains YouTrack (docs/plugins/youtrack.md). Read-only: the only request is
``GET <url>/api/issues``, checked before every request."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100  # listed per queue
PAGE = 500  # asked for per queue, and the most the open count can say
ALLOWED = frozenset({"/api/issues"})  # the closed allow-list: nothing else is ever requested

# priority names of the default YouTrack field; a site's own names go into priority_map
DEFAULT_PRIORITY_MAP = {"show-stopper": "p1", "critical": "p1", "major": "p2", "normal": "p3", "minor": "p4"}
_VALUE = r"(?:\{[^}]*\}|[^\s,{}]+)"
PROJECT_RE = re.compile(rf"\bproject:\s*({_VALUE}(?:\s*,\s*{_VALUE})*)", re.I)
UNRESOLVED_RE = re.compile(r"#\s*unresolved\b", re.I)
FIELD_RE = r"^[^\x00-\x1f]{1,60}$"


def check_query(query: str, where: str = "query") -> None:
    """A queue's YouTrack search query. Errors name the line, never the text."""
    if len(query) > 500 or not query.isprintable():
        raise ValueError(f"{where}: the query is too long or has control characters")
    if not UNRESOLVED_RE.search(query):
        raise ValueError(f"{where}: the query must contain #Unresolved, so that resolved issues are never listed")
    if any(not m.group(1).isascii() for m in PROJECT_RE.finditer(query)):
        raise ValueError(f"{where}: project: takes a project's ASCII name or ID")


class YouTrackPlugin(Plugin):
    api = 1
    name = "youtrack"
    title = "YouTrack"
    category = "ticketing"
    summary = "Unresolved issues from JetBrains YouTrack (Cloud or self-hosted)."
    keywords = ("jetbrains", "issues", "tickets", "tracker")
    default_interval = 60.0
    secrets = {"token": "Permanent token of a user whose role only reads issues in the projects shown"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "required": ["url", "queues"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Server URL",
                    "description": "The address of YouTrack, e.g. https://youtrack.example.com (with the path, if "
                                   "it is served under one: https://example.com/youtrack)", "x-ttywall": {"order": 1}},
            "queues": {"type": "array", "minItems": 1, "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | YouTrack search query with #Unresolved, e.g. "
                                      "net | title=Network | project: NET #Unresolved. Options: title max (1-100) "
                                      "warn crit oldest=4h show=ids|titles|counts count_only=yes",
                       "x-ttywall": {"order": 2}},
            **T.common_properties(3),
            "priority_map": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 100},
                             "title": "Priority values",
                             "description": "One per line: value = p1 (p1 to p5); adds to the defaults "
                                            "(Show-stopper, Critical = p1; Major = p2; Normal = p3; Minor = p4)",
                             "x-ttywall": {"order": 7, "advanced": True}},
            "priority_field": {"type": "string", "pattern": FIELD_RE, "default": "Priority",
                               "title": "Priority field", "x-ttywall": {"order": 8, "advanced": True}},
            "state_field": {"type": "string", "pattern": FIELD_RE, "default": "State", "title": "State field",
                            "x-ttywall": {"order": 9, "advanced": True}},
            "assignee_field": {"type": "string", "pattern": FIELD_RE, "default": "Assignee",
                               "title": "Assignee field", "x-ttywall": {"order": 10, "advanced": True}},
            "in_progress_states": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 100},
                                   "title": "In-progress states",
                                   "description": "One per line (case-insensitive); empty: In Progress",
                                   "x-ttywall": {"order": 11, "advanced": True}},
            "severity": T.severity_property({"p1": "priority p1", "p2": "priority p2",
                                             "unassigned_long": "unassigned for too long"}, 12),
        },
    }
    widgets = {k: v for k, v in T.widgets().items() if k != "runs"}

    def __init__(self) -> None:
        self.now = time.time
        self._not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None
        self._history: dict[str, list[int]] = {}

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        for field, parse in (("queues", cls._parse_queues), ("priority_map", lambda v: T.parse_priority_map(v, {}))):
            try:
                parse(options.get(field))
            except ValueError as e:
                return [field], str(e)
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
            if q.kind != "ticket":
                raise ValueError(f"queues line {n}: YouTrack has issues only (no kind=pr)")
            check_query(q.query, f"queues line {n}")
        return queues

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: list[tuple[str, str]]) -> tuple[int, Any]:
        """GET ``<url><path>`` -> (status, JSON body or None). Redirects are not followed."""
        if path not in ALLOWED:  # read-only
            raise RuntimeError("request outside the read-only allow-list")
        now = self.now()
        if self._not_before > now:
            raise T.RateLimited(self._not_before)
        headers = {"Accept": "application/json", "User-Agent": "ttywall",
                   "Authorization": f"Bearer {ctx.secret('token', required=True)}"}
        url = str(ctx.config.get("url") or "").rstrip("/") + path
        async with ctx.http().get(url, params=params, headers=headers, allow_redirects=False) as r:
            if r.status == 401:
                raise AuthError("YouTrack rejected the token (HTTP 401)")
            if r.status == 429:
                ra = r.headers.get("Retry-After")
                wait = float(ra) if ra and ra.isdigit() else 60.0
                self._not_before = now + min(3600.0, max(5.0, wait))
                raise T.RateLimited(self._not_before)
            if r.status in (400, 403):  # a refused query or project: this queue only
                return r.status, None
            if r.status != 200:
                raise ConnectionError(f"YouTrack answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the YouTrack answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("YouTrack answered non-JSON") from None

    @staticmethod
    def _refused(status: int) -> str:
        return ("the server refused the query (HTTP 400)" if status == 400
                else "not permitted to search (HTTP 403)")

    def _ticket(self, raw: Any, ctx: Context, show: str, o: T.Options, pmap: Mapping[str, str],
                progress: frozenset[str]) -> T.Ticket:
        names = {k: str(ctx.config.get(f"{k}_field") or d).lower()
                 for k, d in (("priority", "Priority"), ("state", "State"), ("assignee", "Assignee"))}
        try:
            tid = T.clean(raw["idReadable"], 40)
            if not tid:
                raise KeyError("idReadable")
            opened = float(raw["created"]) / 1000.0
            group = T.clean((raw.get("project") or {}).get("shortName") or tid.rsplit("-", 1)[0], 40)
            values: dict[str, list[Any]] = {}
            for f in raw.get("customFields") or []:
                v = f.get("value")
                values[str(f.get("name")).lower()] = [x for x in (v if isinstance(v, list) else [v]) if x]
            text = {k: [str(v.get("name") or "") for v in values.get(n, []) if isinstance(v, dict)]
                    for k, n in names.items()}
            assignee = text["assignee"][0] if o.show_assignee and text["assignee"] else ""
            title = str(raw.get("summary") or "") if show == "titles" else ""
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from YouTrack (issues)") from None
        busy = any(x.lower() in progress for x in text["state"])
        return T.Ticket(tid, "ticket", T.priority_of(text["priority"], pmap), bool(values.get(names["assignee"])),
                        group, opened, title, assignee, "", busy)

    def _params(self, ctx: Context, q: T.Queue, show: str, top: int) -> list[tuple[str, str]]:
        """Only what the queue needs: the summary is asked for only when titles are shown."""
        if q.count_only:
            return [("query", q.query), ("fields", "idReadable"), ("$top", str(top))]
        fields = "idReadable,created,project(shortName),customFields(name,value(name))"
        if show == "titles":
            fields += ",summary"
        wanted = [str(ctx.config.get(f"{k}_field") or d)
                  for k, d in (("priority", "Priority"), ("state", "State"), ("assignee", "Assignee"))]
        return [("query", q.query), ("fields", fields), ("$top", str(top)), *(("customFields", w) for w in wanted)]

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, pmap: Mapping[str, str],
                     now: float) -> T.QueueResult:
        show = T.effective_show(q, o)
        status, body = await self._get(ctx, "/api/issues", self._params(ctx, q, show, PAGE))
        if status != 200:
            return T.QueueResult(q, error=self._refused(status))
        if not isinstance(body, list) or any(not isinstance(x, dict) for x in body):
            raise ValueError("unexpected answer from YouTrack (issues)")
        if q.count_only:
            return T.QueueResult(q, total=len(body))
        states = ctx.config.get("in_progress_states") or ["In Progress"]
        progress = frozenset(str(x).strip().lower() for x in states if str(x).strip())
        tickets = [self._ticket(x, ctx, show, o, pmap, progress) for x in body]
        return T.QueueResult(q, T.worst_first(tickets, now, o, q.max), len(body))

    # ---- the poll -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        o = T.options_of(ctx.config)
        queues = self._parse_queues(ctx.config.get("queues"))
        pmap = T.parse_priority_map(ctx.config.get("priority_map"), DEFAULT_PRIORITY_MAP)
        now = self.now()
        try:
            results = [await self._queue(ctx, q, o, pmap, now) for q in queues]
        except T.RateLimited as e:
            if self._last is not None and now - self._last[1] < T.GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by YouTrack (retry in {max(0, int(e.until - now))} s)") from None
        items, facts = T.snapshot_parts(results, now, o, self._history)
        snap = Snapshot(items=tuple(items), facts=facts)
        self._last = (snap, now)
        return snap

    async def test(self, ctx: Context) -> str:
        bad = []
        queues = self._parse_queues(ctx.config.get("queues"))
        for q in queues:
            status, _ = await self._get(ctx, "/api/issues",
                                        [("query", q.query), ("fields", "idReadable"), ("$top", "1")])
            if status != 200:
                bad.append(f"{q.name}: {self._refused(status)}")
        if bad:
            raise ValueError("; ".join(bad)[:300])
        return f"connected; {len(queues)} queue(s) answered"
