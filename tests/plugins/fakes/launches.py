"""Fake Launch Library 2 with invented launches (the sites sit in open ocean). GET only."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

PREFIX = "/2.3.0"


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def launch(ident: str, net: float, rocket: str, mission: str, *, status: int = 1, precision: str = "MIN",
           provider: tuple[str, str] = ("Example Launch Company", "ELC"), site: str = "Example Island Spaceport",
           pad: str = "Pad 2", lat: float = 12.0, lon: float = -36.0, crew: int = 0, window: float = 2700,
           timeline: bool = False) -> dict[str, Any]:
    stages = [{"launch_crew": [{"role": "x"}] * crew}] if crew else []
    return {
        "id": ident, "name": f"{rocket} | {mission}", "status": {"id": status, "abbrev": "x"},
        "net": iso(net), "net_precision": {"abbrev": precision},
        "window_start": iso(net), "window_end": iso(net + window), "probability": 80,
        "image": {"image_url": "https://example.com/never-fetched.jpg"},
        "launch_service_provider": {"name": provider[0], "abbrev": provider[1],
                                    "logo": {"image_url": "https://example.com/logo.png"}},
        "rocket": {"configuration": {"name": rocket}, "spacecraft_stage": stages},
        "mission": {"name": mission, "type": "Earth observation", "description": "An invented satellite.",
                    "orbit": {"name": "Sun-synchronous orbit"}},
        "pad": {"name": pad, "latitude": lat, "longitude": lon, "location": {"name": site}},
        "timeline": [{"type": {"abbrev": "Prop Load"}, "relative_time": "-PT50M"},
                     {"type": {"abbrev": "Liftoff"}, "relative_time": "P0D"},
                     {"type": {"abbrev": "SECO-1"}, "relative_time": "PT9M30S"},
                     {"type": {"abbrev": "bad"}, "relative_time": "soon"}] if timeline else [],
    }


def feed(now: float) -> list[dict[str, Any]]:
    return [
        launch("a", now + 2537, "Kestrel 9", "Tern-4", timeline=True),
        launch("b", now + 61200, "Aurora II", "Lighthouse 12", provider=("Northern Example Lines", "NEL"),
               site="North Skerry Range", pad="Pad A", lat=62.0, lon=-5.0),
        launch("c", now + 3 * 86400, "Minnow", "Smallsat Ride 3", status=8, site="Coral Point", lat=-12.0, lon=98.0),
        launch("d", now + 9 * 86400, "Vela Heavy", "Lantern", status=2, precision="DAY", crew=3,
               site="Albatross Atoll", lat=19.0, lon=-168.0),
    ]


class FakeLaunches(FakeBase):
    def __init__(self, now: float) -> None:
        super().__init__()
        self.status = 200                  # anything else: every answer is that status
        self.body: Any = None              # raw text instead of the feed
        self.rows = feed(now)
        self.queries: list[str] = []       # of every answered request
        self.auth: list[str] = []
        self.agents: list[str] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path == PREFIX + "/launches/upcoming/"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.agents.append(request.headers.get("User-Agent", ""))
        self.auth.append(request.headers.get("Authorization", ""))
        if self.status != 200:
            return web.Response(status=self.status, headers={"Retry-After": "600"} if self.status == 429 else {})
        self.queries.append(request.query_string)
        if self.body is not None:
            return web.Response(text=self.body)
        return web.json_response({"count": len(self.rows), "results": self.rows})

    @property
    def api_url(self) -> str:
        return self.url + PREFIX
