"""Fake Azure DevOps REST API (synthetic data): the WIQL query, the work item batch read and the build list."""

from __future__ import annotations

import base64
import re
from datetime import datetime, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETICAZUREDEVOPSPAT0001"
PREFIX = "/example-org"


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def work_item(number: int, title: str, created: float, priority: int = 3, state: str = "New",
              assignee: str | None = None, project: str = "Net") -> dict[str, Any]:
    fields: dict[str, Any] = {"System.Title": title, "System.CreatedDate": iso(created), "System.State": state,
                              "System.TeamProject": project, "Microsoft.VSTS.Common.Priority": priority,
                              "System.Description": "SECRET-BODY-TEXT"}
    if assignee:
        fields["System.AssignedTo"] = {"displayName": assignee, "uniqueName": "secret.person@example.com"}
    return {"id": number, "fields": fields}


def build(definition: int, name: str, result: str, finished: float, branch: str = "main",
          project: str = "Net") -> dict[str, Any]:
    return {"definition": {"id": definition, "name": name}, "result": result, "status": "completed",
            "finishTime": iso(finished), "sourceBranch": f"refs/heads/{branch}", "project": {"name": project},
            "requestedFor": {"displayName": "SECRET-REQUESTER"}}


class FakeAzureDevOps(FakeBase):
    def __init__(self, token: str = TOKEN) -> None:
        super().__init__()
        self.token = token
        self.items: list[dict[str, Any]] = []
        self.builds: list[dict[str, Any]] = []
        self.wiql: list[str] = []
        self.limited = False
        self.slow: str | None = None
        self.raw: str | None = None
        self.bad_token_status = 401

    async def start(self, *args: Any, **kwargs: Any) -> str:
        await super().start(*args, **kwargs)
        self.url += PREFIX
        return self.url

    def allowed(self, method: str, path: str) -> bool:
        if method == "POST":
            return bool(re.fullmatch(rf"{PREFIX}/[^/]+/_apis/wit/wiql", path))
        return method == "GET" and bool(re.fullmatch(
            rf"{PREFIX}/(_apis/wit/workitems|[^/]+/_apis/build/builds)", path))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        expected = "Basic " + base64.b64encode(f":{self.token}".encode()).decode()
        if request.headers.get("Authorization") != expected:
            headers = {"Location": "https://example.com/_signin"} if self.bad_token_status == 302 else {}
            return web.Response(status=self.bad_token_status, headers=headers, text="<html>sign in</html>")
        if self.limited:
            return web.json_response({}, status=429, headers={"Retry-After": "120"})
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        headers = {"Retry-After": self.slow} if self.slow else {}
        assert request.query["api-version"] in ("7.1", "7.0", "6.0")
        path = request.path[len(PREFIX):]
        if path.endswith("/wiql"):
            query = (await request.json())["query"]
            self.wiql.append(query)
            if "bogus" in query:
                return web.json_response({"message": "TF51005: " + query}, status=400)
            project = path.split("/")[1]
            if project == "Nowhere":
                return web.json_response({}, status=404)
            rows = self.items
            if "@project" in query:
                rows = [i for i in rows if i["fields"]["System.TeamProject"] == project]
            top = int(request.query["$top"])
            return web.json_response({"queryType": "flat", "workItems": [{"id": i["id"]} for i in rows[:top]]},
                                     headers=headers)
        if path == "/_apis/wit/workitems":
            ids = [int(x) for x in request.query["ids"].split(",")]
            assert len(ids) <= 200 and request.query["errorPolicy"] == "omit"
            fields = request.query["fields"].split(",")
            by_id = {i["id"]: i for i in self.items}
            value = [{"id": n, "fields": {k: v for k, v in by_id[n]["fields"].items() if k in fields}}
                     if n in by_id and not by_id[n].get("gone") else None for n in ids]
            return web.json_response({"count": len(value), "value": value}, headers=headers)
        project = path.split("/")[1]
        q = request.query
        rows = [b for b in self.builds if b["project"]["name"] == project
                and str(b["definition"]["id"]) == q["definitions"]
                and (not q.get("branchName") or b["sourceBranch"] == q["branchName"])]
        rows.sort(key=lambda b: b["finishTime"], reverse=True)
        return web.json_response({"value": rows[: int(q["$top"])]}, headers=headers)
