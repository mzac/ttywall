"""promql plugin: instant queries against Prometheus or VictoriaMetrics become rows, meters, tiles and KPI facts,
and range queries become time series for the ``graph`` widget (docs/plugins/promql.md). Polling only; read-only:
``GET /api/v1/query`` and ``GET /api/v1/query_range``.
"""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, GraphWidget, Item, Plugin, Series, Severity, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     Tile, draw_table, draw_tiles, fmt_num, meter_row, notice, read_capped, parse_options,
                                     threshold_severity)
from ttywall.plugins._series import LINE_PATTERN, MAX_GRAPHS, MAX_POINTS, emit, error_item, parse_graphs

SEV_CHOICES = ["ok", "info", "warn", "crit"]
NAME_RE = r"^[a-z][a-z0-9_]{0,39}$"
MAX_BODY = 8 * 1024 * 1024
FG = {Severity.OK: C_GREEN, Severity.INFO: C_GREY, Severity.WARN: C_YELLOW, Severity.CRIT: C_RED,
      Severity.UNKNOWN: C_GREY}


RESERVED = ("queries", "queries_failed")
FACT_SUFFIXES = ("_max", "_min", "_avg", "_count", "_truncated")
QUERY_OPTIONS: dict[str, Any] = {
    "title": str, "unit": str, "warn": float, "crit": float, "dir": ("above", "below"), "rows": list, "group": str,
    "min": float, "max": float, "empty": tuple(SEV_CHOICES), "limit": int}


def parse_queries(lines: Any) -> list[dict[str, Any]]:
    """``name | key=value ... | promql`` per line (the query is the rest of the line, so it may contain ``|``)."""
    out: list[dict[str, Any]] = []
    for n, line in enumerate(lines or [], 1):
        where = f"queries line {n}"
        parts = str(line).split("|", 2)
        if len(parts) != 3 or not parts[2].strip():
            raise ValueError(f"{where}: expected 'name | options | query'")
        name = parts[0].strip()
        if not re.match(NAME_RE, name):
            raise ValueError(f"{where}: the name must be lowercase letters, digits and _")
        if name in RESERVED:
            raise ValueError(f"{where}: the name {name!r} is reserved (facts use it)")
        o = parse_options(parts[1], QUERY_OPTIONS, where)
        if any(q["name"] == name for q in out):
            raise ValueError(f"{where}: name {name!r} is used twice")
        q: dict[str, Any] = {"name": name, "query": parts[2].strip(), "title": o.get("title"), "unit": o.get("unit"),
                             "warn": o.get("warn"), "crit": o.get("crit"), "direction": o.get("dir", "above"),
                             "row_label": o.get("rows"), "group_by": o.get("group"), "min": o.get("min"),
                             "max": o.get("max"), "on_empty": o.get("empty", "ok"), "max_series": o.get("limit", 100)}
        if not 1 <= q["max_series"] <= 500:
            raise ValueError(f"{where}: limit must be 1 to 500")
        out.append(q)
    if not out:
        raise ValueError("queries: at least one query is needed")
    names = {q["name"] for q in out}
    for q in out:
        for suf in FACT_SUFFIXES:
            if q["name"] + suf in names:
                raise ValueError(f"queries: the name {q['name'] + suf!r} is reserved (a fact of {q['name']!r})")
    return out


class PromqlPlugin(Plugin):
    api = 1
    name = "promql"
    title = "PromQL queries"
    category = "monitoring"
    summary = "Values and graphs from Prometheus queries."
    keywords = ('prometheus', 'metrics', 'query')
    default_interval = 30.0
    secrets = {"token": "Bearer token, when the endpoint needs one (optional)",
               "password": "Password for basic authentication, when a username is set (optional)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "URL",
                    "description": "Base URL of Prometheus or VictoriaMetrics, e.g. http://prometheus.example.net:9090",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "Username",
                         "description": "For basic authentication (the password is the secret)",
                         "x-ttywall": {"order": 2}},
            "queries": {"type": "array", "minItems": 1, "maxItems": 50,
                        "items": {"type": "string", "pattern": r"^\s*[a-z][a-z0-9_]{0,39}\s*\|[^|]*\|\s*\S"},
                        "title": "Queries",
                        "description": "One per line: name | options | PromQL. Options (all optional, space separated): "
                                       "title=\"CPU\" unit=% warn=70 crit=90 dir=above|below rows=instance,mountpoint "
                                       "group=instance min=0 max=100 empty=ok|info|warn|crit limit=100",
                        "x-ttywall": {"order": 3}},
            "graphs": {"type": "array", "maxItems": MAX_GRAPHS,
                       "items": {"type": "string", "pattern": LINE_PATTERN},
                       "title": "Graphs (range queries)",
                       "description": "One per line: name | options | PromQL, each giving exactly one series for the "
                                      "graph widget, e.g. wan.rx | unit=bit/s | rate(ifHCInOctets{ifName=\"eth0\"}[5m])*8. "
                                      "Options: title unit scale warn crit dir=above|below empty=ok|info|warn|crit",
                       "x-ttywall": {"order": 4}},
            "range_hours": {"type": "number", "minimum": 0.5, "maximum": 168, "default": 24, "title": "Graph range (hours)",
                            "x-ttywall": {"order": 5, "unit": "h"}},
            "step": {"type": "integer", "minimum": 10, "maximum": 3600, "default": 300, "title": "Graph step",
                     "description": "seconds between two points; range / step is at most 1999",
                     "x-ttywall": {"order": 6, "unit": "s"}},
            "graph_refresh": {"type": "integer", "minimum": 30, "maximum": 3600, "default": 60,
                              "title": "Graph refresh", "description": "seconds between two range queries",
                              "x-ttywall": {"order": 7, "unit": "s", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._graphs_at = -1e18
        self._graphs: tuple[list[Item], dict[str, Any], list[Series], int] = ([], {}, [], 0)

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        if not options.get("queries") and not options.get("graphs"):
            return ["queries"], "required"
        try:
            graphs = parse_graphs(options.get("graphs"))
        except ValueError:
            return ["graphs"], "line"
        names = {str(line).split("|", 1)[0].strip() for line in options.get("queries") or []}
        names |= {n + suffix for n in names for suffix in FACT_SUFFIXES}
        if any(g["name"] in names for g in graphs):
            return ["graphs"], "name also used by a query"
        if graphs and float(options.get("range_hours", 24)) * 3600 / int(options.get("step", 300)) >= MAX_POINTS:
            return ["step"], "range / step is at most 1999 points"
        return None

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str]) -> tuple[int, Any]:
        base = str(ctx.config["url"]).rstrip("/")
        headers = {"Accept": "application/json"}
        auth = None
        token = ctx.secret("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif ctx.config.get("username"):
            import aiohttp

            auth = aiohttp.BasicAuth(str(ctx.config["username"]), ctx.secret("password", required=True) or "")
        async with ctx.http().get(f"{base}{path}", params=params, headers=headers, auth=auth) as r:
            if r.status in (401, 403):
                raise AuthError(f"the endpoint rejected the credentials (HTTP {r.status})")
            if r.status not in (200, 400, 422):
                raise ConnectionError(f"the endpoint answered HTTP {r.status} for {path}")
            raw = await read_capped(r, MAX_BODY, "the answer")
            status = r.status
        try:
            return status, json.loads(raw)
        except ValueError:
            raise ValueError(f"the endpoint answered non-JSON for {path}") from None

    async def poll(self, ctx: Context) -> Snapshot:
        items: list[Item] = []
        facts: dict[str, Any] = {}
        errors = 0
        queries = parse_queries(ctx.config["queries"]) if ctx.config.get("queries") else []
        graphs = parse_graphs(ctx.config.get("graphs"))
        if not queries and not graphs:
            raise ValueError("nothing to read: set queries or graphs")
        for q in queries:
            status, body = await self._get(ctx, "/api/v1/query", {"query": str(q["query"])})
            if not isinstance(body, dict) or "status" not in body:
                raise ValueError("unexpected answer from the endpoint")
            if body["status"] != "success":
                if status in (400, 422):  # a bad query: only this one is unknown, the others still count
                    errors += 1
                    items.append(Item(f"q/{q['name']}/error", q.get("title") or q["name"], Severity.UNKNOWN,
                                      f"query rejected ({str(body.get('errorType') or 'error')[:30]})",
                                      labels={"kind": "query", "query": q["name"], "error": "1"}))
                    continue
                raise ValueError(f"the endpoint reported {str(body.get('errorType') or 'an error')[:40]}")
            try:
                self._rows(q, body["data"], items, facts)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError) as e:
                raise ValueError(f"unexpected answer from the endpoint ({type(e).__name__})") from None
        series: list[Series] = []
        if graphs:
            if self._now() - self._graphs_at >= float(ctx.config.get("graph_refresh", 60)) - 1e-9:
                self._graphs = await self._ranges(ctx, graphs)
                self._graphs_at = self._now()
            g_items, g_facts, series, g_errors = self._graphs
            items += g_items
            facts.update(g_facts)
            errors += g_errors
        facts["queries"] = len(queries) + len(graphs)
        facts["queries_failed"] = errors
        return Snapshot(items=tuple(items), facts=facts, series=tuple(series))

    async def _ranges(self, ctx: Context,
                      graphs: list[dict[str, Any]]) -> tuple[list[Item], dict[str, Any], list[Series], int]:
        """Each graph line as one range query: ``(items, facts, series, failed)``."""
        step = int(ctx.config.get("step", 300))
        end = int(self._now() // step) * step
        # whole steps, so the last point is at ``end`` whatever the range
        start = end - max(1, int(float(ctx.config.get("range_hours", 24)) * 3600 // step)) * step
        if (end - start) // step >= MAX_POINTS:
            raise ValueError("graphs: range / step is at most 1999 points")
        items: list[Item] = []
        facts: dict[str, Any] = {}
        series: list[Series] = []
        errors = 0
        for g in graphs:
            status, body = await self._get(ctx, "/api/v1/query_range",
                                           {"query": g["query"], "start": str(start), "end": str(end), "step": str(step)})
            if not isinstance(body, dict) or "status" not in body:
                raise ValueError("unexpected answer from the endpoint")
            if body["status"] != "success":
                if status not in (400, 422):
                    raise ValueError(f"the endpoint reported {str(body.get('errorType') or 'an error')[:40]}")
                errors += 1
                items.append(error_item(g, f"query rejected ({str(body.get('errorType') or 'error')[:30]})"))
                continue
            try:
                if body["data"]["resultType"] != "matrix":
                    raise ValueError("not a range result")
                result = body["data"]["result"]
                if len(result) > 1:
                    errors += 1
                    items.append(error_item(g, f"{len(result)} series, use sum() or a label filter"))
                    continue
                points = [(float(t), float(v)) for t, v in result[0]["values"]] if result else []
            except (KeyError, TypeError, ValueError, IndexError, AttributeError) as e:
                raise ValueError(f"unexpected answer from the endpoint ({type(e).__name__})") from None
            emit(g, points, items, facts, series, always_item=False, now=self._now())
        return items, facts, series, errors

    @staticmethod
    def _rows(q: Mapping[str, Any], data: Mapping[str, Any], items: list[Item], facts: dict[str, Any]) -> None:
        name, unit = str(q["name"]), str(q.get("unit") or "")
        kind = data["resultType"]
        if kind == "scalar":
            series = [({}, data["result"][1])]
        elif kind == "vector":
            series = [(dict(s["metric"]), s["value"][1]) for s in data["result"]]
        else:
            raise ValueError(f"result type {str(kind)[:20]} is not supported (use an instant vector)")
        if not series:
            sev = Severity.parse(q.get("on_empty", "ok"))
            items.append(Item(f"q/{name}/none", q.get("title") or name, sev, "no series",
                              labels={"kind": "query", "query": name, "empty": "1"}))
            facts[f"{name}_count"] = 0
            return
        warn, crit, direction = q.get("warn"), q.get("crit"), q.get("direction", "above")
        limit = int(q.get("max_series", 100))
        want = [str(x) for x in (q.get("row_label") or [])]
        rows: list[tuple[str, float, dict[str, str]]] = []
        for metric, raw in series:
            v = float(raw)  # "NaN", "+Inf" parse
            lab = {str(k): str(x) for k, x in metric.items() if k != "__name__"}
            parts = [lab[k] for k in want if k in lab] if want else [lab[k] for k in sorted(lab)]
            rows.append((" ".join(parts) or str(q.get("title") or name), v, lab))
        rows.sort(key=lambda r: r[0])
        seen: dict[str, int] = {}
        for rname, v, lab in rows[:limit]:
            n = seen[rname] = seen.get(rname, 0) + 1
            key = f"q/{name}/{rname}" + (f"#{n}" if n > 1 else "")
            finite = math.isfinite(v)
            if v != v:  # NaN (0/0, an idle rate): no value, like an empty result
                sev = Severity.parse(q.get("on_empty", "ok"))
            else:  # +Inf / -Inf compare with the thresholds (histogram_quantile beyond the last bucket)
                sev = threshold_severity(v, warn, crit, direction)
            labels = {"kind": "metric", "query": name, "row": rname, "unit": unit,
                      "value": repr(v) if finite else "nan"}
            for k in ("warn", "crit", "min", "max"):
                if q.get(k) is not None:
                    labels[k] = repr(float(q[k]))
            labels["dir"] = str(direction)
            if q.get("group_by") and lab.get(str(q["group_by"])):
                labels["group"] = lab[str(q["group_by"])]
            items.append(Item(key, rname, sev, fmt_num(v, unit) if v == v else "no value", labels=labels))
        finite_vals = [v for _, v, _ in rows if math.isfinite(v)]
        facts[f"{name}_count"] = len(rows)
        if len(rows) > limit:
            facts[f"{name}_truncated"] = len(rows) - limit
        if finite_vals:
            # the worst value: the highest, or the lowest when the thresholds are "below"
            facts[name] = finite_vals[0] if len(rows) == 1 else (min if direction == "below" else max)(finite_vals)
            facts[f"{name}_max"] = max(finite_vals)
            facts[f"{name}_min"] = min(finite_vals)
            if len(rows) > 1:
                facts[f"{name}_avg"] = sum(finite_vals) / len(finite_vals)

    async def test(self, ctx: Context) -> str:
        n = len(parse_queries(ctx.config["queries"])) if ctx.config.get("queries") else 0
        graphs = parse_graphs(ctx.config.get("graphs"))
        if graphs:
            _items, _facts, series, failed = await self._ranges(ctx, graphs)
            if failed:
                raise ValueError(f"{failed} of {len(graphs)} graph queries were rejected or gave more than one series")
        status, body = await self._get(ctx, "/api/v1/query", {"query": "1"})
        if status != 200 or not isinstance(body, dict) or body.get("status") != "success":
            raise ValueError("the endpoint did not answer a test query")
        more = f", {len(graphs)} graphs ({len(series)} with data)" if graphs else ""
        return f"connected; {n} queries configured{more}"


# ---- widgets -------------------------------------------------------------------------------------------------------


def _metrics(view: SourceView, query: str | None = None) -> list[Item]:
    return [i for i in view.items if i.labels.get("kind") in ("metric", "query")
            and (not query or i.labels.get("query") == query)]


def _val(i: Item) -> float | None:
    try:
        v = float(i.labels.get("value", "nan"))
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _fg(i: Item) -> int:
    return FG.get(i.severity, C_GREY)


def _scale(i: Item, siblings: list[Item]) -> tuple[float, float]:
    lo = float(i.labels["min"]) if "min" in i.labels else 0.0
    if "max" in i.labels:
        return lo, float(i.labels["max"])
    if i.labels.get("unit") == "%":
        return lo, 100.0
    marks = [float(i.labels[k]) for k in ("warn", "crit") if k in i.labels]
    if marks and i.labels.get("dir") != "below":
        return lo, max(marks) * 1.25
    vals = [v for v in map(_val, siblings) if v is not None]
    return lo, max(vals + [lo + 1e-9])


class TableWidget:
    """Rows of the queries (group rows when ``group_by`` is set). Options: ``query`` (one query), ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.query = str(o["query"]) if o.get("query") else None
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = _metrics(view, self.query)
        if not items:
            notice(canvas, view, "no data")
            return
        multi = len({i.labels.get("query") for i in items}) > 1
        items.sort(key=lambda i: (i.labels.get("query", ""), i.labels.get("group", ""), i.title))
        rows: list[tuple[Cell | str, ...]] = []
        last: tuple[str, str] | None = None
        for i in items:
            g = (i.labels.get("query", ""), i.labels.get("group", ""))
            if (multi or g[1]) and g != last:
                head = (g[1] and f"{g[0]}: {g[1]}" if multi else g[1]) or g[0]
                rows.append((Cell(f"{caps.glyphs.bullet} {head}", C_DIM, True), "", ""))
                last = g
            sev = {Severity.CRIT: "CRIT", Severity.WARN: "WARN", Severity.UNKNOWN: "UNKN"}.get(i.severity, "")
            rows.append((Cell(("  " if (multi or g[1]) else "") + i.title, C_WHITE), Cell(i.detail, _fg(i), i.severity >= Severity.WARN),
                         Cell(sev, _fg(i), True)))
        if self.max:
            rows = rows[: self.max]
        draw_table(canvas, (Column("NAME", 8, 9), Column("VALUE", 6, 10, "r"), Column("STATE", 4, 4)), rows)


class MetersWidget:
    """One meter row per series. Options: ``query`` (one query), ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.query = str(o["query"]) if o.get("query") else None
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = [i for i in _metrics(view, self.query) if i.labels.get("kind") == "metric"]
        if not items:
            notice(canvas, view, "no data")
            return
        items.sort(key=lambda i: (i.labels.get("query", ""), i.title))
        if self.max:
            items = items[: self.max]
        name_w = min(max(len(i.title) for i in items), max(6, canvas.w // 3))
        val_w = max(len(i.detail) for i in items)
        for y, i in enumerate(items[: canvas.h]):
            v = _val(i)
            if v is None:
                meter_row(canvas, y, i.title, 0.0, "no value", C_GREY, name_w, val_w)
                continue
            lo, hi = _scale(i, [s for s in items if s.labels.get("query") == i.labels.get("query")])
            meter_row(canvas, y, i.title, (v - lo) / (hi - lo) if hi > lo else 0.0, i.detail, _fg(i), name_w, val_w)
        if len(items) > canvas.h and canvas.h > 0:
            canvas.text_ellipsis(max(0, canvas.w - 8), canvas.h - 1, f"+{len(items) - canvas.h}", 8, C_DIM)


class TilesWidget:
    """KPI blocks, one per series (label, value coloured by threshold, query name). Options: ``query``, ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.query = str(o["query"]) if o.get("query") else None
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = _metrics(view, self.query)
        if not items:
            notice(canvas, view, "no data")
            return
        items.sort(key=lambda i: (i.labels.get("query", ""), i.title))
        if self.max:
            items = items[: self.max]
        draw_tiles(canvas, [Tile(i.title, i.detail, _fg(i), i.labels.get("query", "")) for i in items])


class KpiWidget:
    """One value, large: the first series of ``query`` (option, default: the first query)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.query = str(o["query"]) if o.get("query") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = [i for i in _metrics(view, self.query) if i.labels.get("kind") == "metric"]
        if not items:
            notice(canvas, view, "no data")
            return
        def badness(i: Item) -> tuple[int, float]:
            v = _val(i)
            v = 0.0 if v is None else v
            return int(i.severity), (-v if i.labels.get("dir") == "below" else v)

        i = max(items, key=badness) if len(items) > 1 else items[0]
        canvas.text_ellipsis(0, 0, i.labels.get("query", "") + (f"  {i.title}" if len(items) > 1 else ""), canvas.w, C_DIM)
        if canvas.h > 1:
            canvas.text_ellipsis(0, 1, i.detail, canvas.w, _fg(i), bold=True)
        if canvas.h > 2 and len(items) > 1:
            canvas.text_ellipsis(0, 2, f"{len(items)} series, worst shown", canvas.w, C_DIM)


PromqlPlugin.widgets = {"table": TableWidget, "meters": MetersWidget, "tiles": TilesWidget, "kpi": KpiWidget,
                        "problems": ProblemsWidget, "graph": GraphWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
TableWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
MetersWidget.size_hints = SizeHints((32, 6), (60, 10), None, "both")
TilesWidget.size_hints = SizeHints((24, 6), (60, 12), None, "both")
KpiWidget.size_hints = SizeHints((16, 3), (30, 6), (80, 12), "both")
