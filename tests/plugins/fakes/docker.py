"""A fake read-only Docker socket proxy (synthetic data). Only GET of /info, /containers/json and /containers/<id>/json
is answered; every other request is a violation (a real proxy answers 403 for them)."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = 1_800_000_000.0


def stamp(t: float) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def container(cid: str, name: str, state: str, status: str, *, policy: str = "no", restarts: int = 0, code: int = 0,
              health: str = "", started: float = NOW - 86400, image: str = "example/app:1") -> dict[str, Any]:
    st: dict[str, Any] = {"Status": state, "ExitCode": code, "StartedAt": stamp(started),
                          "Restarting": state == "restarting"}
    if health:
        st["Health"] = {"Status": health}
    return {"list": {"Id": cid, "Names": [f"/{name}"], "Image": image, "State": state, "Status": status},
            "inspect": {"Id": cid, "Name": f"/{name}", "State": st, "RestartCount": restarts,
                        "HostConfig": {"RestartPolicy": {"Name": policy}},
                        "Config": {"Env": ["SYNTHETIC_SECRET_ENV=must-not-be-read"]}}}


def default_containers() -> list[dict[str, Any]]:
    return [
        container("a1" * 32, "web", "running", "Up 1 day (healthy)", policy="always", health="healthy"),
        container("a2" * 32, "db", "running", "Up 1 day", policy="unless-stopped", restarts=1),
        container("a3" * 32, "api", "running", "Up 3 hours (unhealthy)", health="unhealthy", started=NOW - 10800),
        container("a4" * 32, "worker", "restarting", "Restarting (1) 5 seconds ago", policy="always", restarts=42, code=1),
        container("a5" * 32, "cache", "exited", "Exited (137) 2 hours ago", policy="unless-stopped", code=137),
        container("a6" * 32, "batch", "exited", "Exited (2) 1 hour ago", code=2),
        container("a7" * 32, "migrate", "exited", "Exited (0) 1 day ago"),
        container("a8" * 32, "flappy", "running", "Up 2 minutes", policy="always", restarts=7, started=NOW - 120),
    ]


class FakeDocker(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.containers = default_containers()
        self.deny = False
        self.raw: str | None = None
        self.status_override: int | None = None
        self.info: dict[str, Any] = {"Name": "node1", "ServerVersion": "27.3.1", "NCPU": 4, "MemTotal": 8 * 2**30,
                                     "Images": 12, "Containers": 8, "OperatingSystem": "Debian GNU/Linux 12",
                                     "KernelVersion": "6.1.0-example"}

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and (path in ("/info", "/containers/json")
                                    or re.fullmatch(r"/containers/[0-9a-f]+/json", path) is not None)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.deny or not self.allowed(request.method, request.path):
            return web.json_response({"message": "forbidden by the proxy"}, status=403)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/info":
            return web.json_response(self.info)
        if request.path == "/containers/json":
            return web.json_response([c["list"] for c in self.containers])
        cid = request.path.split("/")[2]
        for c in self.containers:
            if c["inspect"]["Id"] == cid:
                return web.json_response(c["inspect"])
        return web.json_response({"message": "no such container"}, status=404)
