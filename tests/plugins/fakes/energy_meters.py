"""Fake Fronius Solar API and Shelly meters (synthetic data). Only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeFronius(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status = 200
        self.raw: str | None = None
        self.code = 0
        self.site: dict[str, Any] = {"P_PV": 3200.0, "P_Grid": -400.0, "P_Load": -2000.0, "P_Akku": -800.0,
                                     "E_Day": 18400.0, "rel_SelfConsumption": 82.5, "rel_Autonomy": 100.0, "Mode": "bidirectional"}
        self.soc: float | None = 82.0

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path != "/solar_api/v1/GetPowerFlowRealtimeData.fcgi":
            return web.Response(status=404)
        if self.status != 200:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        inv = {"1": {"P": 3200.0, "E_Day": 18400.0, **({"SOC": self.soc} if self.soc is not None else {})}}
        return web.json_response({"Head": {"Status": {"Code": self.code, "Reason": "synthetic", "UserMessage": ""}},
                                  "Body": {"Data": {"Site": self.site, "Inverters": inv, "Version": "12"}}})


class FakeShelly(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status = 200
        self.raw: str | None = None
        self.power = 1250.5
        self.password = ""  # login when set: basic on /status, digest (SHA-256) on /rpc
        self.algorithm = "SHA-256"
        self.nonce = "synthetic-nonce-1"
        self.total = 5_000_000.0  # lifetime counters in Wh: taken from the grid (or produced), and returned
        self.returned = 800_000.0
        self.counters = True  # False: a meter without EMData
        self.seen: list[str] = []  # Authorization headers received

    def _digest_ok(self, request: web.Request) -> bool:
        import hashlib
        from urllib.request import parse_http_list, parse_keqv_list
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Digest "):
            return False
        a = parse_keqv_list(parse_http_list(auth[len("Digest "):]))
        if a.get("nonce") != self.nonce or a.get("username") != "admin":
            return False
        h = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
        ha1, ha2 = h(f"admin:shellypro-synthetic:{self.password}"), h(f"GET:{a.get('uri')}")
        return (a.get("uri") == request.path_qs
                and a.get("response") == h(f"{ha1}:{self.nonce}:{a.get('nc')}:{a.get('cnonce')}:auth:{ha2}"))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status != 200:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        p = request.path
        if "Authorization" in request.headers:
            self.seen.append(request.headers["Authorization"])
        if p.startswith("/rpc/") and self.password and not self._digest_ok(request):
            return web.Response(status=401, headers={"WWW-Authenticate": (
                f'Digest qop="auth", realm="shellypro-synthetic", nonce="{self.nonce}", algorithm={self.algorithm}')})
        if p == "/rpc/EMData.GetStatus" and self.counters:
            return web.json_response({"id": 0, "total_act": self.total, "total_act_ret": self.returned})
        if p == "/rpc/EM1Data.GetStatus" and self.counters:
            return web.json_response({"id": 0, "total_act_energy": self.total, "total_act_ret_energy": self.returned})
        if p == "/rpc/EM.GetStatus":
            return web.json_response({"id": int(request.query.get("id", 0)), "a_act_power": 400.0, "b_act_power": 300.0,
                                      "c_act_power": 550.5, "total_act_power": self.power})
        if p == "/rpc/EM1.GetStatus":
            return web.json_response({"id": 0, "act_power": self.power})
        if p == "/status":
            if self.password:
                import base64
                if request.headers.get("Authorization") != "Basic " + base64.b64encode(f"admin:{self.password}".encode()).decode():
                    return web.Response(status=401)
            half = {"total": self.total / 2, "total_returned": self.returned / 2} if self.counters else {}
            return web.json_response({"emeters": [{"power": self.power / 2, **half}, {"power": self.power / 2, **half},
                                                  {"power": 0.0, **({"total": 0.0, "total_returned": 0.0} if self.counters else {})}]})
        return web.Response(status=404)


class FakeEnphase(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status = 200
        self.raw: str | None = None
        self.token = ""  # bearer token required when set
        self.eim = True
        self.pv = 2400.0
        self.ct = True  # consumption CT clamps installed

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path != "/production.json":
            return web.Response(status=404)
        if self.token and request.headers.get("Authorization") != "Bearer " + self.token:
            return web.Response(status=401)
        if self.status != 200:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        prod = [{"type": "inverters", "activeCount": 10, "wNow": self.pv - 50, "whLifetime": 9000000}]
        if self.eim:
            prod.append({"type": "eim", "activeCount": 1, "measurementType": "production", "wNow": self.pv, "whToday": 11200.0})
        return web.json_response({"production": prod, "consumption": [
            {"type": "eim", "activeCount": int(self.ct), "measurementType": "total-consumption", "wNow": 900.0, "whToday": 8400.0},
            {"type": "eim", "activeCount": int(self.ct), "measurementType": "net-consumption", "wNow": -1500.0, "whToday": 0}]})
