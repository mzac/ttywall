"""A fake Grafana Loki (instant queries, query_range tails, ruler alerts). Synthetic data; only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeLoki(FakeBase):
    def __init__(self, token: str = "synthetic-loki-token-0001", tenant: str | None = None) -> None:
        super().__init__()
        self.token = token
        self.tenant = tenant
        self.results: dict[str, Any] = {}  # query -> list of (metric dict, value) | ("scalar", value)
        self.streams: dict[str, list[tuple[dict[str, str], list[tuple[int, str]]]]] = {}  # selector -> streams
        self.rejected: set[str] = set()  # queries answered 400 with plain text, like Loki
        self.alerts: list[dict[str, Any]] = []
        self.raw: str | None = None
        self.status_override: int | None = None
        self.headers_seen: list[dict[str, str]] = []

    def set(self, query: str, *series: tuple[dict[str, str], Any]) -> None:
        self.results[query] = list(series)

    def tail(self, selector: str, *streams: tuple[dict[str, str], list[tuple[int, str]]]) -> None:
        self.streams[selector] = list(streams)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.headers_seen.append(dict(request.headers))
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401, text="unauthorized")
        if self.tenant is not None and request.headers.get("X-Scope-OrgID") != self.tenant:
            return web.Response(status=401, text="no org id")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        q = request.query.get("query", "")
        if request.path == "/prometheus/api/v1/alerts":
            return web.json_response({"status": "success", "data": {"alerts": self.alerts}})
        if q in self.rejected:
            return web.Response(status=400, text="parse error at line 1, col 1: syntax error")
        if request.path == "/loki/api/v1/query" and q in self.streams:  # a log selector asked as an instant query
            return web.json_response({"status": "success", "data": {"resultType": "streams", "result": []}})
        if request.path == "/loki/api/v1/query":
            res = self.results.get(q, [])
            if res and res[0][0] == "scalar":
                return web.json_response({"status": "success", "data": {"resultType": "scalar", "result": [1.8e9, str(res[0][1])]}})
            return web.json_response({"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": m, "value": [1.8e9, str(v)]} for m, v in res]}})
        if request.path == "/loki/api/v1/query_range":
            if request.query.get("direction") != "backward" or not request.query.get("limit"):
                return web.Response(status=400, text="bad params")
            return web.json_response({"status": "success", "data": {"resultType": "streams", "result": [
                {"stream": m, "values": [[str(ts), line] for ts, line in vals]}
                for m, vals in self.streams.get(q, [])]}})
        return web.Response(status=404, text="not found")
