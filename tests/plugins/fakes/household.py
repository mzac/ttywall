"""A fake server for the calendar feeds of the ``household`` source. Each path carries a marker token, as the addresses
are secrets. Invented events only."""
from __future__ import annotations

from aiohttp import web

from tests.plugins.fakes.base import FakeBase
from tests.plugins.fakes.schoolday import ics

TOKEN = "s3cr3t-household-token"


class FakeFeeds(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.bodies = {
            "bins": ics(("b1", "20261112", "20261113", "Paper and card collection"),
                        ("b2", "20261119", "20261120", "Garden waste")),
            "events": ics(("e1", "20261112T163000Z", "20261112T173000Z", "Swimming (Nora)"),
                          ("e2", "20261115T123000Z", "20261115T133000Z", "Grandma comes for lunch")),
            "dinner": ics(("d1", "20261111", "20261112", "Soup from the feed")),
        }
        self.status = 200

    def feed_url(self, kind: str) -> str:
        return f"{self.url}/cal/{TOKEN}/{kind}.ics"

    def secrets(self) -> dict[str, str]:
        return {f"{k}_url": self.feed_url(k) for k in self.bodies}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        kind = request.path.rsplit("/", 1)[-1].removesuffix(".ics")
        if TOKEN not in request.path or kind not in self.bodies:
            return web.Response(status=404)
        if self.status != 200:
            return web.Response(status=self.status)
        return web.Response(text=self.bodies[kind], content_type="text/calendar")
