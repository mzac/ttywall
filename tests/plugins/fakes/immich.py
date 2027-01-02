"""Fake Immich server (synthetic ids, names and generated pictures only) answering as v3.4 or v4.0, as far as the
plugin may ask. Anything outside the read-only requests is a ``violation`` and answered 500; a search without an
album (and not asking for favourites only) or without ``visibility = timeline`` is one too (a real server would then
answer with archived and hidden photos, or the whole library). ``library`` holds assets that are in no album, a
partner's favourites among them (``isFavorite`` false in the answer, as the real server maps them)."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.photofakes import picture
from tests.plugins.fakes.base import FakeBase

KEY = "SYNTHETIC-IMMICH-KEY-0001"
READ_KEY = ["album.read", "asset.read", "asset.view"]
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-8[0-9a-f]{3}-[0-9a-f]{12}"
VERSIONS = {"3.4": (3, 4, 3), "4.0": (4, 0, 1)}
FILE_NAME = "SECRET-FILENAME-holiday.jpg"
FILE_PATH = "/usr/src/app/upload/SECRET-PATH/holiday.jpg"
LATITUDE = 45.987654
ALBUM_NAME = "SECRET-ALBUM-NAME"


def uid(n: int, kind: int = 0) -> str:
    return f"{n:08x}-{kind:04x}-4000-8000-{n:012x}"


def asset(n: int, **kw: Any) -> dict[str, Any]:
    """An asset as the server answers it, with everything a plugin must not keep."""
    day = f"2025-{1 + n % 12:02d}-{1 + n % 27:02d}T12:00:00.000Z"
    out = {"id": uid(n, 1), "type": "IMAGE", "visibility": "timeline", "isArchived": False, "isTrashed": False,
           "isOffline": False, "isFavorite": False, "width": 1440, "height": 960, "fileCreatedAt": day,
           "localDateTime": day, "createdAt": f"2026-01-01T00:{n // 60 % 60:02d}:{n % 60:02d}.000Z", "updatedAt": day,
           "originalFileName": FILE_NAME, "originalPath": FILE_PATH, "ownerId": uid(9, 9), "checksum": "c2VjcmV0",
           "exifInfo": {"latitude": LATITUDE, "longitude": -73.5, "city": "SECRET-CITY"}}
    out.update(kw)
    return out


class FakeImmich(FakeBase):
    def __init__(self, version: str = "4.0") -> None:
        super().__init__()
        self.version = VERSIONS.get(version) or tuple(int(x) for x in version.split("."))
        self.permissions = list(READ_KEY)
        self.albums: dict[str, dict[str, Any]] = {}
        self.page_limit = 1000
        self.searches: list[dict[str, Any]] = []
        self.pictures: dict[str, tuple[bytes, str]] = {}
        self.status: dict[str, int] = {}      # path -> forced status
        self.raw: str | None = None
        self.library: list[dict[str, Any]] = []             # assets outside any album
        self.partners: set[str] = set()                     # ids found by a favourites search, but another user's
        self.memories: dict[str, list[dict[str, Any]]] = {}  # date -> memories
        self.memory_queries: list[dict[str, str]] = []

    def add_album(self, n: int, assets: list[dict[str, Any]], name: str = ALBUM_NAME) -> str:
        aid = uid(n, 2)
        self.albums[aid] = {"name": name, "assets": list(assets), "stamp": 1}
        return aid

    def change(self, aid: str, assets: list[dict[str, Any]]) -> None:
        self.albums[aid]["assets"] = list(assets)
        self.albums[aid]["stamp"] += 1

    def allowed(self, method: str, path: str) -> bool:
        if method == "POST":
            return path == "/api/search/metadata"
        return method == "GET" and re.fullmatch(
            rf"/api/(server/version|api-keys/me|albums|memories|albums/{UUID}|assets/{UUID}/thumbnail)", path) is not None

    def _album(self, aid: str) -> dict[str, Any]:
        a = self.albums[aid]
        stamp = f"2026-02-01T00:00:{a['stamp']:02d}.000Z"
        out = {"id": aid, "albumName": a["name"], "assetCount": len(a["assets"]), "updatedAt": stamp,
               "lastModifiedAssetTimestamp": stamp, "shared": False, "description": "SECRET-DESCRIPTION",
               "albumUsers": [{"user": {"email": "someone@example.com"}}]}
        if self.version[0] >= 4:
            out["description"] = None
        return out

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        if not self.allowed(request.method, path):
            return web.json_response({"message": "not for a viewer"}, status=500)
        if path in self.status:
            return web.json_response({"message": "SECRET-ERROR-BODY"}, status=self.status[path])
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if path == "/api/server/version":
            body = dict(zip(("major", "minor", "patch"), self.version), prerelease=None)
            if self.version[0] >= 4:
                body["featureLevel"] = 1
            return web.json_response(body)
        if request.headers.get("x-api-key") != KEY:
            return web.json_response({"message": "Invalid API key"}, status=401)
        if path == "/api/api-keys/me":
            return web.json_response({"id": uid(1, 7), "name": "wall", "permissions": self.permissions})
        need = ("asset.view" if "/assets/" in path else "asset.read" if "/search/" in path
                else "memory.read" if path == "/api/memories" else "album.read")
        if need not in self.permissions and "all" not in self.permissions:
            return web.json_response({"message": f"Missing required permission: {need}"}, status=403)
        if path == "/api/memories":
            query = dict(request.query)
            self.memory_queries.append(query)
            if set(query) != {"for", "type"} or query["type"] != "on_this_day":
                self.violations.append((request.method, request.path_qs))
                return web.json_response({}, status=500)
            return web.json_response(self.memories.get(query["for"], []))
        if path == "/api/albums":
            return web.json_response([self._album(a) for a in self.albums])
        if path.startswith("/api/albums/"):
            aid = path.rsplit("/", 1)[1]
            if aid not in self.albums:
                return web.json_response({"message": "Not found or no album.read access"}, status=400)
            return web.json_response(self._album(aid))
        if path == "/api/search/metadata":
            return await self._search(request)
        aid = path.split("/")[3]
        if dict(request.query) != {"size": "preview", "edited": "true"}:
            self.violations.append((request.method, request.path_qs))
            return web.json_response({}, status=500)
        if aid in self.pictures:
            data, ctype = self.pictures[aid]
        else:
            if not any(x["id"] == aid for x in self._everything()):
                return web.json_response({"message": "Not found"}, status=400)
            data, ctype = picture(int(aid[-12:], 16)), "image/jpeg"
        return web.Response(body=data, content_type=ctype)

    def _everything(self) -> list[dict[str, Any]]:
        out = list(self.library) + [x for a in self.albums.values() for x in a["assets"]]
        return out + [x for day in self.memories.values() for m in day for x in m["assets"]]

    async def _search(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.searches.append(body)
        flt = body.get("filter") or {}
        ids = (flt.get("albumIds") or {}).get("any") or []
        confined = bool(ids) or flt.get("isFavorite") == {"eq": True}
        if set(body) - {"filter", "orderBy", "size", "cursor"} or not confined \
                or flt.get("visibility") != {"eq": "timeline"}:
            self.violations.append(("POST", "search without album or timeline filter"))
            return web.json_response({}, status=500)
        if any(i not in self.albums for i in ids):
            return web.json_response({"message": "Not found or no album.read access"}, status=400)
        pool = [a for i in ids for a in self.albums[i]["assets"]] if ids else \
            [a for a in self._everything() if a["isFavorite"] or a["id"] in self.partners]
        found = {a["id"]: a for a in pool}
        rows = sorted(found.values(), key=lambda a: a["fileCreatedAt"], reverse=True)
        if "isFavorite" in flt and ids:
            rows = [a for a in rows if a["isFavorite"] is flt["isFavorite"]["eq"]]
        # deliberately not filtered by type, visibility, trash or offline: the plugin must do that itself too
        start = int(body.get("cursor") or 0)
        end = start + min(body.get("size", 250), self.page_limit)
        return web.json_response({"assets": {"items": rows[start:end], "count": len(rows[start:end]),
                                             "nextCursor": str(end) if end < len(rows) else None, "nextPage": None}})
