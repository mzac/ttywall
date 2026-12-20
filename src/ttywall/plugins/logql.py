"""logql plugin: counts, a log line tail and ruler alerts from Grafana Loki (docs/plugins/logql.md).

Polling only; read-only, GET only: ``/loki/api/v1/query`` (instant metric queries), ``/loki/api/v1/query_range`` (the last
lines of a selector, newest first), and the ruler's ``/prometheus/api/v1/alerts``. Log lines are untrusted text and live
in memory only (they are items of the snapshot; nothing is written to disk).
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, Snapshot, SizeHints, SourceView
from ttywall.plugin_api import TermProfile
from ttywall.plugins._common import (C_DIM, C_GREY, C_RED, C_WHITE, C_YELLOW, ProblemsWidget, notice, parse_options,
                                     read_capped)
from ttywall.plugins.promql import (KpiWidget, MetersWidget, PromqlPlugin, TableWidget, TilesWidget, parse_queries)

NAME_RE = r"^[a-z][a-z0-9_]{0,39}$"
MAX_BODY = 8 * 1024 * 1024
LINE_MAX = 400
TAIL_OPTIONS: dict[str, Any] = {"title": str, "lines": int, "since": int, "label": str}
SEVERITY_LABELS = {"critical": Severity.CRIT, "crit": Severity.CRIT, "warning": Severity.WARN, "warn": Severity.WARN,
                   "info": Severity.INFO, "none": Severity.INFO}


def parse_tails(lines: Any) -> list[dict[str, Any]]:
    """``name | key=value ... | {selector}`` per line (the selector is the rest of the line)."""
    out: list[dict[str, Any]] = []
    for n, line in enumerate(lines or [], 1):
        where = f"tails line {n}"
        parts = str(line).split("|", 2)
        if len(parts) != 3 or not parts[2].strip():
            raise ValueError(f"{where}: expected 'name | options | selector'")
        name = parts[0].strip()
        if not re.match(NAME_RE, name):
            raise ValueError(f"{where}: the name must be lowercase letters, digits and _")
        if any(t["name"] == name for t in out):
            raise ValueError(f"{where}: name {name!r} is used twice")
        o = parse_options(parts[1], TAIL_OPTIONS, where)
        t = {"name": name, "selector": parts[2].strip(), "title": o.get("title"), "lines": o.get("lines", 10),
             "since": o.get("since", 60), "label": o.get("label")}
        if not 1 <= t["lines"] <= 50:
            raise ValueError(f"{where}: lines must be 1 to 50")
        if not 1 <= t["since"] <= 1440:
            raise ValueError(f"{where}: since must be 1 to 1440 minutes")
        out.append(t)
    return out


# ANSI escape sequences (CSI, OSC, other two-byte ESC sequences) are dropped whole, so a coloured log line
# does not show "[31m" leftovers
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])|\x9b[0-?]*[ -/]*[@-~]")


def clean(text: Any, limit: int = LINE_MAX) -> str:
    """Printable characters only, escape sequences dropped, whitespace collapsed, cut to ``limit`` (untrusted)."""
    text = ANSI_RE.sub("", str(text)[: limit * 4])
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


class LogqlPlugin(Plugin):
    api = 1
    name = "logql"
    title = "Loki (LogQL)"
    category = "monitoring"
    summary = "Counts, log lines and ruler alerts from Grafana Loki."
    keywords = ("loki", "logs", "logql", "grafana")
    default_interval = 30.0
    secrets = {"token": "Bearer token, when the endpoint needs one (optional)",
               "password": "Password for basic authentication, when a username is set (optional)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "URL",
                    "description": "Base URL of Loki (or its gateway), e.g. http://loki.example.net:3100",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "Username",
                         "description": "For basic authentication (the password is the secret)",
                         "x-ttywall": {"order": 2}},
            "tenant": {"type": "string", "title": "Tenant (X-Scope-OrgID)",
                       "description": "Sent as the X-Scope-OrgID header, for a multi-tenant Loki",
                       "x-ttywall": {"order": 3}},
            "queries": {"type": "array", "maxItems": 50,
                        "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                        "title": "Metric queries",
                        "description": "One per line: name | options | LogQL metric query, e.g. "
                                       "errors | title=Errors warn=5 crit=20 rows=app | sum by (app) "
                                       "(count_over_time({level=\"error\"}[5m])). Options: title unit warn crit "
                                       "dir=above|below rows group min max empty=ok|info|warn|crit limit",
                        "x-ttywall": {"order": 4}},
            "tails": {"type": "array", "maxItems": 10,
                      "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                      "title": "Log tails",
                      "description": "One per line: name | options | selector, e.g. "
                                     "app | lines=8 label=app | {namespace=\"prod\"} |= \"error\". Options: title, "
                                     "lines (1-50, default 10), since (minutes, default 60), label (stream label shown "
                                     "before each line)",
                      "x-ttywall": {"order": 5}},
            "alerts": {"type": "boolean", "default": False, "title": "Ruler alerts",
                       "description": "Also read the alerts of Loki's ruler (firing and pending)",
                       "x-ttywall": {"order": 6}},
            "alerts_path": {"type": "string", "default": "/prometheus/api/v1/alerts", "title": "Ruler alerts path",
                            "description": "Path of the ruler's alerts API (it depends on the ruler's prefix)",
                            "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None,
                   ok: tuple[int, ...] = (200,)) -> tuple[int, Any]:
        base = str(ctx.config["url"]).rstrip("/")
        headers = {"Accept": "application/json"}
        if ctx.config.get("tenant"):
            headers["X-Scope-OrgID"] = str(ctx.config["tenant"])
        token = ctx.secret("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif ctx.config.get("username"):
            import aiohttp

            headers["Authorization"] = aiohttp.encode_basic_auth(str(ctx.config["username"]),
                                                                 ctx.secret("password", required=True) or "")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Loki rejected the credentials (HTTP {r.status})")
            if r.status not in ok:
                raise ConnectionError(f"Loki answered HTTP {r.status} for {path}")
            raw = await read_capped(r, MAX_BODY, "the answer")
            status = r.status
        try:
            return status, json.loads(raw)
        except ValueError:
            if status == 400:  # Loki answers a bad query as plain text
                return status, None
            raise ValueError(f"Loki answered non-JSON for {path}") from None

    async def poll(self, ctx: Context) -> Snapshot:
        queries = parse_queries(ctx.config["queries"]) if ctx.config.get("queries") else []
        tails = parse_tails(ctx.config.get("tails"))
        if not queries and not tails and not ctx.config.get("alerts"):
            raise ValueError("nothing to read: set queries, tails or alerts")
        names = [q["name"] for q in queries] + [t["name"] for t in tails]
        if len(set(names)) != len(names):
            raise ValueError("a query and a tail may not share a name")
        items: list[Item] = []
        facts: dict[str, Any] = {}
        errors = 0
        for q in queries:
            status, body = await self._get(ctx, "/loki/api/v1/query", {"query": str(q["query"]), "limit": "1"},
                                           ok=(200, 400, 422))
            if status != 200:
                errors += 1
                items.append(Item(f"q/{q['name']}/error", q.get("title") or q["name"], Severity.UNKNOWN, "query rejected",
                                  labels={"kind": "query", "query": q["name"], "error": "1"}))
                continue
            if not isinstance(body, dict) or body.get("status") != "success":
                raise ValueError("unexpected answer from Loki")
            if isinstance(body.get("data"), dict) and body["data"].get("resultType") == "streams":
                # a log selector, not a metric query: only this query is unknown (tails show log lines)
                errors += 1
                items.append(Item(f"q/{q['name']}/error", q.get("title") or q["name"], Severity.UNKNOWN,
                                  "not a metric query", labels={"kind": "query", "query": q["name"], "error": "1"}))
                continue
            try:
                PromqlPlugin._rows(q, body["data"], items, facts)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError) as e:
                raise ValueError(f"unexpected answer from Loki ({type(e).__name__})") from None
        if queries:
            facts["queries"] = len(queries)
            facts["queries_failed"] = errors
        for t in tails:
            await self._tail(ctx, t, items, facts)
        if ctx.config.get("alerts"):
            await self._alerts(ctx, items, facts)
        return Snapshot(items=tuple(items), facts=facts)

    async def _tail(self, ctx: Context, t: Mapping[str, Any], items: list[Item], facts: dict[str, Any]) -> None:
        now = self._now()
        params = {"query": str(t["selector"]), "limit": str(t["lines"]), "direction": "backward",
                  "start": str(int((now - int(t["since"]) * 60) * 1e9)), "end": str(int(now * 1e9))}
        status, body = await self._get(ctx, "/loki/api/v1/query_range", params, ok=(200, 400, 422))
        name = str(t["name"])
        if status != 200:
            items.append(Item(f"log/{name}/error", t.get("title") or name, Severity.UNKNOWN, "query rejected",
                              labels={"kind": "tail", "tail": name, "error": "1"}))
            return
        try:
            if body["status"] != "success" or body["data"]["resultType"] != "streams":
                raise ValueError("a log selector must answer streams")
            rows: list[tuple[int, str, str]] = []
            for s in body["data"]["result"]:
                stream = {str(k): str(v) for k, v in (s.get("stream") or {}).items()}
                tag = clean(stream.get(str(t["label"]), ""), 30) if t.get("label") else ""
                for ts, line in s["values"]:
                    rows.append((int(ts), tag, clean(line)))
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise ValueError(f"unexpected answer from Loki ({type(e).__name__})") from None
        rows.sort(key=lambda r: r[0], reverse=True)
        rows = rows[: int(t["lines"])][::-1]  # the newest N, oldest first
        for n, (ts, tag, line) in enumerate(rows):
            items.append(Item(f"log/{name}/{n:02d}", tag or name, Severity.OK, line,
                              labels={"kind": "log", "tail": name, "ts": str(ts // 10**9), "tag": tag}))
        facts[f"log_{name}"] = len(rows)

    async def _alerts(self, ctx: Context, items: list[Item], facts: dict[str, Any]) -> None:
        path = str(ctx.config.get("alerts_path") or "/prometheus/api/v1/alerts")
        _, body = await self._get(ctx, path)
        try:
            if not isinstance(body, dict) or body.get("status") != "success":
                raise ValueError("status is not success")
            rows = body["data"]["alerts"]
            firing = {"crit": 0, "warn": 0}
            seen: dict[str, int] = {}
            for a in rows:
                state = str(a.get("state", "firing"))
                if state not in ("firing", "pending"):
                    continue
                labels = {str(k): str(v) for k, v in (a.get("labels") or {}).items()}
                ann = {str(k): str(v) for k, v in (a.get("annotations") or {}).items()}
                name = clean(labels.get("alertname", "alert"), 60)
                sev = SEVERITY_LABELS.get(labels.get("severity", "").lower(), Severity.WARN)
                if state == "pending":
                    sev = Severity.INFO
                elif sev is Severity.CRIT:
                    firing["crit"] += 1
                elif sev is Severity.WARN:
                    firing["warn"] += 1
                ident = ",".join(f"{k}={labels[k]}" for k in sorted(labels) if k != "alertname")
                key = f"alert/{name}/{ident}"
                n = seen[key] = seen.get(key, 0) + 1
                items.append(Item(key + (f"#{n}" if n > 1 else ""), name, sev,
                                  clean(ann.get("summary") or ann.get("description") or state, 120),
                                  labels={"kind": "alert", "state": state}))
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise ValueError(f"unexpected answer from the ruler ({type(e).__name__})") from None
        facts["alerts_crit"] = firing["crit"]
        facts["alerts_warn"] = firing["warn"]

    async def test(self, ctx: Context) -> str:
        status, body = await self._get(ctx, "/loki/api/v1/query", {"query": "vector(1)", "limit": "1"})
        if not isinstance(body, dict) or body.get("status") != "success":
            raise ValueError("Loki did not answer a test query")
        return "connected"


class LinesWidget:
    """The latest log lines of a tail, oldest at the top. Options: ``tail`` (name; default all), ``max`` (lines)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.tail = str(o["tail"]) if o.get("tail") else None
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = [i for i in view.items if i.labels.get("kind") == "log"
                 and (not self.tail or i.labels.get("tail") == self.tail)]
        if not items:
            notice(canvas, view, "no log lines")
            return
        items.sort(key=lambda i: (i.labels.get("tail", ""), i.key))
        if self.max:
            items = items[-self.max:]
        items = items[-canvas.h:] if canvas.h > 0 else []  # the newest lines when the box is short
        for y, i in enumerate(items):
            tag = i.labels.get("tag", "")
            x = 0
            if tag:
                canvas.text_ellipsis(0, y, tag, min(len(tag), max(4, canvas.w // 4)), C_DIM)
                x = min(len(tag), max(4, canvas.w // 4)) + 1
            canvas.text_ellipsis(x, y, i.detail, max(0, canvas.w - x), C_WHITE)


class AlertsWidget:
    """Ruler alerts, worst first. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = sorted((i for i in view.items if i.labels.get("kind") == "alert"), key=lambda i: (-int(i.severity), i.title))
        if not items:
            notice(canvas, view, "no alerts" if view.items else "no data")
            return
        if self.max:
            items = items[: self.max]
        for y, i in enumerate(items[: canvas.h]):
            fg = C_RED if i.severity is Severity.CRIT else C_YELLOW if i.severity is Severity.WARN else C_GREY
            word = ("PEND" if i.labels.get("state") == "pending"
                    else {Severity.CRIT: "CRIT", Severity.WARN: "WARN"}.get(i.severity, "INFO"))
            canvas.text_ellipsis(0, y, word, 4, fg, bold=True)
            canvas.text_ellipsis(5, y, i.title, max(0, min(canvas.w - 5, 24)), C_WHITE)
            if canvas.w > 31:
                canvas.text_ellipsis(30, y, i.detail, canvas.w - 30, C_GREY)


LogqlPlugin.widgets = {"table": TableWidget, "meters": MetersWidget, "tiles": TilesWidget, "kpi": KpiWidget,
                       "lines": LinesWidget, "alerts": AlertsWidget, "problems": ProblemsWidget}
LinesWidget.size_hints = SizeHints((32, 4), (100, 12), None, "both")
AlertsWidget.size_hints = SizeHints((32, 4), (80, 10), None, "both")
