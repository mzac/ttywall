"""A fake Kubernetes API server (list + watch + bookmarks) with synthetic data (fixtures/k8s_cluster.json).

Read-only enforcement: any non-GET request, and any request for secrets, is recorded in ``violations``.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any, Callable

from aiohttp import web
from aiohttp.test_utils import TestServer

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "k8s_cluster.json"
PATHS = {
    "nodes": "/api/v1/nodes", "pods": "/api/v1/pods", "events": "/api/v1/events",
    "pvcs": "/api/v1/persistentvolumeclaims", "deployments": "/apis/apps/v1/deployments",
    "statefulsets": "/apis/apps/v1/statefulsets", "daemonsets": "/apis/apps/v1/daemonsets",
    "jobs": "/apis/batch/v1/jobs", "cronjobs": "/apis/batch/v1/cronjobs",
    "pdbs": "/apis/policy/v1/poddisruptionbudgets",
}


class FakeK8s:
    def __init__(self, token: str = "synthetic-sa-token-5678") -> None:
        self.token = token
        self.data: dict[str, list[dict[str, Any]]] = copy.deepcopy(json.loads(FIXTURE.read_text()))
        self.rv = 1000
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.violations: list[str] = []
        self.forbidden: set[str] = set()
        self.not_served: set[str] = set()  # kinds whose API group this "cluster" does not serve (404)
        self.status_override: int | None = None
        self.version_status = 200  # HTTP status of GET /version
        # optional metrics: kind ("nodes", "pods", "summary") -> HTTP status the fake answers instead of 200
        self.metrics_status: dict[str, int] = {}
        self.node_usage: dict[str, tuple[str, str]] = {
            "node1": ("1500m", "6Gi"), "node2": ("3400000000n", "7168Mi"), "node3": ("250m", "1Gi")}
        self.pod_usage: dict[tuple[str, str], tuple[str, str]] = {
            ("apps", "web-7d9f-abcde"): ("750m", "512Mi"), ("apps", "web-7d9f-fghij"): ("120m", "300Mi"),
            ("apps", "db-0"): ("400m", "2Gi"), ("kube-system", "coredns-1"): ("5m", "40Mi")}
        self.net_bytes = 1_000_000  # kubelet rx/tx counters; tests raise it to get a rate
        self.garbage_lists = False  # answer lists with HTML instead of JSON
        self.gone_kinds: set[str] = set()  # the next watch of these kinds answers HTTP 410
        self.watchers: list[tuple[str, asyncio.Queue]] = []
        self.summary_requests: list[str] = []
        self.watch_requests = 0
        self.list_requests = 0
        self.lists: dict[str, int] = {}
        self.watches: dict[str, int] = {}
        self.server: TestServer | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.server = TestServer(app)
        await self.server.start_server()
        return f"http://127.0.0.1:{self.server.port}"

    async def stop(self) -> None:
        self.drop_watches()
        if self.server:
            await self.server.close()
            self.server = None

    # -- test controls --

    def _bump(self, obj: dict[str, Any]) -> None:
        self.rv += 1
        obj.setdefault("metadata", {})["resourceVersion"] = str(self.rv)

    def _emit(self, kind: str, type_: str, obj: dict[str, Any]) -> None:
        for k, q in self.watchers:
            if k == kind:
                q.put_nowait({"type": type_, "object": copy.deepcopy(obj)})

    def add(self, kind: str, obj: dict[str, Any]) -> None:
        self._bump(obj)
        self.data[kind].append(obj)
        self._emit(kind, "ADDED", obj)

    def find(self, kind: str, ns: str | None, name: str) -> dict[str, Any]:
        return next(o for o in self.data[kind] if o["metadata"]["name"] == name and o["metadata"].get("namespace") == ns)

    def modify(self, kind: str, ns: str | None, name: str, fn: Callable[[dict[str, Any]], None]) -> None:
        o = self.find(kind, ns, name)
        fn(o)
        self._bump(o)
        self._emit(kind, "MODIFIED", o)

    def delete(self, kind: str, ns: str | None, name: str) -> None:
        o = self.find(kind, ns, name)
        self.data[kind].remove(o)
        self._bump(o)
        self._emit(kind, "DELETED", o)

    def bookmark(self) -> None:
        self.rv += 1
        for k, q in self.watchers:
            q.put_nowait({"type": "BOOKMARK", "object": {"kind": k, "metadata": {"resourceVersion": str(self.rv)}}})

    def error_gone(self) -> None:
        for _, q in self.watchers:
            q.put_nowait({"type": "ERROR", "object": {"kind": "Status", "code": 410, "reason": "Expired"}})

    def drop_watches(self) -> None:
        for _, q in self.watchers:
            q.put_nowait(None)

    def count(self, method: str = "GET", contains: str = "") -> int:
        return sum(1 for m, p, _ in self.requests if m == method and contains in p)

    # -- http --

    def _kind_of(self, path: str) -> tuple[str, str | None] | None:
        for kind, base in PATHS.items():
            head, _, tail = base.rpartition("/")
            if path == base:
                return kind, None
            if path.startswith(f"{head}/namespaces/") and path.endswith(f"/{tail}"):
                return kind, path[len(head) + len("/namespaces/"): -len(tail) - 1]
        return None

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        self.requests.append((request.method, path, dict(request.query)))
        if request.method != "GET":
            self.violations.append(f"{request.method} {path}")
            return web.json_response({"message": "read-only"}, status=405)
        if "secrets" in path or "/exec" in path:
            self.violations.append(f"GET {path}")
            return web.json_response({"message": "forbidden"}, status=403)
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"kind": "Status", "code": 401, "reason": "Unauthorized"}, status=401)
        if self.status_override:
            return web.json_response({"kind": "Status", "code": self.status_override}, status=self.status_override)
        if path == "/version":
            if self.version_status != 200:
                return web.json_response({"kind": "Status", "code": self.version_status}, status=self.version_status)
            return web.json_response({"gitVersion": "v1.99.0"})
        metric = self._metrics(path)
        if metric is not None:
            return metric
        hit = self._kind_of(path)
        if hit is None:
            return web.json_response({"kind": "Status", "code": 404}, status=404)
        kind, ns = hit
        if kind in self.not_served:
            return web.json_response({"kind": "Status", "code": 404, "reason": "NotFound"}, status=404)
        if kind in self.forbidden:
            return web.json_response({"kind": "Status", "code": 403, "reason": "Forbidden"}, status=403)
        q = request.query
        if q.get("watch"):
            return await self._watch(request, kind)
        if self.garbage_lists:
            return web.Response(text="<html>proxy error</html>", content_type="application/json")
        self.list_requests += 1
        self.lists[kind] = self.lists.get(kind, 0) + 1
        items = [o for o in self.data[kind] if ns is None or o["metadata"].get("namespace") == ns]
        if q.get("fieldSelector") == "type=Warning":
            items = [o for o in items if o.get("type") == "Warning"]
        return web.json_response({"kind": "List", "metadata": {"resourceVersion": str(self.rv)}, "items": copy.deepcopy(items)})

    def _metrics(self, path: str) -> web.Response | None:
        """metrics.k8s.io and the kubelet summary (through the API server proxy)."""
        if path == "/apis/metrics.k8s.io/v1beta1/nodes":
            kind = "nodes"
            body: Any = {"kind": "NodeMetricsList", "items": [
                {"metadata": {"name": n}, "usage": {"cpu": c, "memory": m}} for n, (c, m) in self.node_usage.items()]}
        elif path.startswith("/apis/metrics.k8s.io/v1beta1/") and path.endswith("/pods"):
            kind = "pods"
            only = path.split("/")[5] if "/namespaces/" in path else None
            body = {"kind": "PodMetricsList", "items": [
                {"metadata": {"namespace": ns, "name": n}, "containers": [{"name": "app", "usage": {"cpu": c, "memory": m}}]}
                for (ns, n), (c, m) in self.pod_usage.items() if only is None or ns == only]}
        elif path.startswith("/api/v1/nodes/") and path.endswith("/proxy/stats/summary"):
            kind = "summary"
            n = path.split("/")[4]
            self.summary_requests.append(n)
            body = {"node": {"nodeName": n, "startTime": "2098-12-20T00:00:00Z",
                             "fs": {"capacityBytes": 200 * 2**30, "usedBytes": 50 * 2**30},
                             "network": {"interfaces": [{"name": "eth0", "rxBytes": self.net_bytes, "txBytes": self.net_bytes // 2}]}}}
        else:
            return None
        st = self.metrics_status.get(kind)
        if st:
            return web.json_response({"kind": "Status", "code": st}, status=st)
        return web.json_response(copy.deepcopy(body))

    async def _watch(self, request: web.Request, kind: str) -> web.StreamResponse:
        self.watch_requests += 1
        self.watches[kind] = self.watches.get(kind, 0) + 1
        if kind in self.gone_kinds:
            self.gone_kinds.discard(kind)
            return web.json_response({"kind": "Status", "code": 410, "reason": "Expired"}, status=410)
        resp = web.StreamResponse(headers={"Content-Type": "application/json"})
        await resp.prepare(request)
        q: asyncio.Queue = asyncio.Queue()
        entry = (kind, q)
        self.watchers.append(entry)
        timeout = float(request.query.get("timeoutSeconds", 60))
        try:
            end = asyncio.get_running_loop().time() + timeout
            while True:
                left = end - asyncio.get_running_loop().time()
                if left <= 0:
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), left)
                except asyncio.TimeoutError:
                    break
                if ev is None:
                    request.transport.close() if request.transport else None
                    break
                await resp.write(json.dumps(ev).encode() + b"\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self.watchers.remove(entry)
        return resp
