"""A fake wspr.live database interface (synthetic callsigns and grid squares). One ``GET /?query=SELECT ...`` only."""

from __future__ import annotations

import json

from aiohttp import web

from tests.plugins.fakes.base import FakeBase
from tests.plugins.harness import T0

ME = "N0CALL"


def row(tx: str, rx: str, *, ago: int, hz: int, tx_grid: str = "JJ00aa", rx_grid: str = "JJ00aa",
        snr: int = -12) -> list:
    return [int(T0) - ago, tx, tx_grid, rx, rx_grid, hz, snr]


def document(*rows: list) -> str:
    return json.dumps({"meta": [], "data": list(rows), "rows": len(rows)})


BODY = document(
    row(ME, "X1TEST", ago=60, hz=14_097_100, rx_grid="JJ55aa", snr=-8),
    row(ME, "X1TEST", ago=600, hz=14_097_100, rx_grid="JJ55aa", snr=-3),  # older, same band
    row(ME, "X2TEST", ago=120, hz=7_040_100, rx_grid="KK00aa", snr=-21),
    row(ME + "/P", "X3TEST", ago=300, hz=14_097_000, rx_grid=""),
    row("X4TEST", ME, ago=30, hz=14_097_050, tx_grid="IJ99aa", snr=3),
)


class FakeWsprLive(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.body = BODY
        self.status = 200
        self.queries: list[str] = []

    def count(self) -> int:
        return len(self.queries)

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path == "/"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        query = request.query.get("query", "")
        if request.path != "/" or list(request.query) != ["query"] or not query.startswith("SELECT "):
            self.violations.append((request.method, request.path_qs))
            return web.Response(status=400)
        self.queries.append(query)
        if self.status != 200:
            return web.Response(status=self.status, text=f"error in {query}")
        return web.Response(text=self.body, content_type="application/json")
