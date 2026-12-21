"""A fake Nginx Proxy Manager API (synthetic data). Reads only; the one POST allowed is the token login."""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeNpm(FakeBase):
    def __init__(self, email: str = "ttywall@example.com", password: str = "synthetic-npm-pw-0001") -> None:
        super().__init__()
        self.email, self.password = email, password
        self.token = "synthetic-token-0001"
        self.logins = 0
        self.hosts: list[dict[str, Any]] = [
            {"id": 1, "domain_names": ["app.example.com"], "forward_host": "192.0.2.10", "forward_port": 8080,
             "enabled": 1, "certificate_id": 1, "ssl_forced": 1, "meta": {"nginx_online": True, "nginx_err": None}},
            {"id": 2, "domain_names": ["wiki.example.com", "docs.example.com"], "forward_host": "192.0.2.11",
             "forward_port": 80, "enabled": 1, "certificate_id": 0, "ssl_forced": 0, "meta": {"nginx_online": True}},
            {"id": 3, "domain_names": ["old.example.com"], "forward_host": "192.0.2.12", "forward_port": 80,
             "enabled": 0, "certificate_id": 0, "meta": {}},
        ]
        self.certs: list[dict[str, Any]] = [
            {"id": 1, "nice_name": "app.example.com", "domain_names": ["app.example.com"], "provider": "letsencrypt",
             "expires_on": "2027-06-01 00:00:00"},
        ]
        self.raw: str | None = None
        self.status_override: int | None = None
        self.expire_tokens = False

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" or (method == "POST" and path == "/api/tokens")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.method == "POST" and request.path == "/api/tokens":
            try:
                body = json.loads(await request.text())
            except ValueError:
                return web.Response(status=400)
            if body.get("identity") != self.email or body.get("secret") != self.password:
                return web.json_response({"error": {"message": "Invalid password"}}, status=401)
            self.logins += 1
            self.token = f"synthetic-token-{self.logins:04d}"
            return web.json_response({"token": self.token, "expires": "2099-01-01T00:00:00.000Z"})
        if request.headers.get("Authorization") != f"Bearer {self.token}" or self.expire_tokens:
            return web.json_response({"error": {"message": "Unauthorized"}}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/api/nginx/proxy-hosts":
            return web.json_response(self.hosts)
        if request.path == "/api/nginx/certificates":
            return web.json_response(self.certs)
        return web.json_response({"error": "not found"}, status=404)
