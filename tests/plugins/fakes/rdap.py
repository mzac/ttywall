"""A fake IANA RDAP bootstrap file and registry RDAP server in one (synthetic data). Only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def record(name: str, expires: str | None = "2027-06-01T00:00:00Z", registrar: str = "Example Registrar Inc.",
           status: tuple[str, ...] = ("client transfer prohibited",), ns: tuple[str, ...] = ("ns1.example.net", "ns2.example.net")) -> dict[str, Any]:
    events = [{"eventAction": "registration", "eventDate": "2015-06-01T00:00:00Z"}]
    if expires:
        events.append({"eventAction": "expiration", "eventDate": expires})
    return {"objectClassName": "domain", "ldhName": name, "status": list(status), "events": events,
            "nameservers": [{"objectClassName": "nameserver", "ldhName": n.upper()} for n in ns],
            "entities": [{"objectClassName": "entity", "roles": ["registrar"],
                          "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["fn", {}, "text", registrar]]]}]}


class FakeRdap(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.domains: dict[str, dict[str, Any]] = {}
        self.tlds = ["com", "net"]
        self.raw: str | None = None
        self.status_override: dict[str, int] = {}   # path prefix -> HTTP status
        self.boot_raw: str | None = None
        self.redirects: dict[str, str] = {}         # domain -> path to redirect to (302)
        self.errors: dict[str, tuple[int, dict[str, str]]] = {}  # domain -> (status, headers), RFC 9083 error body
        self.agents: list[str] = []                 # User-Agent of every request

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        self.agents.append(request.headers.get("User-Agent", ""))
        if path == "/dns.json":
            if self.boot_raw is not None:
                return web.Response(text=self.boot_raw, content_type="application/json")
            return web.json_response({"version": "1.0", "services": [[self.tlds, [self.url.replace("http", "http") + "/rdap/"]]]})
        if path.startswith("/rdap/domain/"):
            name = path[len("/rdap/domain/"):]
            if name in self.status_override:
                return web.Response(status=self.status_override[name])
            if name in self.redirects:
                raise web.HTTPFound(self.redirects[name])
            if name in self.errors:
                st, hdr = self.errors[name]
                return web.json_response({"errorCode": st, "title": "Error", "description": ["The domain name requested has usage restrictions applied to it."]},
                                         status=st, headers=hdr, content_type="application/rdap+json")
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/rdap+json")
            if name not in self.domains:
                return web.json_response({"errorCode": 404}, status=404)
            return web.json_response(self.domains[name], content_type="application/rdap+json")
        if path.startswith("/moved/domain/"):  # target of a redirect
            return web.json_response(self.domains[path[len("/moved/domain/"):]], content_type="application/rdap+json")
        return web.json_response({"error": "not found"}, status=404)
