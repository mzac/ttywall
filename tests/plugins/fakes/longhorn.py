"""Fake Kubernetes API server serving the longhorn.io/v1beta2 lists (synthetic data, GET only)."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "synthetic-longhorn-token-1234"
GB = 1024 ** 3
NS = "longhorn-system"


def ts(t: float) -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def volume(name: str, pvc: str, robustness: str = "healthy", state: str = "attached", node: str = "node1") -> dict[str, Any]:
    return {"metadata": {"name": name, "namespace": NS},
            "spec": {"size": str(10 * GB), "numberOfReplicas": 3},
            "status": {"state": state, "robustness": robustness, "currentNodeID": node if state == "attached" else "",
                       "kubernetesStatus": {"pvcName": pvc, "namespace": "apps"}}}


def node(name: str, used_pct: float = 40, ready: bool = True, schedulable: bool = True) -> dict[str, Any]:
    return {"metadata": {"name": name, "namespace": NS},
            "spec": {"allowScheduling": True, "disks": {"disk-1": {"allowScheduling": True}}},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False",
                                       "reason": "" if ready else "KubernetesNodeNotReady"}],
                       "diskStatus": {"disk-1": {
                           "storageMaximum": 100 * GB, "storageAvailable": int(100 * GB * (100 - used_pct) / 100),
                           "conditions": [{"type": "Schedulable", "status": "True" if schedulable else "False",
                                           "reason": "" if schedulable else "DiskPressure"}]}}}}


def backup(name: str, vol: str, state: str, created: float, error: str = "") -> dict[str, Any]:
    return {"metadata": {"name": name, "namespace": NS, "labels": {"backup-volume": vol},
                         "creationTimestamp": ts(created)},
            "status": {"volumeName": vol, "state": state, "snapshotCreatedAt": ts(created),
                       "backupCreatedAt": ts(created) if state == "Completed" else "", "error": error}}


class FakeLonghorn(FakeBase):
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        super().__init__()
        h = 3600
        self.now = now
        self.data: dict[str, list[dict[str, Any]]] = {
            "volumes": [volume("pvc-aaa", "data"), volume("pvc-bbb", "db"), volume("pvc-ccc", "scratch", "unknown", "detached")],
            "nodes": [node("node1"), node("node2", 50)],
            "engines": [],
            "backups": [backup("backup-1", "pvc-aaa", "Completed", now - 5 * h),
                        backup("backup-2", "pvc-bbb", "Completed", now - 3 * h)],
            "backupvolumes": [{"metadata": {"name": "pvc-aaa"}, "status": {"lastBackupAt": ts(now - 5 * h)}},
                              {"metadata": {"name": "pvc-bbb"}, "status": {"lastBackupAt": ts(now - 3 * h)}}],
        }
        self.status: dict[str, int] = {}  # kind -> HTTP status answered instead
        self.raw: str | None = None
        self.token = TOKEN
        self.page: int | None = None  # answer this many items per page, with a continue token

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and re.fullmatch(rf"/apis/longhorn\.io/v1beta2/namespaces/{NS}/\w+", path) is not None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        kind = request.path.rsplit("/", 1)[-1]
        if self.status.get(kind):
            return web.Response(status=self.status[kind])
        if self.raw is not None:
            return web.Response(text=self.raw)
        if kind not in self.data or f"/namespaces/{NS}/" not in request.path:
            return web.Response(status=404)
        items = self.data[kind]
        start = int(request.query.get("continue") or 0)
        size = self.page or len(items) or 1
        chunk = items[start:start + size]
        meta = {"continue": str(start + size)} if start + size < len(items) else {}
        return web.json_response({"items": chunk, "metadata": meta})
