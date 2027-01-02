"""Fake GitLab REST API v4 (synthetic data, GET only): issues, merge requests, statistics, pipelines, project and
token info. Plus ``POST /api/graphql`` for queries only (incident SLA, counts)."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "glpat-SYNTHETICTOKEN000001"


def issue(project: str, iid: int, title: str, created: str, labels: tuple[str, ...] = (), assignee: str | None = None,
         mr: bool = False, issue_type: str = "issue", severity: str = "UNKNOWN", draft: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "iid": iid, "title": title, "state": "opened", "created_at": created, "updated_at": created,
        "labels": list(labels), "assignees": [{"username": assignee}] if assignee else [],
        "assignee": {"username": assignee} if assignee else None,
        "references": {"short": f"{'!' if mr else '#'}{iid}", "relative": f"{'!' if mr else '#'}{iid}",
                       "full": f"{project}{'!' if mr else '#'}{iid}"},
        "description": "SECRET-BODY-TEXT", "author": {"username": "reporter-one"}, "_mr": mr, "_type": issue_type,
        "_draft": draft}
    if mr:
        d["draft"] = draft
        d["reviewers"] = []
    else:
        d["issue_type"] = issue_type
        d["severity"] = severity
    return d


def pipeline(status: str, ref: str = "main", when: str = "2027-01-15T07:00:00Z") -> dict[str, Any]:
    return {"id": 100, "status": status, "ref": ref, "created_at": when, "updated_at": when,
            "web_url": "https://gitlab.example.com/x"}


class FakeGitLab(FakeBase):
    def __init__(self, token: str | None = TOKEN) -> None:
        super().__init__()
        self.token = token
        self.items: list[dict[str, Any]] = []
        self.totals: dict[str, int] = {}  # "issues"/"merge_requests" -> X-Total override
        self.no_total = False
        self.statistics_opened = 0
        self.pipelines: dict[str, list[dict[str, Any]]] = {}  # project -> pipelines, newest first
        self.default_branch: dict[str, str] = {}
        self.hidden: set[str] = set()  # projects/groups answering 404
        self.forbidden: set[str] = set()  # projects answering 403
        self.expires_at: str | None = None
        self.scopes = ["read_api"]
        self.limited = False
        self.redirect_to: str | None = None
        self.raw: str | None = None
        self.queries: list[tuple[str, dict[str, Any]]] = []  # (document, variables) of each GraphQL request
        self.graphql = "on"  # on | off (404) | broken (500) | ce (no slaDueAt field)
        self.sla: dict[str, str | None] = {}  # full reference -> slaDueAt
        self.sla_page = 100
        self.counts: dict[str, int] = {}  # connection name -> count

    def allowed(self, method: str, path: str) -> bool:
        if method == "POST":
            return path == "/api/graphql"
        return method == "GET" and path.startswith("/api/v4/") and (
            path.endswith(("/issues", "/merge_requests", "/issues_statistics", "/pipelines", "/personal_access_tokens/self"))
            or path.startswith("/api/v4/projects/") and "/-/" not in path and path.count("/") <= 6)

    async def _graphql(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"message": "401 Unauthorized"}, status=401)
        body = await request.json()
        doc, var = body["query"], body["variables"]
        self.queries.append((doc, var))
        if not doc.startswith("query ttywall") or "mutation" in doc or "subscription" in doc:
            self.violations.append(("POST", doc))
        if self.graphql in ("off", "broken"):
            return web.Response(status=404 if self.graphql == "off" else 500)
        scope = "group" if " group(fullPath" in doc else "project"
        if "slaDueAt" in doc:
            if self.graphql == "ce":
                return web.json_response({"errors": [{"message": "Field 'slaDueAt' doesn't exist on type 'Issue'"}]})
            refs = [i["references"]["full"] for i in sorted(self.items, key=lambda i: i["created_at"])
                    if i["_type"] == "incident" and i["references"]["full"].startswith(
                        var["path"] + ("/" if scope == "group" else "#"))]
            start = int(var["after"] or 0)
            nodes = [{"reference": r, "slaDueAt": self.sla.get(r)} for r in refs[start:start + self.sla_page]]
            end = start + self.sla_page
            return web.json_response({"data": {scope: {"issues": {
                "pageInfo": {"hasNextPage": end < len(refs), "endCursor": str(end)}, "nodes": nodes}}}})
        name = "mergeRequests" if "mergeRequests(" in doc else "issues"
        return web.json_response({"data": {scope: {name: {"count": self.counts.get(name, 0)}}}})

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.method == "POST":
            return await self._graphql(request)
        if self.token is not None and request.headers.get("PRIVATE-TOKEN") != self.token:
            return web.json_response({"message": "401 Unauthorized"}, status=401)
        if self.limited:
            return web.json_response({"message": "Retry later"}, status=429, headers={"Retry-After": "120"})
        if self.redirect_to:  # answered once
            target, self.redirect_to = self.redirect_to, None
            return web.Response(status=302, headers={"Location": target})
        raw = request.raw_path.split("?")[0]
        parts = [x for x in raw.split("/")[3:] if x]  # after /api/v4
        from urllib.parse import unquote
        parts = [unquote(x) for x in parts]
        if parts == ["personal_access_tokens", "self"]:
            return web.json_response({"name": "wall", "scopes": self.scopes, "expires_at": self.expires_at})
        scope_kind, scope_path = "", ""
        if parts and parts[0] in ("projects", "groups") and len(parts) >= 2:
            scope_kind, scope_path, parts = parts[0], parts[1], parts[2:]
            if scope_path in self.hidden:
                return web.json_response({"message": "404 Project Not Found"}, status=404)
            if scope_path in self.forbidden:
                return web.json_response({"message": "403 Forbidden"}, status=403)
        what = parts[0] if parts else ""
        q = request.query
        if q.get("wip") not in (None, "yes", "no"):
            return web.json_response({"error": "wip does not have a valid value"}, status=400)
        if scope_kind == "projects" and not parts:
            if scope_path not in self.pipelines:
                return web.json_response({"message": "404 Project Not Found"}, status=404)
            return web.json_response({"path_with_namespace": scope_path,
                                      "default_branch": self.default_branch.get(scope_path, "main")})
        if what == "pipelines":
            if scope_path not in self.pipelines:
                return web.json_response({"message": "404 Project Not Found"}, status=404)
            rows = [p for p in self.pipelines[scope_path] if p["ref"] == q.get("ref", p["ref"])
                    and (q.get("scope") != "finished" or p["status"] not in ("running", "pending"))]
            return web.json_response(rows[: int(q.get("per_page", "20"))])
        if what in ("issues", "merge_requests", "issues_statistics"):
            want_mr = what == "merge_requests"
            rows = [i for i in self.items if i["_mr"] == want_mr and i["state"] == q.get("state", "opened")]
            full = lambda i: i["references"]["full"].rsplit("#", 1)[0].rsplit("!", 1)[0]  # noqa: E731
            if scope_kind == "projects":
                rows = [i for i in rows if full(i) == scope_path]
            elif scope_kind == "groups":
                rows = [i for i in rows if full(i).startswith(scope_path + "/")]
            if "labels" in q:
                need = set(q["labels"].split(","))
                rows = [i for i in rows if need <= set(i["labels"])]
            if "issue_type" in q:
                rows = [i for i in rows if i["_type"] == q["issue_type"]]
            if "wip" in q and q["wip"] == "no":
                rows = [i for i in rows if not i["_draft"]]
            if what == "issues_statistics":
                return web.json_response({"statistics": {"counts": {"all": self.statistics_opened,
                                                                    "opened": self.statistics_opened, "closed": 0}}})
            rows.sort(key=lambda i: i["created_at"])
            per = int(q.get("per_page", "20"))
            out = [{k: v for k, v in i.items() if not k.startswith("_")} for i in rows[:per]]
            headers = {} if self.no_total else {"X-Total": str(self.totals.get(what, len(rows)))}
            body = self.raw if self.raw is not None else __import__("json").dumps(out)
            return web.Response(text=body, content_type="application/json", headers=headers)
        return web.json_response({"message": "404 Not Found"}, status=404)
