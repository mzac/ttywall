"""A fake CrowdSec Local API (synthetic data, documentation-range addresses).

Read-only enforcement: the only request that is not a GET and is allowed is ``POST /v1/watchers/login``.
"""

from __future__ import annotations

import datetime
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = 1_800_000_000.0


def iso(t: float) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat()


class FakeCrowdsec(FakeBase):
    def __init__(self, key: str = "synthetic-bouncer-key-0001", machine: str = "ttywall-m1",
                 password: str = "synthetic-machine-pw-0001") -> None:
        super().__init__()
        self.key, self.machine, self.password = key, machine, password
        self.token = "synthetic-jwt-0001"
        self.logins = 0
        self.decisions: Any = [
            {"id": 1, "origin": "crowdsec", "type": "ban", "scope": "Ip", "value": "192.0.2.10",
             "scenario": "crowdsecurity/ssh-bf", "duration": "3h", "simulated": False},
            {"id": 2, "origin": "crowdsec", "type": "ban", "scope": "Ip", "value": "192.0.2.11",
             "scenario": "crowdsecurity/ssh-bf", "duration": "3h", "simulated": False},
            {"id": 3, "origin": "CAPI", "type": "ban", "scope": "Ip", "value": "198.51.100.7",
             "scenario": "crowdsecurity/http-probing", "duration": "20h", "simulated": False},
            {"id": 4, "origin": "cscli", "type": "captcha", "scope": "Range", "value": "203.0.113.0/24",
             "scenario": "manual", "duration": "1h", "simulated": False},
            {"id": 5, "origin": "crowdsec", "type": "ban", "scope": "Ip", "value": "192.0.2.99",
             "scenario": "crowdsecurity/ssh-bf", "duration": "1h", "simulated": True}]
        self.alerts: Any = [
            {"id": 1, "scenario": "crowdsecurity/ssh-bf", "created_at": iso(NOW - 300), "events_count": 6,
             "source": {"ip": "192.0.2.10", "scope": "Ip", "cn": "ZZ", "as_name": "Example AS"}},
            {"id": 2, "scenario": "crowdsecurity/http-probing", "created_at": iso(NOW - 1800), "events_count": 12,
             "source": {"ip": "198.51.100.7", "scope": "Ip", "cn": "ZZ", "as_name": "Example AS"}},
            {"id": 3, "scenario": "crowdsecurity/ssh-bf", "created_at": iso(NOW - 3000), "events_count": 5,
             "source": {"ip": "2001:db8:1:2::9", "scope": "Ip", "cn": "XX", "as_name": "Other AS"}}]
        self.raw: str | None = None
        self.status_override: int | None = None
        self.expire_token = False
        self.requests_total = {"ttywall": 5, "fw-bouncer": 40}

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" or (method == "POST" and path == "/v1/watchers/login")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        if self.status_override:
            return web.Response(status=self.status_override)
        if path == "/v1/watchers/login":
            body = await request.json()
            if body.get("machine_id") != self.machine or body.get("password") != self.password:
                return web.json_response({"code": 401, "message": "incorrect Username or Password"}, status=401)
            self.logins += 1
            self.expire_token = False
            return web.json_response({"code": 200, "token": self.token, "expire": iso(NOW + 3600)})
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if path == "/metrics":
            return web.Response(text="# TYPE cs_lapi_bouncer_requests_total counter\n" + "".join(
                f'cs_lapi_bouncer_requests_total{{bouncer="{b}",method="GET",route="/v1/decisions"}} {n}\n'
                for b, n in self.requests_total.items()))
        if path == "/v1/decisions":
            if request.headers.get("X-Api-Key") != self.key:
                return web.json_response({"message": "access forbidden"}, status=403)
            return web.json_response(self.decisions)
        if path == "/v1/alerts":
            if self.expire_token or request.headers.get("Authorization") != f"Bearer {self.token}":
                return web.json_response({"code": 401, "message": "cookie token invalid"}, status=401)
            return web.json_response(self.alerts)
        return web.json_response({"message": "not found"}, status=404)
