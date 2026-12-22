"""influxdb plugin: time series from InfluxDB 1.x (InfluxQL), 2.x (Flux) and 3.x (SQL or InfluxQL) for the ``graph``
widget, with the newest value of each as a fact and a row (docs/plugins/influxdb.md, #319).

Polling only; read-only. Every query passes ``_influxguard`` when it is saved and again before it is sent. 1.x and 3.x
are asked with GET; 2.x has no GET query API, so Flux goes as ``POST /api/v2/query`` (which only runs the script).
"""

from __future__ import annotations

import csv
import io
import json
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, GraphWidget, Item, Plugin, Series, Snapshot
from ttywall.plugins._common import ProblemsWidget, read_capped
from ttywall.plugins._influxguard import Refused, check
from ttywall.plugins._series import LINE_PATTERN, MAX_GRAPHS, emit, error_item, parse_graphs
from ttywall.plugins.promql import KpiWidget, MetersWidget, TableWidget, TilesWidget

MAX_BODY = 4 * 1024 * 1024
MIN_INTERVAL = 10.0


class _Rejected(Exception):
    """This query only is wrong (a syntax error, several series): the others still count."""


def language(config: Mapping[str, Any]) -> str:
    version = str(config.get("version", "2"))
    if version == "3":
        return str(config.get("language", "sql"))
    return "flux" if version == "2" else "influxql"


def _time(text: str) -> float:
    d = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _number(v: Any) -> float | None:
    if isinstance(v, bool) or v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise _Rejected("the values are not numbers") from None
    return f if math.isfinite(f) else None


def _points(pairs: list[tuple[float, Any]]) -> list[tuple[float, float]]:
    if len({t for t, _v in pairs}) != len(pairs):
        raise _Rejected("several values per time, filter or group() to one series")
    return [(t, f) for t, f in ((t, _number(v)) for t, v in pairs) if f is not None]


def parse_v1(body: Any) -> list[tuple[float, float]]:
    """The answer of ``GET /query?epoch=ms``."""
    result = body["results"][0]
    if result.get("error"):
        raise _Rejected("query rejected")
    series = result.get("series") or []
    if len(series) > 1:
        raise _Rejected(f"{len(series)} series, filter or aggregate to one")
    if not series:
        return []
    cols = series[0]["columns"]
    if len(cols) != 2 or cols[0] != "time":
        raise _Rejected("select exactly one value column")
    return _points([(float(row[0]) / 1000.0, row[1]) for row in series[0]["values"]])


def parse_v2(text: str) -> list[tuple[float, float]]:
    """The annotation-free CSV of ``POST /api/v2/query``: tables separated by blank lines, each with a header."""
    header: list[str] | None = None
    tables: set[tuple[str, str]] = set()
    pairs: list[tuple[float, Any]] = []
    for row in csv.reader(io.StringIO(text)):
        if not row:
            header = None
            continue
        if header is None:
            header = row
            continue
        rec = dict(zip(header, row))
        if "error" in rec:
            raise _Rejected("query rejected")
        if "_time" not in rec or "_value" not in rec:
            raise _Rejected("the result needs the columns _time and _value")
        tables.add((rec.get("result", ""), rec.get("table", "")))
        pairs.append((_time(rec["_time"]), rec["_value"]))
    if len(tables) > 1:
        raise _Rejected(f"{len(tables)} tables, filter or group() to one series")
    return _points(pairs)


def parse_v3(body: Any) -> list[tuple[float, float]]:
    """The JSON rows of ``GET /api/v3/query_sql`` and ``query_influxql``: a ``time`` column and ``value`` (or the only
    other numeric column)."""
    if not isinstance(body, list):
        raise ValueError("not a list")
    if not body:
        return []
    names = {k for row in body for k in row if k not in ("time", "iox::measurement")}
    if "value" in names:
        col = "value"
    else:
        numeric = sorted(k for k in names
                         if any(isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool) for r in body))
        if len(numeric) != 1:
            raise _Rejected("select a time column and one numeric column named value")
        col = numeric[0]
    if any("time" not in row for row in body):
        raise _Rejected("the result needs a time column")
    return _points([(_time(row["time"]), row.get(col)) for row in body])


class InfluxdbPlugin(Plugin):
    api = 1
    name = "influxdb"
    title = "InfluxDB"
    category = "monitoring"
    summary = "Time-series graphs and values from InfluxDB 1.x, 2.x and 3.x."
    keywords = ("influx", "flux", "influxql", "telegraf", "metrics")
    default_interval = 60.0
    secrets = {"token": "API token with read access (2.x and 3.x)",
               "password": "Password of the read-only user (1.x, when a username is set)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url", "graphs"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "URL",
                    "description": "Base URL of InfluxDB, e.g. http://influxdb.example.net:8086",
                    "x-ttywall": {"order": 1}},
            "version": {"type": "string", "enum": ["1", "2", "3"], "default": "2", "title": "Version",
                        "description": "1: InfluxQL, 2: Flux, 3: SQL or InfluxQL", "x-ttywall": {"order": 2}},
            "database": {"type": "string", "title": "Database", "description": "1.x and 3.x",
                         "x-ttywall": {"order": 3}},
            "org": {"type": "string", "title": "Organization", "description": "2.x", "x-ttywall": {"order": 4}},
            "username": {"type": "string", "title": "Username",
                         "description": "1.x with authentication (the password is the secret)",
                         "x-ttywall": {"order": 5}},
            "language": {"type": "string", "enum": ["sql", "influxql"], "default": "sql", "title": "3.x query language",
                         "x-ttywall": {"order": 6}},
            "graphs": {"type": "array", "minItems": 1, "maxItems": MAX_GRAPHS,
                       "items": {"type": "string", "pattern": LINE_PATTERN},
                       "title": "Graphs",
                       "description": "One per line: name | options | query. Each query gives one series with its own "
                                      "time range; only reading statements are accepted. Options: title unit scale "
                                      "warn crit dir=above|below empty=ok|info|warn|crit",
                       "x-ttywall": {"order": 7}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *,
                     interval: float | None = None) -> tuple[list[str | int], str] | None:
        version = str(options.get("version", "2"))
        need = "org" if version == "2" else "database"
        if not options.get(need):
            return [need], "required"
        try:
            graphs = parse_graphs(options.get("graphs"))
        except ValueError:
            return ["graphs"], "line"
        for i, g in enumerate(graphs):
            try:
                check(g["query"], language(options))
            except Refused:
                return ["graphs", i], "read-only queries only"
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "at least 10 s"
        return None

    async def _query(self, ctx: Context, query: str) -> list[tuple[float, float]]:
        cfg = ctx.config
        lang, version = language(cfg), str(cfg.get("version", "2"))
        try:
            check(query, lang)  # again at run: the settings file can be written without the save check
        except Refused as e:
            raise _Rejected(f"refused: {e}") from None
        base = str(cfg["url"]).rstrip("/")
        headers: dict[str, str] = {}
        kwargs: dict[str, Any] = {}
        method = "GET"
        if version == "1":
            url = f"{base}/query"
            kwargs["params"] = {"db": str(cfg.get("database", "")), "q": query, "epoch": "ms"}
            if cfg.get("username"):
                import aiohttp

                headers["Authorization"] = aiohttp.encode_basic_auth(str(cfg["username"]),
                                                                     ctx.secret("password", required=True) or "")
        elif version == "2":
            method, url = "POST", f"{base}/api/v2/query"
            headers["Authorization"] = f"Token {ctx.secret('token', required=True)}"
            headers["Accept"] = "application/csv"
            kwargs["params"] = {"org": str(cfg.get("org", ""))}
            kwargs["json"] = {"query": query, "type": "flux",
                              "dialect": {"header": True, "delimiter": ",", "annotations": []}}
        else:
            url = f"{base}/api/v3/query_{'sql' if lang == 'sql' else 'influxql'}"
            token = ctx.secret("token")
            if token:
                headers["Authorization"] = f"Bearer {token}"
            kwargs["params"] = {"db": str(cfg.get("database", "")), "q": query, "format": "json"}
        async with ctx.http().request(method, url, headers=headers, allow_redirects=False, **kwargs) as r:
            if r.status in (401, 403):
                raise AuthError(f"InfluxDB rejected the credentials (HTTP {r.status})")
            if r.status in (400, 422):
                raise _Rejected("query rejected")
            if r.status != 200:
                raise ConnectionError(f"InfluxDB answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the answer")
        try:
            if version == "2":
                return parse_v2(raw.decode("utf-8"))
            return (parse_v1 if version == "1" else parse_v3)(json.loads(raw))
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, csv.Error) as e:
            raise ValueError(f"unexpected answer from InfluxDB ({type(e).__name__})") from None

    async def poll(self, ctx: Context) -> Snapshot:
        graphs = parse_graphs(ctx.config["graphs"])
        items: list[Item] = []
        facts: dict[str, Any] = {}
        series: list[Series] = []
        errors = 0
        for g in graphs:
            try:
                points = await self._query(ctx, g["query"])
            except _Rejected as e:
                errors += 1
                items.append(error_item(g, str(e)))
                continue
            emit(g, points, items, facts, series, always_item=True, now=self._now())
        facts["queries"] = len(graphs)
        facts["queries_failed"] = errors
        return Snapshot(items=tuple(items), facts=facts, series=tuple(series))

    async def test(self, ctx: Context) -> str:
        graphs = parse_graphs(ctx.config["graphs"])
        counts = []
        for g in graphs:
            try:
                counts.append(f"{g['name']}: {len(await self._query(ctx, g['query']))} points")
            except _Rejected as e:
                raise ValueError(f"{g['name']}: {e}") from None
        return "connected; " + ", ".join(counts)


InfluxdbPlugin.widgets = {"graph": GraphWidget, "table": TableWidget, "meters": MetersWidget, "tiles": TilesWidget,
                          "kpi": KpiWidget, "problems": ProblemsWidget}
