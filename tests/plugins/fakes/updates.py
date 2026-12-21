"""Fake What's Up Docker (/api/containers), GitHub and GitLab releases APIs (synthetic). Only GET is allowed."""

from __future__ import annotations

import base64
from typing import Any
from urllib.parse import quote, unquote

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

CONTAINERS: list[dict[str, Any]] = [
    {"id": "c1", "name": "web", "image": {"name": "example/web", "tag": {"value": "1.2.0"}},
     "updateAvailable": True, "updateKind": {"kind": "tag", "localValue": "1.2.0", "remoteValue": "1.3.0", "semverDiff": "minor"},
     "result": {"tag": "1.3.0", "created": "2026-12-17T10:00:00.000Z"}},
    {"id": "c2", "name": "db", "image": {"name": "example/db", "tag": {"value": "15"}},
     "updateAvailable": True, "updateKind": {"kind": "tag", "localValue": "15", "remoteValue": "16", "semverDiff": "major"},
     "result": {"tag": "16", "created": "2026-10-01T10:00:00.000Z"}},
    {"id": "c3", "name": "cache", "image": {"name": "example/cache", "tag": {"value": "7"}}, "updateAvailable": False},
]
RELEASES: dict[str, dict[str, Any]] = {
    "example/app": {"tag_name": "v2.4.0", "published_at": "2026-12-18T08:00:00Z", "body": "Bug fixes."},
    "example/lib": {"tag_name": "v1.0.1", "published_at": "2026-12-10T08:00:00Z",
                    "body": "Security fix for CVE-2026-0001."},
    "example/tool": {"tag_name": "3.1.0", "published_at": "2026-11-01T08:00:00Z", "body": ""},
}


PROJECTS: dict[str, dict[str, Any]] = {
    "example/app": {"tag_name": "v2.4.0", "released_at": "2026-12-18T08:00:00Z", "description": "Bug fixes."},
    "grp/sub/lib": {"tag_name": "v1.0.1", "released_at": "2026-12-10T08:00:00Z", "description": "Fixes CVE-2026-0001."},
    "42": {"tag_name": "3.1.0", "released_at": "2026-11-01T08:00:00Z", "description": ""},
}


class FakeUpdates(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.containers = [dict(c) for c in CONTAINERS]
        self.releases = {k: dict(v) for k, v in RELEASES.items()}
        self.auth: str | None = None  # expected "user:password" for WUD
        self.token: str | None = None  # expected GitHub token
        self.projects = {k: dict(v) for k, v in PROJECTS.items()}
        self.gl_token: str | None = None  # expected GitLab PRIVATE-TOKEN
        self.gl_redirect: str | None = None  # Location for permalink/latest instead of the release's own path
        self.gl_304 = 0
        self.status_override: int | None = None
        self.raw: str | None = None
        self.headers_seen: list[dict[str, str]] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.headers_seen.append(dict(request.headers))
        if self.status_override:
            return web.Response(status=self.status_override)
        if request.path == "/api/containers":
            if self.auth is not None:
                want = "Basic " + base64.b64encode(self.auth.encode()).decode()
                if request.headers.get("Authorization") != want:
                    return web.Response(status=401)
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            return web.json_response(self.containers)
        pre = "/api/v4/projects/"
        raw = request.raw_path.split("?")[0]
        if raw.startswith(pre) and "/releases/" in raw:
            # like GitLab: permalink/latest answers 302 to /releases/<tag>, which answers the release
            if self.gl_token is not None and request.headers.get("PRIVATE-TOKEN") != self.gl_token:
                return web.Response(status=401)
            proj, _, rest = raw[len(pre):].partition("/releases/")
            # the redirect is built from the fake's own table only, never from the request
            name = next((k for k in self.projects if k == unquote(proj)), None)
            if name is None:
                return web.json_response({"message": "404 Not found"}, status=404)
            rel = self.projects[name]
            if rest == "permalink/latest":
                loc = self.gl_redirect or f"{pre}{quote(name, safe='')}/releases/{quote(rel['tag_name'], safe='')}"
                raise web.HTTPFound(loc)
            if unquote(rest) != rel["tag_name"]:
                return web.json_response({"message": "404 Not found"}, status=404)
            etag = f'"gl-{rel["tag_name"]}"'
            if request.headers.get("If-None-Match") == etag:
                self.gl_304 += 1
                return web.Response(status=304)
            return web.json_response(rel, headers={"ETag": etag})
        parts = request.path.strip("/").split("/")
        if len(parts) == 5 and parts[0] == "repos" and parts[3] == "releases" and parts[4] == "latest":
            if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
                return web.Response(status=401)
            rel = self.releases.get(f"{parts[1]}/{parts[2]}")
            if rel is None:
                return web.json_response({"message": "Not Found"}, status=404)
            etag = f'"{rel["tag_name"]}"'
            if request.headers.get("If-None-Match") == etag:
                return web.Response(status=304)
            return web.json_response(rel, headers={"ETag": etag})
        return web.json_response({}, status=404)
