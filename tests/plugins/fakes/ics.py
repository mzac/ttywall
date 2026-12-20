"""A fake ICS feed server (synthetic events only). The feed address is a secret: the path carries a marker token."""

from __future__ import annotations

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "s3cr3t-feed-token"

ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//example//ttywall tests//EN
BEGIN:VTIMEZONE
TZID:Europe/Berlin
BEGIN:STANDARD
DTSTART:19701025T030000
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:19700329T020000
TZOFFSETFROM:+0100
TZOFFSETTO:+0200
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
UID:standup@example.com
DTSTAMP:20261201T000000Z
DTSTART;TZID=Europe/Berlin:20261214T090000
DTEND;TZID=Europe/Berlin:20261214T093000
RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR
EXDATE;TZID=Europe/Berlin:20261222T090000
SUMMARY:Team standup
END:VEVENT
BEGIN:VEVENT
UID:standup@example.com
RECURRENCE-ID;TZID=Europe/Berlin:20261221T090000
DTSTAMP:20261201T000000Z
DTSTART;TZID=Europe/Berlin:20261221T110000
DTEND;TZID=Europe/Berlin:20261221T113000
SUMMARY:Team standup (moved)
END:VEVENT
BEGIN:VEVENT
UID:maint@example.com
DTSTAMP:20261201T000000Z
DTSTART:20261219T140000Z
DTEND:20261219T160000Z
SUMMARY:Network maintenance window
END:VEVENT
BEGIN:VEVENT
UID:holiday@example.com
DTSTAMP:20261201T000000Z
DTSTART;VALUE=DATE:20261224
DTEND;VALUE=DATE:20261227
SUMMARY:Winter break
END:VEVENT
BEGIN:VEVENT
UID:over@example.com
DTSTAMP:20261201T000000Z
DTSTART:20261219T080000Z
DTEND:20261219T090000Z
SUMMARY:Already finished
END:VEVENT
BEGIN:VEVENT
UID:cancelled@example.com
DTSTAMP:20261201T000000Z
DTSTART:20261220T100000Z
DTEND:20261220T110000Z
STATUS:CANCELLED
SUMMARY:Cancelled meeting
END:VEVENT
BEGIN:VEVENT
UID:far@example.com
DTSTAMP:20261201T000000Z
DTSTART:20270301T100000Z
DTEND:20270301T110000Z
SUMMARY:Far away
END:VEVENT
BEGIN:VEVENT
UID:ctl@example.com
DTSTAMP:20261201T000000Z
DTSTART:20261220T180000Z
DTEND:20261220T190000Z
SUMMARY:Dinner\x1b[31m with\\nfriends
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n")


class FakeIcs(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.body: str | bytes = ICS
        self.status_override: int | None = None
        self.by_name: dict[str, str | int] = {}  # feed file name -> its own body, or a status to answer

    def feed_named(self, name: str) -> str:
        return f"{self.url}/cal/{TOKEN}/{name}.ics"

    @property
    def feed(self) -> str:
        return f"{self.url}/cal/{TOKEN}/basic.ics"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status_override:
            return web.Response(status=self.status_override)
        own = self.by_name.get(request.path.rsplit("/", 1)[-1].removesuffix(".ics"))
        if isinstance(own, int):
            return web.Response(status=own)
        if TOKEN not in request.path:
            return web.Response(status=404)
        body = own if own is not None else self.body
        return web.Response(body=body if isinstance(body, bytes) else body.encode(),
                            content_type="text/calendar")
