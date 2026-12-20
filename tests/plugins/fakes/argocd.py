"""Fake Kubernetes API server serving the argoproj.io/v1alpha1 applications list (synthetic data, GET only)."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "synthetic-argocd-token-1234"
NS = "argocd"


def app(name: str, health: str = "Healthy", sync: str = "Synced", phase: str = "Succeeded", ns: str = NS,
        project: str = "default", message: str = "", automated: bool = True) -> dict[str, Any]:
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"project": project, "syncPolicy": {"automated": {}} if automated else {},
                     "destination": {"server": "https://kubernetes.default.svc", "namespace": name}},
            "status": {"health": {"status": health, **({"message": message} if message else {})},
                       "sync": {"status": sync},
                       "operationState": {"phase": phase, "message": message}}}


class FakeArgocd(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.apps: list[dict[str, Any]] = [app("web"), app("db", project="data"), app("cache")]
        self.status = 0
        self.raw: str | None = None
        self.token = TOKEN
        self.page: int | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and re.fullmatch(
            r"/apis/argoproj\.io/v1alpha1/(namespaces/[a-z0-9-]+/)?applications", path) is not None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        if self.status:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(text=self.raw)
        m = re.search(r"/namespaces/([a-z0-9-]+)/", request.path)
        items = [a for a in self.apps if not m or a["metadata"]["namespace"] == m.group(1)]
        start = int(request.query.get("continue") or 0)
        size = self.page or len(items) or 1
        meta = {"continue": str(start + size)} if start + size < len(items) else {}
        return web.json_response({"items": items[start:start + size], "metadata": meta})
