"""Fake Kubernetes API server serving the cert-manager.io/v1 Certificate lists (synthetic data, GET only)."""

from __future__ import annotations

import re
import time
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "synthetic-certmanager-token-1234"
DAY = 86400.0


def ts(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def certificate(name: str, ns: str, now: float, days: float | None = 60, ready: bool = True, reason: str = "Ready",
                renew_days: float | None = 30, issuer: str = "letsencrypt") -> dict[str, Any]:
    st: dict[str, Any] = {"conditions": [{"type": "Ready", "status": "True" if ready else "False", "reason": reason,
                                          "message": "synthetic"}]}
    if days is not None:
        st["notAfter"] = ts(now + days * DAY)
        st["notBefore"] = ts(now - 30 * DAY)
    if renew_days is not None:
        st["renewalTime"] = ts(now + renew_days * DAY)
    return {"metadata": {"name": name, "namespace": ns}, "spec": {"issuerRef": {"name": issuer}}, "status": st}


class FakeCertManager(FakeBase):
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        super().__init__()
        self.now = now
        self.certs = [certificate("web", "apps", now), certificate("api", "apps", now, days=80, renew_days=50),
                      certificate("mail", "mail", now)]
        self.status = 0
        self.page: int | None = None
        self.token = TOKEN

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and re.fullmatch(
            r"/apis/cert-manager\.io/v1/(namespaces/[a-z0-9-]+/)?certificates", path) is not None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        if self.status:
            return web.Response(status=self.status)
        m = re.fullmatch(r"/apis/cert-manager\.io/v1/(?:namespaces/([a-z0-9-]+)/)?certificates", request.path)
        if not m:
            return web.Response(status=404)
        items = [c for c in self.certs if not m[1] or c["metadata"]["namespace"] == m[1]]
        start = int(request.query.get("continue") or 0)
        size = self.page or len(items) or 1
        meta = {"continue": str(start + size)} if start + size < len(items) else {}
        return web.json_response({"items": items[start:start + size], "metadata": meta})
