"""A fake PSK Reporter retrieval API (synthetic callsigns and grid squares). GET only."""

from __future__ import annotations

from aiohttp import web

from tests.plugins.fakes.base import FakeBase
from tests.plugins.harness import T0

ME = "N0CALL"


def report(sender: str, receiver: str, *, ago: int, hz: int, sender_grid: str = "JJ00aa",
           receiver_grid: str = "JJ00aa", mode: str = "FT8", snr: str = "-12") -> str:
    return (f'<receptionReport receiverCallsign="{receiver}" receiverLocator="{receiver_grid}" '
            f'senderCallsign="{sender}" senderLocator="{sender_grid}" frequency="{hz}" '
            f'flowStartSeconds="{int(T0) - ago}" mode="{mode}" isSender="1" sNR="{snr}" />')


def document(*reports: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<receptionReports currentSeconds="%d">\n' % int(T0)
            + "\n".join(reports) + "\n</receptionReports>\n")


XML = document(
    report(ME, "X1TEST", ago=60, hz=14_074_500, receiver_grid="JJ55aa", snr="-8"),
    report(ME, "X1TEST", ago=600, hz=14_074_500, receiver_grid="JJ55aa", snr="-20"),  # older, same band
    report(ME, "X2TEST/P", ago=120, hz=7_074_900, receiver_grid="KK00aa00", mode="FT4"),
    report(ME, "X3TEST", ago=300, hz=14_075_100, receiver_grid=""),
    report("X4TEST", ME, ago=30, hz=14_074_200, sender_grid="IJ99aa", snr="3"),
    report("X5TEST", "X6TEST", ago=30, hz=14_074_200),  # somebody else's
    report(ME, "X7TEST", ago=7000, hz=14_074_200),      # older than the window
)


class FakePskReporter(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.xml = XML
        self.status = 200
        self.location = ""

    def count(self) -> int:
        return sum(1 for _, p in self.requests if p.split("?")[0] == "/query")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path != "/query":
            return web.Response(status=404)
        if self.status != 200:
            return web.Response(status=self.status, headers={"Location": self.location} if self.location else {})
        return web.Response(text=self.xml, content_type="text/xml")
