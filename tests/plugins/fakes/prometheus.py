"""A fake Prometheus / VictoriaMetrics query API (/api/v1/query, /api/v1/query_range). Synthetic data; only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakePrometheus(FakeBase):
    def __init__(self, token: str = "synthetic-prom-token-0001") -> None:
        super().__init__()
        self.token = token
        self.results: dict[str, Any] = {}  # query -> list of (metric dict, value) | ("scalar", value)
        self.rejected: set[str] = set()  # queries answered 400 bad_data
        self.raw: str | None = None
        self.status_override: int | None = None
        self.matrices: dict[str, list[list[tuple[float, Any]]]] = {}  # range query -> series of (time, value)
        self.ranges: list[dict[str, str]] = []  # the parameters of each range request

    def set_range(self, query: str, *series: list[tuple[float, Any]]) -> None:
        self.matrices[query] = list(series)

    def set(self, query: str, *series: tuple[dict[str, str], Any]) -> None:
        self.results[query] = list(series)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"status": "error", "error": "unauthorized"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path not in ("/api/v1/query", "/api/v1/query_range"):
            return web.json_response({"status": "error"}, status=404)
        q = request.query.get("query", "")
        if q in self.rejected:
            return web.json_response({"status": "error", "errorType": "bad_data", "error": "parse error"}, status=400)
        if request.path.endswith("_range"):
            self.ranges.append(dict(request.query))
            return web.json_response({"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"i": str(n)}, "values": [[t, str(v)] for t, v in s]}
                for n, s in enumerate(self.matrices.get(q, []))]}})
        res = self.results.get(q, [])
        if res and res[0][0] == "scalar":
            return web.json_response({"status": "success", "data": {"resultType": "scalar", "result": [1.8e9, str(res[0][1])]}})
        return web.json_response({"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": m, "value": [1.8e9, str(v)]} for m, v in res]}})
