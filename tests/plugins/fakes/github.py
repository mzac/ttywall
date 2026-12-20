"""Fake GitHub REST API (synthetic data, GET only): search, Actions runs, /user, /rate_limit."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "ghp_SYNTHETICTOKEN0000000000000000000001"


def issue(repo: str, number: int, title: str, created: str, labels: tuple[str, ...] = (), assignee: str | None = None,
          pr: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "number": number, "title": title, "state": "open", "created_at": created, "updated_at": created,
        "repository_url": f"https://api.github.com/repos/{repo}", "labels": [{"name": n} for n in labels],
        "assignees": [{"login": assignee}] if assignee else [], "assignee": {"login": assignee} if assignee else None,
        "body": "SECRET-BODY-TEXT", "user": {"login": "reporter-one"}}
    if pr:
        d["pull_request"] = {"url": "x"}
    return d


def run(file: str, conclusion: str | None, status: str = "completed", when: str = "2027-01-15T07:00:00Z",
        branch: str = "main") -> dict[str, Any]:
    return {"name": file.split(".")[0], "path": f".github/workflows/{file}", "status": status, "conclusion": conclusion,
            "head_branch": branch, "created_at": when, "updated_at": when}


class FakeGitHub(FakeBase):
    def __init__(self, token: str | None = TOKEN) -> None:
        super().__init__()
        self.token = token
        self.searches: dict[str, list[dict[str, Any]]] = {}  # substring of q -> issues
        self.totals: dict[str, int] = {}
        self.runs: dict[str, list[dict[str, Any]]] = {}  # repo -> runs, newest first
        self.expiry: str | None = None
        self.limited: str | None = None  # None | "secondary" | "primary"
        self.bad_queries: set[str] = set()
        self.raw: str | None = None
        self.search_remaining = 29
        self.default_branch: dict[str, str] = {}  # repo -> default branch (absent: "main")
        self.extra_workflows: dict[str, list[tuple[str, str]]] = {}  # repo -> (file, state) with no run
        self.no_workflows_list: set[str] = set()  # repos whose workflows list answers 403
        self.forbidden: set[str] = set()  # repos whose Actions the token may not read

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and (path in ("/search/issues", "/user", "/rate_limit")
                                    or (path.startswith("/repos/") and (path.endswith(("/actions/runs", "/actions/workflows")) or path.count("/") == 3)))

    def _hdr(self) -> dict[str, str]:
        h = {"x-ratelimit-resource": "core", "x-ratelimit-remaining": "4999", "x-ratelimit-reset": "1900000000"}
        if self.expiry:
            h["github-authentication-token-expiration"] = self.expiry
        return h

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"message": "Bad credentials"}, status=401)
        h = self._hdr()
        if self.limited == "secondary":
            return web.json_response({"message": "You have exceeded a secondary rate limit"}, status=403,
                                     headers={**h, "retry-after": "120"})
        if self.limited == "primary":
            return web.json_response({"message": "API rate limit exceeded"}, status=403,
                                     headers={**h, "x-ratelimit-remaining": "0"})
        p = request.path
        if p == "/user":
            return web.json_response({"login": "someone"}, headers=h)
        if p == "/rate_limit":
            return web.json_response({"resources": {"search": {"limit": 30, "remaining": self.search_remaining}}},
                                     headers=h)
        if p == "/search/issues":
            q = request.query["q"]
            if any(b in q for b in self.bad_queries):
                return web.json_response({"message": "Validation Failed"}, status=422, headers=h)
            per = int(request.query.get("per_page", "30"))
            for k, v in self.searches.items():
                if k in q:
                    total = self.totals.get(k, len(v))
                    body = {"total_count": total, "incomplete_results": False, "items": v[:per]}
                    return web.Response(text=self.raw if self.raw is not None else json.dumps(body),
                                        content_type="application/json",
                                        headers={**h, "x-ratelimit-resource": "search",
                                                 "x-ratelimit-remaining": str(self.search_remaining)})
            return web.json_response({"total_count": 0, "items": []}, headers=h)
        parts = p.split("/")  # /repos/o/r/actions/runs
        if len(parts) == 4:  # /repos/o/r
            repo = "/".join(parts[2:4])
            if repo in self.forbidden or repo not in self.runs:
                return web.json_response({"message": "Not Found"}, status=404, headers=h)
            return web.json_response({"full_name": repo, "default_branch": self.default_branch.get(repo, "main")},
                                     headers=h)
        repo = "/".join(parts[2:4])
        if parts[-1] == "workflows":
            if repo not in self.runs:
                return web.json_response({"message": "Not Found"}, status=404, headers=h)
            if repo in self.no_workflows_list:
                return web.json_response({"message": "forbidden"}, status=403, headers=h)
            files = {r["path"].rsplit("/", 1)[-1]: "active" for r in self.runs[repo]}
            files.update({f: st for f, st in self.extra_workflows.get(repo, [])})
            wfs = [{"name": f.split(".")[0], "path": f".github/workflows/{f}", "state": st} for f, st in files.items()]
            return web.json_response({"total_count": len(wfs), "workflows": wfs}, headers=h)
        if repo in self.forbidden:
            return web.json_response({"message": "Resource not accessible by personal access token"}, status=403,
                                     headers=h)
        if repo not in self.runs:
            return web.json_response({"message": "Not Found"}, status=404, headers=h)
        runs = [r for r in self.runs[repo] if r["head_branch"] == request.query.get("branch", r["head_branch"])
                and (request.query.get("status") in (None, r["status"]))]
        text = json.dumps({"total_count": len(runs), "workflow_runs": runs})
        etag = '"' + hashlib.sha1(text.encode()).hexdigest() + '"'
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers={**h, "ETag": etag})
        return web.Response(text=text, content_type="application/json", headers={**h, "ETag": etag})
