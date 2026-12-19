"""A fake UniFi gateway: classic /proxy/network/api/s/<site>/stat/* and the Integration API (fixtures/unifi.json).

Read-only enforcement: any non-GET request is a violation. ``max_inflight`` records the highest number of
requests that were being answered at once.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "unifi.json"


def synthetic_history(n: int = 289, end_ms: int = 1_700_000_000_000) -> list[dict[str, Any]]:
    """5-minute WAN history points (synthetic): a daily swell in download, small upload, a latency bump, some loss."""
    import math

    out = []
    for i in range(n):
        x = i / (n - 1)
        swell = 0.5 + 0.5 * math.sin(6.28 * x * 2 - 1.0)
        rx = (4 + 60 * swell ** 3 + (90 if i % 97 == 40 else 0)) * 1e6
        tx = (0.3 + 3 * swell ** 2) * 1e6
        out.append({"timestamp": end_ms - (n - 1 - i) * 300_000, "avg_rx_rate_bps": rx, "max_rx_rate_bps": rx * 1.6,
                    "avg_tx_rate_bps": tx, "max_tx_rate_bps": tx * 1.8,
                    "avg_latency_ms": 14 + 6 * swell + (25 if i % 120 == 60 else 0), "max_latency_ms": 20 + 10 * swell,
                    "avg_packet_loss_pct": 1.5 if i % 70 == 35 else 0.0})
    return out


class FakeUnifi(FakeBase):
    def __init__(self, key: str = "synthetic-unifi-key-0001", site: str = "default") -> None:
        super().__init__()
        self.key, self.site = key, site
        self.data: dict[str, Any] = json.loads(FIXTURE.read_text())
        self.status_override: int | None = None
        self.forbidden_paths: set[str] = set()  # path substrings answered 403 (a view-only key cannot read them)
        self.raw: str | None = None
        self.hits: dict[str, int] = {}
        self.page_cap = 10_000  # most rows the Integration API returns per page

    def health(self, sub: str) -> dict[str, Any]:
        return next(w for w in self.data["health"] if w["subsystem"] == sub)

    def device(self, name: str, which: str = "devices") -> dict[str, Any]:
        return next(d for d in self.data[which] if d["name"] == name)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-API-KEY") != self.key:
            return web.json_response({"code": "UNAUTHORIZED"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        path = request.path
        if any(f in path for f in self.forbidden_paths):
            return web.json_response({"code": "FORBIDDEN"}, status=403)
        for tail in ("stat/health", "stat/device", "stat/sta", "sites", "aggregated-dashboard"):
            if path.endswith(tail):
                self.hits[tail] = self.hits.get(tail, 0) + 1
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        d = self.data
        if path == f"/proxy/network/v2/api/site/{self.site}/aggregated-dashboard":
            self.history_query = dict(request.query)
            return web.json_response({"wan_activity": {"total_activity": {"history": synthetic_history()}}})
        p = f"/proxy/network/api/s/{self.site}/stat/"
        if path == p + "health":
            return web.json_response({"meta": {"rc": "ok"}, "data": copy.deepcopy(d["health"])})
        if path == p + "device":
            return web.json_response({"meta": {"rc": "ok"}, "data": copy.deepcopy(d["devices"])})
        if path == p + "sta":
            return web.json_response({"meta": {"rc": "ok"}, "data": copy.deepcopy(d["sta"])})
        i = "/proxy/network/integration/v1"
        sid = d["sites"][0]["id"]
        if path == i + "/sites":
            return web.json_response({"data": d["sites"], "totalCount": len(d["sites"]), "limit": 200, "offset": 0})
        q = request.query
        if path == f"{i}/sites/{sid}/devices":
            off, lim = int(q.get("offset", 0)), min(int(q.get("limit", 25)), self.page_cap)
            rows = d["integration_devices"]
            return web.json_response({"data": copy.deepcopy(rows[off:off + lim]), "totalCount": len(rows)})
        if path == f"{i}/sites/{sid}/clients":
            return web.json_response({"data": [], "totalCount": d["integration_clients_total"]})
        return web.json_response({"code": "NOT_FOUND"}, status=404)
