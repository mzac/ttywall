"""A fake Pi-hole (synthetic data): v6 REST API with sessions and a session limit, and the v5 /admin/api.php.

Read-only enforcement: the only requests that are not GET and are allowed are ``POST /api/auth`` (login) and
``DELETE /api/auth`` (logout); they change nothing about the Pi-hole configuration.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

AUTH = "/api/auth"
NOW = 1_800_000_000.0


class FakePihole(FakeBase):
    def __init__(self, password: str = "synthetic-pihole-pw-0001", max_sessions: int = 2) -> None:
        super().__init__()
        self.password = password  # "" = the API is open
        self.max_sessions = max_sessions
        self.sessions: set[str] = set()
        self.logins = 0
        self.logouts = 0
        self.blocking = "enabled"
        self.timer: float | None = None
        self.summary: dict[str, Any] = {
            "queries": {"total": 20000, "blocked": 5000, "percent_blocked": 25.0, "unique_domains": 900},
            "clients": {"active": 14, "total": 20},
            "gravity": {"domains_being_blocked": 150000, "last_update": NOW - 3 * 86400}}
        self.v5: dict[str, Any] = {"status": "enabled", "dns_queries_today": 20000, "ads_blocked_today": 5000,
                                   "ads_percentage_today": 25.0, "domains_being_blocked": 150000,
                                   "unique_clients": 14, "gravity_last_updated": {"absolute": NOW - 3 * 86400}}
        self.v5_key = "synthetic-v5-key-0001"
        self.raw: str | None = None
        self.status_override: int | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" or (method in ("POST", "DELETE") and path == AUTH)

    def expire_sessions(self) -> None:
        self.sessions.clear()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        if self.status_override:
            return web.Response(status=self.status_override)
        if path == "/admin/api.php":  # v5
            q = request.query
            if self.password and q.get("auth") != self.v5_key:
                return web.json_response([])  # Pi-hole v5 answers an empty list without a valid key
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            return web.json_response(self.v5)
        if path == AUTH:
            if request.method == "DELETE":
                self.sessions.discard(request.headers.get("X-FTL-SID", ""))
                self.logouts += 1
                return web.Response(status=204)
            body = await request.json()
            if body.get("password") != self.password:
                return web.json_response({"session": {"valid": False, "sid": None}}, status=401)
            if len(self.sessions) >= self.max_sessions:
                return web.json_response({"error": {"key": "api_seats_exceeded"}}, status=429)
            self.logins += 1
            if not self.password:
                return web.json_response({"session": {"valid": True, "sid": None, "validity": -1}})
            sid = f"synthetic-sid-{self.logins:04d}"
            self.sessions.add(sid)
            return web.json_response({"session": {"valid": True, "sid": sid, "validity": 300}})
        if self.password and request.headers.get("X-FTL-SID") not in self.sessions:
            return web.json_response({"error": {"key": "unauthorized"}}, status=401)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if path == "/api/stats/summary":
            return web.json_response(self.summary)
        if path == "/api/dns/blocking":
            return web.json_response({"blocking": self.blocking, "timer": self.timer})
        if path == "/api/info/ftl":
            return web.json_response({"ftl": {"version": "v6.0-synthetic", "pid": 1}})
        return web.json_response({"error": {"key": "not_found"}}, status=404)
