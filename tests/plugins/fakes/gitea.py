"""Fake Gitea/Forgejo REST API v1 (synthetic data, GET only): issue search, repository issues, Actions runs or tasks,
repository info and version."""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETICGITEATOKEN000001"


def issue(repo: str, number: int, title: str, created: str, labels: tuple[str, ...] = (), assignee: str | None = None,
          pr: bool = False, draft: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "number": number, "title": title, "state": "open", "created_at": created, "updated_at": created,
        "labels": [{"name": x} for x in labels], "assignees": [{"login": assignee}] if assignee else None,
        "assignee": {"login": assignee} if assignee else None, "body": "SECRET-BODY-TEXT",
        "user": {"login": "reporter-one"}, "repository": {"full_name": repo, "name": repo.split("/")[1],
                                                           "owner": repo.split("/")[0]},
        "_pr": pr}
    if pr:
        d["pull_request"] = {"merged": False, "draft": draft}
    return d


def run(rid: int, status: str, branch: str = "main", when: str = "2027-01-15T07:00:00Z", job: str = "build",
        number: int | None = None) -> dict[str, Any]:
    """One run (Gitea 1.25 / Forgejo 12 ``actions/runs``) or one job of a run (``actions/tasks``; ``number`` groups
    the jobs of one run). Rendered in the shape of the server flavour by ``FakeGitea``."""
    return {"id": rid, "status": status, "branch": branch, "when": when, "job": job,
            "number": rid if number is None else number}


FINISHED = {"success", "failure", "cancelled", "skipped"}


def as_gitea_run(r: dict[str, Any]) -> dict[str, Any]:
    done = r["status"] in FINISHED
    return {"id": r["number"], "run_number": r["number"], "status": "completed" if done else "in_progress",
            "conclusion": r["status"] if done else "", "head_branch": r["branch"], "started_at": r["when"],
            "completed_at": r["when"] if done else None, "display_title": "SECRET-RUN-TITLE"}


def as_forgejo_run(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r["number"] + 1000, "index_in_repo": r["number"], "status": r["status"], "prettyref": r["branch"],
            "created": r["when"], "updated": r["when"], "stopped": r["when"] if r["status"] in FINISHED else None,
            "title": "SECRET-RUN-TITLE"}


def as_task(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r["id"], "name": r["job"], "run_number": r["number"], "workflow_id": "ci.yml",
            "status": r["status"], "head_branch": r["branch"], "created_at": r["when"], "updated_at": r["when"],
            "run_started_at": r["when"], "display_title": "SECRET-RUN-TITLE"}


class FakeGitea(FakeBase):
    def __init__(self, token: str | None = TOKEN) -> None:
        super().__init__()
        self.token = token
        self.items: list[dict[str, Any]] = []
        self.no_total = False
        self.totals: int | None = None
        self.runs: dict[str, list[dict[str, Any]]] = {}  # repo -> runs
        # gitea: /actions/runs with branch filter (Gitea 1.25+); forgejo: /actions/runs without a branch filter
        # (Forgejo 12+); tasks: only /actions/tasks, one row per job (Gitea 1.23/1.24, Forgejo 8-11)
        self.flavour = "gitea"
        self.no_actions = False
        self.default_branch: dict[str, str] = {}
        self.hidden: set[str] = set()
        self.limited = False
        self.redirect_to: str | None = None
        self.raw: str | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path.startswith("/api/v1/")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        parts = [x for x in request.path.split("/")[3:] if x]
        if parts == ["version"]:
            return web.json_response({"version": "1.22.0"})
        if self.token is not None and request.headers.get("Authorization") != f"token {self.token}":
            return web.json_response({"message": "token is required"}, status=401)
        if self.limited:
            return web.json_response({"message": "Retry later"}, status=429, headers={"Retry-After": "120"})
        if self.redirect_to:
            target, self.redirect_to = self.redirect_to, None
            return web.Response(status=302, headers={"Location": target})
        q = request.query
        if parts == ["repos", "issues", "search"]:
            if q.get("state") not in (None, "open", "closed", "all"):
                return web.json_response({"message": "bad"}, status=422)
            return self._list(q, owner=q.get("owner"), repo=None)
        if len(parts) >= 3 and parts[0] == "repos":
            repo = f"{parts[1]}/{parts[2]}"
            if repo in self.hidden:
                return web.json_response({"message": "not found"}, status=404)
            rest = parts[3:]
            if not rest:
                if repo not in self.runs:
                    return web.json_response({"message": "not found"}, status=404)
                return web.json_response({"full_name": repo, "default_branch": self.default_branch.get(repo, "main")})
            if rest == ["issues"]:
                return self._list(q, owner=None, repo=repo)
            if rest[0] == "actions" and len(rest) == 2 and rest[1] in ("runs", "tasks"):
                if self.no_actions or (rest[1] == "runs" and self.flavour == "tasks") or repo not in self.runs:
                    return web.json_response({"message": "not found"}, status=404)
                rows = sorted(self.runs[repo], key=lambda r: r["id"], reverse=True)
                if rest[1] == "tasks":
                    out = [as_task(r) for r in rows]
                elif self.flavour == "forgejo":  # no branch filter, one row per run
                    out = [as_forgejo_run(r) for r in rows if r["job"] == "build"]
                else:
                    out = [as_gitea_run(r) for r in rows
                           if r["job"] == "build" and r["branch"] == q.get("branch", r["branch"])]
                return web.json_response({"workflow_runs": out[: int(q.get("limit", "30"))], "total_count": len(out)})
        return web.json_response({"message": "not found"}, status=404)

    def _list(self, q: Any, owner: str | None, repo: str | None) -> web.StreamResponse:
        rows = [i for i in self.items if i["_pr"] == (q.get("type") == "pulls")]
        full = lambda i: i["repository"]["full_name"]  # noqa: E731
        if owner:
            rows = [i for i in rows if full(i).startswith(owner + "/")]
        if repo:
            rows = [i for i in rows if full(i) == repo]
        if "labels" in q:
            need = set(q["labels"].split(","))
            rows = [i for i in rows if need <= {x["name"] for x in i["labels"]}]
        rows.sort(key=lambda i: i["created_at"], reverse=True)  # Gitea lists the newest first
        limit = int(q.get("limit", "20"))
        out = [{k: v for k, v in i.items() if not k.startswith("_")} for i in rows[:limit]]
        headers = {} if self.no_total else {"X-Total-Count": str(self.totals if self.totals is not None else len(rows))}
        body = self.raw if self.raw is not None else json.dumps(out)
        return web.Response(text=body, content_type="application/json", headers=headers)
