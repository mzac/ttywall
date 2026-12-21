"""A fake Portainer API (synthetic data). Only GET of /api/endpoints, the containers list and a container's inspect
is answered; anything else is a violation. The access token is checked in the X-API-Key header."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

KEY = "ptr_synthetic_key_0123"


def ctr(cid: str, name: str, state: str, status: str, image: str = "example/app:1") -> dict[str, Any]:
    return {"Id": cid, "Names": [f"/{name}"], "Image": image, "State": state, "Status": status}


class FakePortainer(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.envs: list[dict[str, Any]] = [
            {"Id": 1, "Name": "node1", "Type": 1, "Status": 1},
            {"Id": 2, "Name": "node2", "Type": 2, "Status": 1},
            {"Id": 3, "Name": "node3", "Type": 2, "Status": 2},
            {"Id": 4, "Name": "kube1", "Type": 6, "Status": 1},
        ]
        self.containers: dict[int, list[dict[str, Any]]] = {
            1: [ctr("a1" * 32, "web", "running", "Up 1 day (healthy)"),
                ctr("a2" * 32, "api", "running", "Up 3 hours (unhealthy)"),
                ctr("a3" * 32, "worker", "restarting", "Restarting (1) 5 seconds ago"),
                ctr("a4" * 32, "batch", "exited", "Exited (2) 1 hour ago"),
                ctr("a5" * 32, "migrate", "exited", "Exited (0) 1 day ago"),
                ctr("a6" * 32, "held", "paused", "Up (Paused)"),
                ctr("a7" * 32, "cron", "exited", "Exited (1) 2 hours ago")],
            2: [ctr("b1" * 32, "db", "running", "Up 2 days")],
        }
        # inspect documents by container id: only what the plugin reads (restart policy, exit code)
        self.inspect: dict[str, dict[str, Any]] = {
            "a4" * 32: {"State": {"Status": "exited", "ExitCode": 2}, "HostConfig": {"RestartPolicy": {"Name": "no"}}},
            "a5" * 32: {"State": {"Status": "exited", "ExitCode": 0},
                        "HostConfig": {"RestartPolicy": {"Name": "on-failure"}}},
            "a7" * 32: {"State": {"Status": "exited", "ExitCode": 1},
                        "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}}},
        }
        self.forbidden_envs: set[int] = set()
        self.key = KEY
        self.status_override: int | None = None
        self.raw: str | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and (path == "/api/endpoints"
                                    or re.fullmatch(r"/api/endpoints/\d+/docker/containers/(?:[0-9a-f]{64}/)?json", path)
                                    is not None)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if not self.allowed(request.method, request.path) or request.headers.get("X-API-Key") != self.key:
            return web.json_response({"message": "Unauthorized"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/api/endpoints":
            return web.json_response(self.envs)
        eid = int(request.path.split("/")[3])
        if eid in self.forbidden_envs:
            return web.json_response({"message": "forbidden"}, status=403)
        parts = request.path.split("/")
        if len(parts) == 8:
            doc = self.inspect.get(parts[6])
            return web.json_response(doc) if doc else web.json_response({"message": "No such container"}, status=404)
        return web.json_response(self.containers.get(eid, []))
