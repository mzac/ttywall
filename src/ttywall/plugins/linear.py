"""linear plugin: open issues of Linear (docs/plugins/linear.md). Read-only: GraphQL is always a ``POST``, so the only
thing ever sent is one of the constant query documents in ``ALLOWED_DOCUMENTS`` to ``<url>/graphql``; queue lines become
variables, never part of a document."""

from __future__ import annotations

import json
import re
import shlex
import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._tickets as T
from ttywall.plugins._common import parse_iso, read_capped

MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 100  # listed per queue
PAGE = 250  # Linear's largest page; also the most the open count can say


def _document(name: str, fields: str) -> str:
    return (f"query {name}($filter: IssueFilter, $first: Int!) {{ "
            f"issues(filter: $filter, first: $first, orderBy: createdAt) {{ nodes {{ {fields} }} }} }}")


_FIELDS = "identifier priority createdAt slaBreachesAt team { key } state { type } assignee { "


def document(titles: bool, assignee: bool) -> str:
    return _document("TtywallIssues", _FIELDS + ("displayName" if assignee else "id") + " }" + (" title" if titles else ""))


COUNT_DOCUMENT = _document("TtywallCount", "id")
# the closed allow-list: exactly these documents, nothing else is ever sent
ALLOWED_DOCUMENTS = frozenset({COUNT_DOCUMENT, *(document(t, a) for t in (False, True) for a in (False, True))})

STATE_TYPES = ("triage", "backlog", "unstarted", "started")  # completed and canceled issues are never asked for
TEAM_RE = re.compile(r"^[A-Za-z0-9]{1,10}$", re.ASCII)
NAME_MAX = 80
TERM_RE = re.compile(r"^([a-z]+)(<=|=)(.*)$", re.S)


def parse_filter(query: str, where: str = "query") -> dict[str, Any]:
    """``team=NET state=started priority<=2`` -> the ``IssueFilter`` variable. Errors name the line, never the value."""
    try:
        terms = shlex.split(query)
    except ValueError:
        raise ValueError(f"{where}: a quote is not closed") from None
    out: dict[str, Any] = {"state": {"type": {"in": list(STATE_TYPES)}}}
    seen: set[str] = set()
    for term in terms:
        m = TERM_RE.match(term)
        if not m:
            raise ValueError(f"{where}: expected terms such as team=NET state=started priority<=2")
        key, op, value = m.groups()
        if key in seen:
            raise ValueError(f"{where}: {key!r} is given twice")
        seen.add(key)
        values = value.split(",")
        if op == "<=" and key != "priority":
            raise ValueError(f"{where}: <= works only with priority")
        if key == "team":
            if not all(TEAM_RE.match(v) for v in values):
                raise ValueError(f"{where}: team= takes team keys such as NET")
            out["team"] = {"key": {"in": [v.upper() for v in values]}}
        elif key == "state":
            if not all(v in STATE_TYPES for v in values):
                raise ValueError(f"{where}: state= takes {', '.join(STATE_TYPES)}")
            out["state"] = {"type": {"in": values}}
        elif key == "priority":
            if value not in ("1", "2", "3", "4"):
                raise ValueError(f"{where}: priority takes 1 (urgent) to 4 (low)")
            out["priority"] = {"lte": int(value), "gte": 1} if op == "<=" else {"eq": int(value)}
        elif key in ("label", "project"):
            if not all(v.strip() and len(v) <= NAME_MAX and v.isprintable() for v in values):
                raise ValueError(f"{where}: {key}= takes names, separated by commas")
            names = {"name": {"in": values}}
            out["labels" if key == "label" else "project"] = {"some": names} if key == "label" else names
        elif key == "assignee":
            if value not in ("none", "any"):
                raise ValueError(f"{where}: assignee= takes none or any")
            out["assignee"] = {"null": value == "none"}
        else:
            raise ValueError(f"{where}: unknown filter {key[:30]!r}")
    return out


class Refused(Exception):
    """Linear answered the query with an error: that queue only."""


class LinearPlugin(Plugin):
    api = 1
    name = "linear"
    title = "Linear"
    category = "ticketing"
    summary = "Open issues from Linear, with priority and SLA."
    keywords = ("issues", "tickets", "tracker", "sla")
    default_interval = 60.0
    secrets = {"api_key": "Personal API key restricted to Read and to the teams shown"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "required": ["queues"],
        "properties": {
            "queues": {"type": "array", "minItems": 1, "maxItems": T.MAX_QUEUES,
                       "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                       "title": "Queues",
                       "description": "One per line: name | options | filters, e.g. "
                                      "net | title=Network | team=NET priority<=2 (filters: team state priority "
                                      "label project assignee). Options: title max (1-100) warn crit oldest=4h "
                                      "show=ids|titles|counts count_only=yes",
                       "x-ttywall": {"order": 1}},
            **T.common_properties(2),
            "sla_warn_before": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$", "default": "30m",
                                "title": "SLA at risk before", "description": "e.g. 30m or 4h",
                                "x-ttywall": {"order": 6, "advanced": True}},
            "severity": T.severity_property({"p1": "priority p1 (urgent)", "p2": "priority p2 (high)",
                                             "unassigned_long": "unassigned for too long",
                                             "sla_breached": "SLA breached", "sla_risk": "SLA at risk"}, 7),
            "url": {"type": "string", "format": "uri", "default": "https://api.linear.app", "title": "API URL",
                    "description": "Leave as it is (the plugin adds /graphql)",
                    "x-ttywall": {"order": 8, "advanced": True}},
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
        try:
            cls._parse_queues(options.get("queues"))
        except ValueError as e:
            return ["queues"], str(e)
        for field in ("unassigned_after", "sla_warn_before"):
            value = str(options.get(field) or "").strip()
            if value:
                try:
                    T.parse_duration(value)
                except ValueError as e:
                    return [field], str(e)
        return None

    @staticmethod
    def _parse_queues(lines: Any) -> list[T.Queue]:
        queues = T.parse_queues(lines, max_rows=MAX_ROWS)
        for n, q in enumerate(queues, 1):
            if q.kind != "ticket":
                raise ValueError(f"queues line {n}: Linear has issues only (no kind=pr)")
            parse_filter(q.query, f"queues line {n}")
        return queues

    # ---- requests ---------------------------------------------------------------------------------------------

    async def _query(self, ctx: Context, doc: str, variables: Mapping[str, Any]) -> list[Any]:
        """Send one allow-listed query -> the issue nodes. Redirects are not followed."""
        if doc not in ALLOWED_DOCUMENTS:  # read-only: nothing else leaves the process
            raise RuntimeError("document outside the read-only allow-list")
        now = self.now()
        if self._not_before > now:
            raise T.RateLimited(self._not_before)
        headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "ttywall",
                   "Authorization": ctx.secret("api_key", required=True)}
        url = str(ctx.config.get("url") or "https://api.linear.app").rstrip("/") + "/graphql"
        body = json.dumps({"query": doc, "variables": dict(variables)})
        async with ctx.http().request("POST", url, data=body, headers=headers, allow_redirects=False) as r:
            status, retry = r.status, r.headers.get("Retry-After")
            if status in (401, 403):
                raise AuthError(f"Linear rejected the API key (HTTP {status})")
            if status not in (200, 400, 429):
                raise ConnectionError(f"Linear answered HTTP {status}")
            raw = await read_capped(r, MAX_BODY, "the Linear answer")
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        errors = answer.get("errors") if isinstance(answer, dict) else None
        extensions = [e.get("extensions") for e in (errors if isinstance(errors, list) else []) if isinstance(e, dict)]
        codes = [str(x.get("code") or "") for x in extensions if isinstance(x, dict)]
        if status == 429 or "RATELIMITED" in codes:  # Linear sends it with HTTP 400
            wait = float(retry) if retry and retry.isdigit() else 60.0
            self._not_before = now + min(3600.0, max(5.0, wait))
            raise T.RateLimited(self._not_before)
        if "AUTHENTICATION_ERROR" in codes:
            raise AuthError("Linear rejected the API key")
        if errors or status == 400:
            code = T.clean(codes[0] if codes else "", 40)
            raise Refused(f"Linear refused the query ({code or f'HTTP {status}'})")
        try:
            nodes = answer["data"]["issues"]["nodes"]
            if not isinstance(nodes, list) or any(not isinstance(x, dict) for x in nodes):
                raise TypeError("nodes")
        except (KeyError, TypeError):
            raise ValueError("unexpected answer from Linear (issues)") from None
        return nodes

    @staticmethod
    def _ticket(raw: Any, show: str, o: T.Options, warn_before: float, now: float) -> T.Ticket:
        try:
            tid = T.clean(raw["identifier"], 40)
            opened = parse_iso(raw["createdAt"])
            if not tid or opened is None:
                raise KeyError("identifier")
            pri = int(raw.get("priority") or 0)
            team = T.clean((raw.get("team") or {}).get("key") or "", 20)
            state = str((raw.get("state") or {}).get("type") or "")
            assignee = raw.get("assignee") or None
            name = str(assignee.get("displayName") or "") if assignee and o.show_assignee else ""
            title = str(raw.get("title") or "") if show == "titles" else ""
            breaches = parse_iso(raw["slaBreachesAt"]) if raw.get("slaBreachesAt") else None
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("unexpected answer from Linear (issues)") from None
        sla = ""
        if breaches is not None:
            left = breaches.timestamp() - now
            sla = "breached" if left <= 0 else "risk" if left <= warn_before else ""
        return T.Ticket(tid, "ticket", f"p{pri}" if 1 <= pri <= 4 else "", assignee is not None, team,
                        opened.timestamp(), title, name, sla, state == "started")

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, warn_before: float, now: float) -> T.QueueResult:
        show = T.effective_show(q, o)
        doc = COUNT_DOCUMENT if q.count_only else document(show == "titles", o.show_assignee)
        try:
            nodes = await self._query(ctx, doc, {"filter": parse_filter(q.query), "first": PAGE})
        except Refused as e:
            return T.QueueResult(q, error=str(e))
        if q.count_only:
            return T.QueueResult(q, total=len(nodes))
        tickets = [self._ticket(x, show, o, warn_before, now) for x in nodes]
        return T.QueueResult(q, T.worst_first(tickets, now, o), len(nodes))

    # ---- the poll -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        o = T.options_of(ctx.config)
        queues = self._parse_queues(ctx.config.get("queues"))
        warn_before = T.parse_duration(str(ctx.config.get("sla_warn_before") or "").strip() or "30m")
        now = self.now()
        try:
            results = [await self._queue(ctx, q, o, warn_before, now) for q in queues]
        except T.RateLimited as e:
            if self._last is not None and now - self._last[1] < T.GRACE_POLLS * ctx.interval:
                old = self._last[0]
                return Snapshot(items=old.items, facts={**old.facts, "rate_limited": 1})
            raise ConnectionError(f"rate limited by Linear (retry in {max(0, int(e.until - now))} s)") from None
        items, facts = T.snapshot_parts(results, now, o, self._history)
        snap = Snapshot(items=tuple(items), facts=facts)
        self._last = (snap, now)
        return snap

    async def test(self, ctx: Context) -> str:
        bad = []
        queues = self._parse_queues(ctx.config.get("queues"))
        for q in queues:
            try:
                await self._query(ctx, COUNT_DOCUMENT, {"filter": parse_filter(q.query), "first": 1})
            except Refused as e:
                bad.append(f"{q.name}: {e}")
        if bad:
            raise ValueError("; ".join(bad)[:300])
        return f"connected; {len(queues)} queue(s) answered"
