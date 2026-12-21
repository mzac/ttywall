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

from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot,
                                SourceView, TermProfile)
import ttywall.plugins._tickets as T
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, SEV_FG, Cell, draw_table, notice, parse_iso,
                                     parse_options, read_capped)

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
ALLOWED = (re.compile(r"^/v1/alerts$"), re.compile(r"^/v1/teams$"), re.compile(r"^/v1/schedules$"),
           re.compile(r"^/v1/schedules/[A-Za-z0-9-]{1,64}/on-calls$"))
MAX_SCHEDULES = 10
LOOKUP_TTL = 600.0  # the team and schedule lists change rarely: read them every 10 minutes
ONCALL_TTL = 60.0  # who is on call changes at shift boundaries: at most one request per schedule a minute
SCHEDULE_RE = r"^\s*\S[^|]{0,79}$"
MAX_ONCALL_NAMES = 8


class RateLimited(Exception):
    def __init__(self, until: float) -> None:
        super().__init__("rate limited by Jira Service Management")
        self.until = until


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or "schedule"


ONCALL_COLUMNS = (Column("SCHEDULE", 12, 30, 1), Column("ON CALL", 3, 6, 0), Column("WHO", 10, 60, 2))


class OnCallWidget:
    """One row per configured on-call schedule: how many are on call now and, when the source is set to show
    names, who. A schedule with nobody on call is coloured by its severity. Options: ``max``."""

    size_hints = SizeHints((32, 4), (70, 10), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        v = (options or {}).get("max")
        self.max = int(v) if v else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = [i for i in view.items if i.labels.get("kind") == "oncall"]
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no schedules" if view.items else "no data")
            return
        rows = []
        for i in its:
            fg = SEV_FG.get(i.severity, C_GREY)
            if i.labels.get("error"):
                rows.append((Cell(i.title, fg, True), Cell("?", fg), Cell(i.labels["error"], C_DIM)))
                continue
            count = i.labels.get("count", "0")
            who = Cell("nobody", C_DIM) if count == "0" else Cell(i.labels.get("names", ""), C_WHITE)
            rows.append((Cell(i.title, fg, i.severity >= Severity.WARN), Cell(count, fg, True), who))
        draw_table(canvas, ONCALL_COLUMNS, rows)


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
                           "x-ttywall": {"order": 8, "advanced": True}},
            "unacked_after": {"type": "string", "pattern": r"^\s*(\d+(\.\d+)?\s*[smhd]?)?\s*$",
                              "title": "Unacknowledged too long after",
                              "description": "e.g. 15m or 1h; empty: off", "x-ttywall": {"order": 9, "advanced": True}},
            "schedules": {"type": "array", "maxItems": MAX_SCHEDULES,
                          "items": {"type": "string", "pattern": SCHEDULE_RE, "maxLength": 80},
                          "title": "On-call schedules",
                          "description": "Names of schedules to show who is on call now, one per line",
                          "x-ttywall": {"order": 5}},
            "oncall_names": {"type": "boolean", "default": False, "title": "Show who is on call",
                             "description": "Off: only how many are on call. On: the names (people) reach the screen",
                             "x-ttywall": {"order": 6}},
            "group_by_team": {"type": "boolean", "default": False, "title": "Alert group: first team",
                              "description": "Reads the team list and shows the first team of an alert as its group "
                                             "(team names only, never people)", "x-ttywall": {"order": 7}},
            "api_url": {"type": "string", "format": "uri", "title": "API base",
                        "description": f"Default {API_BASE}; the cloud id is appended",
                        "x-ttywall": {"order": 10, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each priority means here",
                         "properties": {
                             "p1": {"enum": SEV_CHOICES, "default": "crit", "title": "priority P1"},
                             "p2": {"enum": SEV_CHOICES, "default": "warn", "title": "priority P2"},
                             "p3": {"enum": SEV_CHOICES, "default": "info", "title": "priority P3"},
                             "unassigned_long": {"enum": SEV_CHOICES, "default": "warn",
                                                 "title": "unacknowledged for too long"},
                             "nobody_on_call": {"enum": SEV_CHOICES, "default": "warn",
                                                "title": "nobody on call"}},
                         "x-ttywall": {"order": 11, "advanced": True}},
        },
        "required": ["cloud_id", "email"],
    }
    widgets = {**{k: v for k, v in T.widgets().items() if k != "runs"}, "oncall": OnCallWidget}

    def __init__(self) -> None:
        self.now = time.time
        self._history: dict[str, list[int]] = {}
        self._not_before = 0.0
        self._last: tuple[Snapshot, float] | None = None
        self._teams: tuple[float, dict[str, str]] | None = None
        self._schedules: tuple[float, dict[str, str]] | None = None  # lower-case name -> id
        self._oncalls: dict[str, tuple[float, int, list[str]]] = {}  # schedule id -> (read at, count, names)
        self._denied = ""  # why the schedule list was refused (403 or not offered); empty: it was read
        self._teams_denied = False  # the team list was refused (403) or is not offered (400/404)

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
        names = [str(x).strip() for x in options.get("schedules") or [] if str(x).strip()]
        if len({n.lower() for n in names}) != len(names):
            return ["schedules"], "a schedule is listed twice"
        if len({slug(n) for n in names}) != len(names):  # "Net Ops" and "net-ops" would share one item key
            return ["schedules"], "two schedule names differ only in punctuation or spaces"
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

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None,
                   soft: tuple[int, ...] = (400,)) -> tuple[int, Any]:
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
            if r.status in soft:  # e.g. 403 on the team or schedule list: that part only, not the whole source
                return r.status, None
            if r.status in (401, 403):
                raise AuthError(f"Jira Service Management rejected the credentials (HTTP {r.status})")
            if r.status == 429:
                ra = r.headers.get("retry-after", "")
                wait = float(ra) if ra.isdigit() else 60.0
                self._not_before = self.now() + min(3600.0, max(5.0, wait))
                raise RateLimited(self._not_before)
            if r.status != 200:
                raise ConnectionError(f"Jira Service Management answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Jira Service Management answer")
        try:
            return 200, json.loads(raw)
        except ValueError:
            raise ValueError("Jira Service Management answered non-JSON") from None

    def _alert(self, raw: Any, show: str, teams: Mapping[str, str] | None = None) -> T.Ticket | None:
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
        group = ""
        if teams:  # the first team that is in the team list (a team name, never a person)
            for t in raw.get("teams") or []:
                if isinstance(t, dict) and str(t.get("id") or "") in teams:
                    group = teams[str(t["id"])]
                    break
        return T.Ticket(tiny, "alert", f"p{m.group(1)}" if m else "", acked, group, created.timestamp(), title)

    async def _lookup(self, ctx: Context, path: str, cache: tuple[float, dict[str, str]] | None,
                      by_name: bool) -> tuple[float, dict[str, str]]:
        """The team list (id -> name) or the schedule list (lower-case name -> id), kept for ten minutes."""
        now = self.now()
        if cache is not None and now - cache[0] < LOOKUP_TTL:
            return cache
        status, body = await self._get(ctx, path, soft=(400, 403, 404))
        if status != 200:  # 403: the account may view alerts but not this list; 400/404: the list is not offered.
            # Either way only that part degrades: the alerts stay (the paths are still to be verified, VERIFY)
            raise PermissionError("no permission" if status == 403 else f"not available (HTTP {status})")
        rows = body.get("values", body.get("data")) if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ValueError(f"unexpected answer from Jira Service Management ({path})")
        out: dict[str, str] = {}
        for r in rows[:500]:
            if isinstance(r, dict) and r.get("id") and r.get("name"):
                i, n = str(r["id"]), T.clean(r["name"], 80)
                if by_name:
                    out[n.lower()] = i
                else:
                    out[i] = n
        return now, out

    async def _oncall(self, ctx: Context, names: list[str], show_names: bool, sev: Severity) -> tuple[list[Item], dict[str, Any]]:
        items: list[Item] = []
        facts: dict[str, Any] = {}
        try:
            fresh = await self._lookup(ctx, "/v1/schedules", self._schedules, True)
            if fresh is not self._schedules:
                self._denied = ""
            self._schedules = fresh
        except PermissionError as e:
            self._schedules = (self.now(), {})  # asked again after LOOKUP_TTL, not on every poll
            self._denied = str(e)
        if self._denied:
            what = "no permission to read schedules" if self._denied == "no permission" else \
                f"schedule list {self._denied}"
            for name in names:
                items.append(Item(f"oncall/{slug(name)}", name, Severity.UNKNOWN, what,
                                  labels={"kind": "oncall", "error": self._denied}))
            return items, facts
        seen: set[str] = set()
        for name in names:
            key = slug(name)
            sid = self._schedules[1].get(name.strip().lower())
            if not sid or not re.match(r"^[A-Za-z0-9-]{1,64}$", sid):
                items.append(Item(f"oncall/{key}", name, Severity.UNKNOWN, "schedule not found",
                                  labels={"kind": "oncall", "error": "not found"}))
                continue
            cached = self._oncalls.get(sid)
            if cached is not None and self.now() - cached[0] < ONCALL_TTL:
                _, n, who = cached
            else:
                status, body = await self._get(ctx, f"/v1/schedules/{sid}/on-calls", {"flat": "true"},
                                               soft=(403, 404))
                if status == 403:  # remembered like an answer (count -1): asked again after ONCALL_TTL
                    n, who = -1, []
                    self._oncalls[sid] = (self.now(), n, who)
                elif status == 404:  # removed since the schedule list was read: read the list again next time
                    self._schedules = (0.0, self._schedules[1])
                    self._oncalls.pop(sid, None)
                    items.append(Item(f"oncall/{key}", name, Severity.UNKNOWN, "schedule not found",
                                      labels={"kind": "oncall", "error": "not found"}))
                    continue
                else:
                    data = body.get("data", body) if isinstance(body, dict) else None
                    rec = data.get("onCallRecipients") if isinstance(data, dict) else None
                    if not isinstance(rec, list):
                        raise ValueError("unexpected answer from Jira Service Management (on-calls)")
                    n = len(rec)
                    who = [T.clean(r, 60) for r in rec if isinstance(r, str)][:MAX_ONCALL_NAMES]
                    self._oncalls[sid] = (self.now(), n, who)
            seen.add(sid)
            if n < 0:
                items.append(Item(f"oncall/{key}", name, Severity.UNKNOWN, "no permission to read this schedule",
                                  labels={"kind": "oncall", "error": "no permission"}))
                continue
            labels = {"kind": "oncall", "count": str(n)}
            if show_names and who:
                labels["names"] = ", ".join(who)
            detail = (labels.get("names") or f"{n} on call") if n else "nobody on call"
            items.append(Item(f"oncall/{key}", name, Severity.OK if n else sev, detail[:80], labels=labels))
            facts[f"oncall_{key}_count"] = n
        self._oncalls = {k: v for k, v in self._oncalls.items() if k in seen}  # schedules no longer listed
        return items, facts

    async def _queue(self, ctx: Context, q: T.Queue, o: T.Options, teams: Mapping[str, str] | None = None) -> tuple[T.QueueResult, bool]:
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
        alerts = [a for a in (self._alert(v, show, teams) for v in values) if a is not None]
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
        teams: Mapping[str, str] | None = None
        if ctx.config.get("group_by_team"):
            try:
                fresh = await self._lookup(ctx, "/v1/teams", self._teams, False)
                if fresh is not self._teams:
                    self._teams_denied = False
                self._teams = fresh
            except PermissionError:
                self._teams = (now, {})  # no group, asked again after LOOKUP_TTL
                self._teams_denied = True
            if self._teams_denied:
                facts["teams_denied"] = 1
            teams = self._teams[1]
        for q in queues:
            res, capped = await self._queue(ctx, q, o, teams)
            results.append(res)
            qi, qf = T.queue_result(res, now, o, taken)
            items += qi
            facts.update(qf)
            if capped and not res.error:
                facts[f"{q.name}_capped"] = 1
        T.totals(results, facts)
        T.record_history(self._history, results, facts)
        names = [str(x).strip() for x in ctx.config.get("schedules") or [] if str(x).strip()]
        if names:
            osev = {"ok": Severity.OK, "info": Severity.INFO, "warn": Severity.WARN, "crit": Severity.CRIT}[
                (ctx.config.get("severity") or {}).get("nobody_on_call", "warn")]
            oi, of = await self._oncall(ctx, names, bool(ctx.config.get("oncall_names")), osev)
            items += oi
            facts.update(of)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        status, body = await self._get(ctx, "/v1/alerts", {"query": "status: open", "size": "1"})
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("values"), list):
            raise ValueError("unexpected answer from Jira Service Management (alerts)")
        return "connected; Jira Service Management Operations, credentials accepted"
