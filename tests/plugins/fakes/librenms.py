"""A fake LibreNMS /api/v0 (synthetic data: fixtures/librenms.json). Only GET is allowed."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "librenms.json"


class FakeLibreNMS(FakeBase):
    def __init__(self, token: str = "synthetic-nms-token-0001") -> None:
        super().__init__()
        self.token = token
        self.data: dict[str, Any] = json.loads(FIXTURE.read_text())
        self.raw: str | None = None  # answer every request with this text (malformed answers)
        self.status_override: int | None = None
        self.alert_seq = 100

    # -- test controls --
    def alert(self, device_id: int, rule: str, severity: str = "critical", acked: bool = False,
              note: str = "", timestamp: str = "2026-12-17 11:30:00") -> int:
        self.alert_seq += 1
        # the shape of LibreNMS' list_alerts: the alert's key is "id", numbers often arrive as strings
        self.data["alerts"].append({"id": str(self.alert_seq), "device_id": str(device_id), "rule_id": "7", "name": rule,
                                    "state": 2 if acked else 1, "severity": severity, "note": note,
                                    "timestamp": timestamp, "hostname": f"h{device_id}.example.com"})
        return self.alert_seq

    def clear_alert(self, alert_id: int) -> None:
        self.data["alerts"] = [a for a in self.data["alerts"] if a["id"] != str(alert_id)]

    def device(self, device_id: int) -> dict[str, Any]:
        return next(d for d in self.data["devices"] if d["device_id"] == device_id)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-Auth-Token") != self.token:
            return web.json_response({"message": "Unauthenticated."}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        path, q = request.path, request.query
        d = self.data
        if path == "/api/v0/alerts":
            want = int(q.get("state", "1"))
            rows = [a for a in d["alerts"] if a["state"] == want]
            return web.json_response({"status": "ok", "count": len(rows), "alerts": copy.deepcopy(rows)})
        if path == "/api/v0/devices":
            return web.json_response({"status": "ok", "count": len(d["devices"]), "devices": copy.deepcopy(d["devices"])})
        if path == "/api/v0/ports":
            return web.json_response({"status": "ok", "count": len(d["ports"]), "ports": copy.deepcopy(d["ports"])})
        if path == "/api/v0/system":
            return web.json_response({"status": "ok", "system": d["system"]})
        return web.json_response({"status": "error", "message": "not found"}, status=404)
