"""A fake Tailscale cloud API: OAuth client credentials token endpoint + devices list (fixtures/tailscale.json).

Read-only enforcement: the only request that is not a GET and is allowed is the token exchange.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "tailscale.json"
TOKEN_PATH = "/api/v2/oauth/token"


class FakeTailscale(FakeBase):
    def __init__(self, client_id: str = "synthetic-client-id", client_secret: str = "synthetic-client-secret-7777") -> None:
        super().__init__()
        self.client_id, self.client_secret = client_id, client_secret
        self.data: dict[str, Any] = json.loads(FIXTURE.read_text())
        self.valid_tokens: set[str] = set()
        self.token_requests = 0
        self.expires_in = 3600
        self.raw: str | None = None
        self.scope_missing = False  # the OAuth client lacks the devices scope: 403 on the list
        self.status_override: int | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" or (method == "POST" and path == TOKEN_PATH)

    def device(self, host: str) -> dict[str, Any]:
        return next(d for d in self.data["devices"] if d["hostname"] == host)

    def revoke_tokens(self) -> None:
        self.valid_tokens.clear()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path == TOKEN_PATH:
            form = await request.post()
            if (request.method != "POST" or form.get("grant_type") != "client_credentials"
                    or form.get("client_id") != self.client_id or form.get("client_secret") != self.client_secret):
                return web.json_response({"error": "invalid_client"}, status=401)
            self.token_requests += 1
            tok = f"synthetic-access-{self.token_requests:04d}"
            self.valid_tokens.add(tok)
            return web.json_response({"access_token": tok, "token_type": "Bearer", "expires_in": self.expires_in,
                                      "scope": "devices:core:read"})
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in self.valid_tokens:
            return web.json_response({"message": "invalid token"}, status=401)
        if self.scope_missing:
            return web.json_response({"message": "forbidden"}, status=403)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/api/v2/tailnet/-/devices" and request.query.get("fields") == "all":
            return web.json_response({"devices": copy.deepcopy(self.data["devices"])})
        return web.json_response({"message": "not found"}, status=404)
