"""A fake GBFS system, 2.3 or 3.0: synthetic stations, example names only."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from aiohttp import web

# id, name, lat, lon, e-bikes, bikes, free docks, disabled bikes, disabled docks
STATIONS = [
    ["st-1", "Market Square", 45.00126, 1.0, 2, 3, 17, 0, 1],
    ["st-2", "Canal Bridge", 45.00279, 1.0, 0, 0, 19, 0, 0],
    ["st-3", "Old Library", 45.00378, 1.0, 3, 11, 13, 0, 0],
    ["st-4", "Station Road", 45.00504, 1.0, 2, 13, 0, 0, 0],
    ["st-5", "Tannery Yard", 45.00657, 1.0, 1, 8, 10, 2, 0],
    ["st-6", "Example Gate", 45.02, 1.0, 0, 4, 4, 0, 0],
]


class Fake:
    def __init__(self, version: str = "2.3", now=time.time) -> None:
        self.version, self.now = version, now
        self.stations = [list(s) for s in STATIONS]
        self.flags: dict[str, dict[str, Any]] = {}          # station id -> fields put over its status
        self.system: dict[str, Any] = {"license_id": "CC0-1.0"}
        self.ttl = 0
        self.age = 20
        self.key = ""                                       # a header X-Api-Key that must be sent
        self.status = 0                                     # answer every request with this status
        self.garbage = False
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.base = ""
        self.runner: web.AppRunner | None = None

    @property
    def v3(self) -> bool:
        return self.version.startswith("3")

    def _stamp(self, t: float) -> Any:
        return datetime.fromtimestamp(int(t), timezone.utc).isoformat() if self.v3 else int(t)

    def _name(self, text: str) -> Any:
        return [{"language": "en", "text": text}, {"language": "fr", "text": f"{text} (fr)"}] if self.v3 else text

    def _data(self, name: str) -> Any:
        if name == "gbfs":
            names = ["system_information", "station_information", "station_status", "vehicle_types"]
            feeds = [{"name": n, "url": f"{self.base}/{n}.json"} for n in names]
            return {"feeds": feeds} if self.v3 else {"en": {"feeds": feeds}}
        if name == "system_information":
            return {"system_id": "example", "name": self._name("Example Bikes"), "timezone": "UTC", **self.system}
        if name == "vehicle_types":
            return {"vehicle_types": [{"vehicle_type_id": "c", "form_factor": "bicycle", "propulsion_type": "human"},
                                      {"vehicle_type_id": "e", "form_factor": "bicycle",
                                       "propulsion_type": "electric_assist"}]}
        if name == "station_information":
            return {"stations": [{"station_id": s[0], "name": self._name(s[1]), "lat": s[2], "lon": s[3],
                                  "capacity": sum(s[4:]) } for s in self.stations]}
        if name == "station_status":
            word = "vehicles" if self.v3 else "bikes"
            rows = []
            for sid, _n, _a, _o, ebikes, bikes, docks, dead, bad in self.stations:
                rows.append({"station_id": sid, f"num_{word}_available": ebikes + bikes, f"num_{word}_disabled": dead,
                             "num_docks_available": docks, "num_docks_disabled": bad, "is_installed": True,
                             "is_renting": True, "is_returning": True, "last_reported": self._stamp(self.now() - 30),
                             "vehicle_types_available": [{"vehicle_type_id": "e", "count": ebikes},
                                                         {"vehicle_type_id": "c", "count": bikes}],
                             **self.flags.get(sid, {})})
            return {"stations": rows}
        raise web.HTTPNotFound()

    @property
    def violations(self) -> list[tuple[str, str]]:
        """Requests that are not reads: there must be none."""
        return [(m, p) for m, p, _ in self.requests if m not in ("GET", "HEAD")]

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append((request.method, request.path, dict(request.headers)))
        if self.key and request.headers.get("X-Api-Key") != self.key:
            return web.Response(status=401)
        if self.status:
            return web.Response(status=self.status)
        if self.garbage:
            return web.Response(text="<html>")
        name = request.match_info["name"]
        return web.json_response({"last_updated": self._stamp(self.now() - self.age), "ttl": self.ttl,
                                  "version": self.version, "data": self._data(name)})

    async def start(self) -> str:
        app = web.Application()
        app.router.add_route("*", "/{name}.json", self.handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{self.runner.addresses[0][1]}"
        return self.base + "/gbfs.json"

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()
