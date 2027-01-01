"""Fake museum services: The Met's search and object records and Cleveland's list, and their pictures (drawn here).
Invented works only. GET only."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase
from tests.plugins.fakes.picture import jpeg


class FakeMuseum(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status = 200
        self.met: dict[int, dict[str, Any]] = {}
        self.cleveland: list[dict[str, Any]] = []
        self.asked: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.body = jpeg(96, 64)

    def met_add(self, oid: int, **kw: Any) -> None:
        self.met[oid] = {"objectID": oid, "isPublicDomain": True, "title": f"Meadow number {oid}",
                         "artistDisplayName": "Edmond Vauclair", "artistPrefix": "", "objectDate": "1887",
                         "medium": "Oil on canvas", "department": "European Paintings", "objectName": "Painting",
                         "primaryImageSmall": f"{self.url}/img/met{oid}.jpg", "tags": [{"term": "Landscapes"}],
                         "measurements": [{"elementName": "Overall",
                                           "elementMeasurements": {"Width": 90.0, "Height": 60.0}}], **kw}

    def cleveland_add(self, oid: int, **kw: Any) -> None:
        self.cleveland.append({"id": oid, "share_license_status": "CC0", "title": f"Harbour number {oid}",
                               "creators": [{"name": "Ilse Korvanen", "description": "Ilse Korvanen (invented)"}],
                               "creation_date": "1924", "technique": "tempera on board", "type": "Painting",
                               "department": "Modern European Painting and Sculpture", "culture": ["Example"],
                               "description": "A harbour.",
                               "images": {"web": {"url": f"{self.url}/img/cle{oid}.jpg", "width": "900",
                                                  "height": "600"}}, **kw})

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        self.asked.append(request.path_qs)
        self.headers.append(dict(request.headers))
        if self.status != 200:
            return web.Response(status=self.status)
        if path == "/public/collection/v1.1/search":
            return web.json_response({"total": len(self.met), "objectIDs": list(self.met) or None})
        if path.startswith("/public/collection/v1/objects/"):
            record = self.met.get(int(path.rsplit("/", 1)[1]))
            return web.json_response(record) if record else web.Response(status=404)
        if path == "/api/artworks/":
            return web.json_response({"info": {"total": len(self.cleveland)}, "data": self.cleveland})
        if path.startswith("/img/"):
            return web.Response(body=self.body, content_type="image/jpeg")
        return web.Response(status=404)
