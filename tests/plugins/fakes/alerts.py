"""A fake Alertmanager (/api/v2/alerts) and Prometheus/vmalert (/api/v1/alerts). Synthetic data; only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeAlerts(FakeBase):
    def __init__(self, token: str | None = "synthetic-alerts-token-0001", user: str | None = None,
                 password: str | None = None) -> None:
        super().__init__()
        self.token, self.user, self.password = token, user, password
        self.alerts: list[dict[str, Any]] = []
        self.raw: str | None = None
        self.status_override: int | None = None
        self.seq = 0

    def fire(self, name: str, severity: str = "critical", instance: str = "node1.example.net:9100",
             summary: str = "", silenced: bool = False, inhibited: bool = False, state: str = "firing",
             starts: str = "2026-12-17T11:30:00.123456789Z", **labels: str) -> str:
        self.seq += 1
        fp = f"fp{self.seq:04d}"
        lab = {"alertname": name, "instance": instance, **({"severity": severity} if severity else {}), **labels}
        self.alerts.append({"labels": lab, "annotations": {"summary": summary} if summary else {}, "startsAt": starts,
                            "fingerprint": fp, "state": state,
                            "status": {"state": "suppressed" if (silenced or inhibited) else "active",
                                       "silencedBy": ["sil1"] if silenced else [],
                                       "inhibitedBy": ["inh1"] if inhibited else []}})
        return fp

    def resolve(self, fp: str) -> None:
        self.alerts = [a for a in self.alerts if a["fingerprint"] != fp]

    def _authorised(self, request: web.Request) -> bool:
        if self.token is not None and request.headers.get("Authorization") == f"Bearer {self.token}":
            return True
        if self.user is not None:
            import base64

            want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            return request.headers.get("Authorization") == want
        return self.token is None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if not self._authorised(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/api/v2/alerts":
            return web.json_response([{k: v for k, v in a.items() if k != "state"} for a in self.alerts])
        if request.path == "/api/v1/alerts":
            rows = [{"labels": a["labels"], "annotations": a["annotations"], "state": a["state"],
                     "activeAt": a["startsAt"], "value": "1e+00"} for a in self.alerts]
            return web.json_response({"status": "success", "data": {"alerts": rows}})
        return web.json_response({"error": "not found"}, status=404)
