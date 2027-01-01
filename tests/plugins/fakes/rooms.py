"""A fake server for the ``rooms`` source: one ICS feed per room (the path carries a marker token, as the address is
a secret) and a frab ``schedule.json``. Synthetic rooms, events and people only."""
from __future__ import annotations

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "s3cr3t-room-token"


def ics(*events: tuple[str, str, str, str]) -> str:
    """``(uid, start, end, title)``; a start of 8 digits is an all-day event."""
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//example//ttywall tests//EN"]
    for uid, start, end, title in events:
        kind = ";VALUE=DATE" if len(start) == 8 else ""
        out += ["BEGIN:VEVENT", f"UID:{uid}@example.com", "DTSTAMP:20261201T000000Z", f"DTSTART{kind}:{start}",
                f"DTEND{kind}:{end}", f"SUMMARY:{title}", "END:VEVENT"]
    return "\r\n".join([*out, "END:VCALENDAR", ""])


def talk(date: str, duration: str, room: str, title: str, track: str | None = None, who: str = "") -> dict:
    return {"guid": f"{room}-{date}", "date": date, "duration": duration, "room": room, "title": title,
            "track": track, "persons": [{"public_name": who, "biography": "never shown"}] if who else []}


# two days across the end of summer time (Europe/Berlin, 2026-10-25); "Lightning talks" moved from Hall A to Hall B
SCHEDULE = {"schedule": {"version": "1.2", "base_url": "https://talks.example.com/conf/schedule/", "conference": {
    "title": "ExampleConf 2026", "time_zone_name": "Europe/Berlin",
    "rooms": [{"name": "Hall A"}, {"name": "Hall B"}, {"name": "Lab"}],
    "days": [
        {"date": "2026-10-24", "rooms": {
            "Hall A": [talk("2026-10-24T10:00:00+02:00", "01:00", "Hall A", "Opening", "Main", "Ada Example")],
            "Hall B": [talk("2026-10-24T11:00:00+02:00", "00:45", "Hall B", "Lightning talks", "Community")]}},
        {"date": "2026-10-25", "rooms": {
            "Hall A": [talk("2026-10-25T01:30:00+02:00", "02:00", "Hall A", "Night hack", "Community")],
            "Hall B": [talk("2026-10-25T11:00:00+01:00", "1:00", "Hall B", "Closing", "Main", "Bo Sample"),
                       {"title": "broken", "date": "soon", "duration": "x"}]}},
    ]}}}


class FakeRooms(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.feeds: dict[str, str] = {}
        self.status: dict[str, int] = {}        # feed name -> HTTP status
        self.schedule: object = SCHEDULE
        self.schedule_status = 200

    def url_of(self, room: str) -> str:
        return f"{self.url}/cal/{TOKEN}/{room}.ics"

    @property
    def schedule_url(self) -> str:
        return f"{self.url}/conf/schedule/export/schedule.json"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path.endswith("/schedule.json"):
            if self.schedule_status != 200:
                return web.Response(status=self.schedule_status)
            if isinstance(self.schedule, str):
                return web.Response(text=self.schedule)
            return web.json_response(self.schedule)
        name = request.path.rsplit("/", 1)[-1].removesuffix(".ics")
        if TOKEN not in request.path or name not in self.feeds:
            return web.Response(status=404)
        if self.status.get(name, 200) != 200:
            return web.Response(status=self.status[name])
        return web.Response(text=self.feeds[name], content_type="text/calendar")
