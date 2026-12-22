"""A fake Fleet (fleetdm.com) REST API (synthetic data). Only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def host(i: int, name: str, status: str = "online", seen: str = "2027-01-15T07:00:00Z", platform: str = "ubuntu",
         team: str | None = None) -> dict[str, Any]:
    return {"id": i, "hostname": name, "display_name": name, "status": status, "seen_time": seen,
            "platform": platform, "team_name": team}


def policy(i: int, name: str, failing: Any = 0, passing: int = 5, critical: bool = False) -> dict[str, Any]:
    return {"id": i, "name": name, "critical": critical, "failing_host_count": failing, "passing_host_count": passing}


class FakeFleet(FakeBase):
    def __init__(self, token: str = "synthetic-fleet-token-0001") -> None:
        super().__init__()
        self.token = token
        self.hosts: list[dict[str, Any]] = [host(1, "node1"), host(2, "node2", platform="darwin")]
        self.policies: list[dict[str, Any]] = [policy(1, "Disk encryption on", 0, 2)]
        self.raw: str | None = None
        self.status_override: int | None = None
        self.page_size_seen: list[int] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"errors": [{"name": "base", "reason": "Authentication required"}]}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/api/v1/fleet/host_summary":
            on = sum(h["status"] in ("online", "new") for h in self.hosts)
            return web.json_response({"totals_hosts_count": len(self.hosts), "online_count": on,
                                      "offline_count": len(self.hosts) - on,
                                      "new_count": sum(h["status"] == "new" for h in self.hosts),
                                      "mia_count": 0, "missing_30_days_count": 0, "platforms": []})
        if request.path == "/api/v1/fleet/hosts":
            size, page = int(request.query.get("per_page", 100)), int(request.query.get("page", 0))
            self.page_size_seen.append(size)
            rows = self.hosts
            if request.query.get("status") == "offline":
                rows = [h for h in rows if h["status"] not in ("online", "new")]
            return web.json_response({"hosts": rows[page * size:(page + 1) * size]})
        if request.path == "/api/v1/fleet/global/policies":
            return web.json_response({"policies": self.policies or None})
        return web.Response(status=404)
