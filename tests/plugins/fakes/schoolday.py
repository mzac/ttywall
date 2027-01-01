"""A fake server for the ``schoolday`` source's holiday calendar: one ICS feed whose path carries a marker token, as the
address is a secret. Synthetic holidays only."""
from __future__ import annotations

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "s3cr3t-holiday-token"


def ics(*events: tuple[str, str, str, str]) -> str:
    """``(uid, start, end, title)``; a start of 8 digits is an all-day event."""
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//example//ttywall tests//EN"]
    for uid, start, end, title in events:
        kind = ";VALUE=DATE" if len(start) == 8 else ""
        out += ["BEGIN:VEVENT", f"UID:{uid}@example.com", "DTSTAMP:20261001T000000Z", f"DTSTART{kind}:{start}",
                f"DTEND{kind}:{end}", f"SUMMARY:{title}", "END:VEVENT"]
    return "\r\n".join([*out, "END:VCALENDAR", ""])


class FakeHolidays(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.body = ics(("autumn", "20261109", "20261111", "Autumn break"),
                        ("evening", "20261112T180000Z", "20261112T200000Z", "Parents' evening"))
        self.status = 200

    @property
    def feed_url(self) -> str:
        return f"{self.url}/cal/{TOKEN}/holidays.ics"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if TOKEN not in request.path:
            return web.Response(status=404)
        if self.status != 200:
            return web.Response(status=self.status)
        return web.Response(text=self.body, content_type="text/calendar")
