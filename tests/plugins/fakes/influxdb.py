"""A fake InfluxDB (1.x /query, 2.x /api/v2/query, 3.x /api/v3/query_*) with synthetic points. It records every request
and counts anything but the reads the plugin may use as a violation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from aiohttp import web


def iso(t: float, z: bool = True) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ("Z" if z else "")


class FakeInflux:
    def __init__(self, token: str = "") -> None:
        self.token = token
        self.data: dict[str, list[list[tuple[float, Any]]]] = {}  # query -> series -> points
        self.rejected: set[str] = set()
        self.requests: list[tuple[str, str, str]] = []  # method, path, query
        self.violations: list[str] = []
        self.auth: str = ""
        self.raw: str | None = None
        self.status: int | None = None

    def set(self, query: str, *series: list[tuple[float, Any]]) -> None:
        self.data[query] = list(series)

    async def start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        await self.runner.cleanup()

    async def handle(self, request: web.Request) -> web.Response:
        path, method = request.path, request.method
        if path == "/api/v2/query" and method == "POST":
            query = (await request.json())["query"]
        elif path in ("/query", "/api/v3/query_sql", "/api/v3/query_influxql") and method == "GET":
            query = request.query.get("q", "")
        else:
            self.violations.append(f"{method} {path}")
            return web.Response(status=405)
        self.requests.append((method, path, query))
        self.auth = request.headers.get("Authorization", "")
        if self.token and not self.auth.endswith(self.token):
            return web.Response(status=401)
        if self.status:
            return web.Response(status=self.status)
        if query in self.rejected:
            return web.Response(status=400, text="error parsing query: marker-server-text")
        if self.raw is not None:
            return web.Response(text=self.raw)
        series = self.data.get(query, [])
        if path == "/query":
            out = [{"name": "m", "columns": ["time", "value"], "values": [[int(t * 1000), v] for t, v in s]}
                   for s in series]
            return web.json_response({"results": [{"statement_id": 0, **({"series": out} if out else {})}]})
        if path == "/api/v2/query":
            blocks = []
            for n, s in enumerate(series):
                rows = "".join(f",_result,{n},{iso(t)},{'' if v is None else v}\r\n" for t, v in s)
                blocks.append(",result,table,_time,_value\r\n" + rows)
            return web.Response(text="\r\n".join(blocks) + "\r\n", content_type="text/csv")
        return web.json_response([{"time": iso(t, z=False), "value": v} for s in series for t, v in s])
