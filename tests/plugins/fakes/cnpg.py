"""Fake Kubernetes API server serving the postgresql.cnpg.io/v1 clusters list (synthetic data, GET only)."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "synthetic-cnpg-token-1234"
NS = "databases"


def cluster(name: str, instances: int = 3, ready: int | None = None, phase: str = "Cluster in healthy state",
            primary: str | None = "", ns: str = NS, archiving: bool | None = None,
            hibernated: bool = False) -> dict[str, Any]:
    ready = instances if ready is None else ready
    primary = f"{name}-1" if primary == "" else (primary or "")
    conds = [{"type": "Ready", "status": "True"}]
    if archiving is not None:
        conds.append({"type": "ContinuousArchiving", "status": "True" if archiving else "False"})
    md: dict[str, Any] = {"name": name, "namespace": ns}
    if hibernated:
        md["annotations"] = {"cnpg.io/hibernation": "on"}
    return {"metadata": md, "spec": {"instances": instances},
            "status": {"phase": phase, "instances": instances, "readyInstances": ready,
                       "currentPrimary": primary, "targetPrimary": primary, "conditions": conds}}


class FakeCnpg(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.apps: list[dict[str, Any]] = [cluster("pg-main"), cluster("pg-app", 2), cluster("pg-cache", 1)]
        self.status = 0
        self.raw: str | None = None
        self.token = TOKEN
        self.page: int | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and re.fullmatch(
            r"/apis/postgresql\.cnpg\.io/v1/(namespaces/[a-z0-9-]+/)?clusters", path) is not None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        if self.status:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(text=self.raw)
        m = re.search(r"/namespaces/([a-z0-9-]+)/", request.path)
        items = [a for a in self.apps if not m or a["metadata"].get("namespace") == m.group(1)]
        start = int(request.query.get("continue") or 0)
        size = self.page or len(items) or 1
        meta = {"continue": str(start + size)} if start + size < len(items) else {}
        return web.json_response({"items": items[start:start + size], "metadata": meta})
