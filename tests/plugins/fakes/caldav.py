"""Fake CalDAV and Home Assistant calendar servers (synthetic events only). Only PROPFIND/REPORT/GET are allowed."""

from __future__ import annotations

import base64
import json
from xml.sax.saxutils import escape

from aiohttp import web

from tests.plugins.fakes.base import FakeBase
from tests.plugins.fakes.ics import ICS

USER, PASSWORD = "alice", "app-p4ssword"


def one(uid: str, summary: str, start: str, end: str, extra: str = "") -> str:
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//example//t//EN\r\nBEGIN:VEVENT\r\n"
            f"UID:{uid}\r\nDTSTAMP:20261201T000000Z\r\nDTSTART:{start}\r\nDTEND:{end}\r\n{extra}SUMMARY:{summary}\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n")


OBJECTS = [
    one("a@example.com", "Dentist", "20261219T140000Z", "20261219T150000Z"),
    one("b@example.com", "Board games", "20261220T180000Z", "20261220T200000Z"),
    one("c@example.com", "Daily", "20261214T080000Z", "20261214T081500Z", "RRULE:FREQ=DAILY\r\n"),
]


class FakeCalDav(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.objects: list[str] = list(OBJECTS)
        self.status = 207
        self.raw: bytes | None = None
        self.bodies: list[bytes] = []

    def allowed(self, method: str, path: str) -> bool:
        return method in ("PROPFIND", "REPORT", "GET")

    @property
    def calendar(self) -> str:
        return f"{self.url}/dav/calendars/alice/home/"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        want = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if request.headers.get("Authorization") != want:
            return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="x"'})
        if request.method != "REPORT":
            return web.Response(status=405)
        self.bodies.append(await request.read())
        if self.status != 207:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(body=self.raw, status=207, content_type="application/xml")
        resp = "".join(
            f"<d:response><d:href>/dav/{n}.ics</d:href><d:propstat><d:prop><c:calendar-data>{escape(o)}"
            "</c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            for n, o in enumerate(self.objects))
        body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                + resp + "</d:multistatus>")
        return web.Response(body=body.encode(), status=207, content_type="application/xml")


TOKEN = "ha-t0ken"


class FakeHaCalendar(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.events = [
            {"summary": "Trash day", "start": {"date": "2026-12-21"}, "end": {"date": "2026-12-22"}, "uid": "t1"},
            {"summary": "Piano", "start": {"dateTime": "2026-12-19T17:00:00+01:00"},
             "end": {"dateTime": "2026-12-19T18:00:00+01:00"}, "uid": "p1"},
            {"summary": "Long ago", "start": {"dateTime": "2026-12-01T17:00:00+00:00"},
             "end": {"dateTime": "2026-12-01T18:00:00+00:00"}},
            {"summary": "broken", "start": "nonsense"},
        ]
        self.status = 200
        self.prefix = ""  # "/core" behind the Supervisor proxy

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        if self.status != 200:
            return web.Response(status=self.status)
        name = request.path.removeprefix(self.prefix + "/api/calendars/")
        if name != "calendar.family" or "start" not in request.query or "end" not in request.query:
            return web.Response(status=404)
        return web.Response(text=json.dumps(self.events), content_type="application/json")
