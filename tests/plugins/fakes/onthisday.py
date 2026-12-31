"""Fake "On this day" feed with invented events of an invented town. GET only."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

PREFIX = "/feed/onthisday"
ETAG = 'W/"synthetic-1"'

FEED: dict[str, list[dict[str, Any]]] = {
    # newest first, as the real feed
    "selected": [
        {"year": 2004, "text": "The Exampleton tramway opens its second line, from the harbour to the observatory."},
        {"year": 1957, "text": "The first radio telescope of Exampleton hears its first signal from the Sun."},
        {"year": 1931, "text": "World War example: a battle is fought near Exampleton and many are killed."},
        {"year": 1883, "text": "The night train from Exampleton to the coast leaves on its first journey."},
        {"year": 1650, "text": "The town library opens with three hundred books and one very old globe."},
        {"year": 1204, "text": "A charter gives Exampleton the right to hold a market on Fridays."},
    ],
    "events": [
        {"year": 1957, "text": "The first radio telescope of Exampleton hears its first signal from the Sun."},
        {"year": -44, "text": "Surveyors lay out the first road across the Example valley."},
    ],
    "births": [{"year": 1895, "text": "Ada Example, clockmaker"}, {"year": 1790, "text": "Jon Sample, map maker"}],
    "deaths": [{"year": 1920, "text": "Eve Example, gardener"}],
    "holidays": [{"text": "Town Library Day"}, {"text": "Christian feast day:\nSaint Example\nSaint Sample"}],
}


class FakeOnThisDay(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status = 200                  # anything else: every answer is that status
        self.body: Any = None              # raw text instead of the feed
        self.etag = ""
        self.cache_control = ""
        self.feed = {k: list(v) for k, v in FEED.items()}
        self.days: list[tuple[str, str]] = []      # (type, MM/DD) of every answered request
        self.agents: list[str] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path.startswith(PREFIX + "/")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.agents.append(request.headers.get("User-Agent", ""))
        if self.status != 200:
            return web.Response(status=self.status, headers={"Retry-After": "600"} if self.status == 429 else {})
        kind, month, day = request.path[len(PREFIX) + 1:].split("/")
        self.days.append((kind, f"{month}/{day}"))
        headers = {}
        if self.etag:
            headers["ETag"] = self.etag
            if request.headers.get("If-None-Match") == self.etag:
                return web.Response(status=304, headers=headers)
        if self.cache_control:
            headers["Cache-Control"] = self.cache_control
        if self.body is not None:
            return web.Response(text=self.body, headers=headers)
        entries = [{**e, "pages": []} for e in self.feed[kind]]
        return web.json_response({kind: entries}, headers=headers)

    @property
    def feed_url(self) -> str:
        return self.url + PREFIX
