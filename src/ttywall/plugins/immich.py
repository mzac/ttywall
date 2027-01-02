"""immich plugin: photos of an Immich server (chosen albums, the favourites, or today's memories), for the photo page
(docs/plugins/immich.md, #905).

Read-only by construction: every request goes through ``_request``, which refuses anything that is not in
``ALLOWED`` (method and path), any query but ``PREVIEW`` on a picture and "on this day of one date" on the memories,
and any search that names neither albums nor favourites or does not ask for the ``timeline`` visibility only. The one
POST is Immich's metadata search, which only reads.
Checked against Immich's own OpenAPI specification (``open-api/immich-openapi-specs.json``) of the tags v3.2.0,
v3.4.3 and v4.0.1. Immich is AGPL-3.0: this is a small client of our own and copies nothing from it.

Privacy: of an asset only id, size, the two times and the flags that decide whether it may be shown are read; file
names, paths, places and coordinates are never taken out of the answer. Album names go to the pick list of the web
form and nowhere else: facts, items, logs and errors hold counts and ids of nothing."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Sequence
from zoneinfo import ZoneInfo

from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Photo, Plugin, Severity, SizeHints, Snapshot,
                                SourceView, TermProfile)
from ttywall.plugins._camera import check_url, read_limited
from ttywall.plugins._common import draw_table, notice
from ttywall.plugins._photobox import PhotoWidget, StripWidget

MIN_VERSION = (3, 2)              # the search with `filter` and `cursor`
TESTED_MAJOR = 4
MIN_INTERVAL = 60.0
RELIST_EVERY = 3600.0             # the albums are listed again at least this often, changed or not
PAGE_SIZE = 1000                  # the most a search returns
MAX_JSON = 32 * 1024 * 1024
MAX_PICTURE = 16 * 1024 * 1024
DEFAULT_MAX_PHOTOS = 5000
# edited: Immich answers with the unedited picture by default, so what its owner cropped away would be on the wall
PREVIEW = {"size": "preview", "edited": "true"}
PICTURE_TYPES = ("image/jpeg", "image/webp", "image/png")
#: what is shown (option ``show``) -> the permissions the key needs for it
NEEDED = {"albums": ("album.read", "asset.read", "asset.view"),
          "favourites": ("asset.read", "asset.view"),
          "memories": ("memory.read", "asset.view")}
MEMORY_TYPE = "on_this_day"        # never "birthday": those are about a person
# permissions that change nothing at the server; every other one (and `all`) is reported by Test
READ_SUFFIXES = (".read", ".statistics", ".view", ".download")
READ_ONLY = frozenset({"server.about", "server.apkLinks", "server.storage", "server.versionCheck", "backup.list",
                       "workflow.logs", "asset.edit.get", "map.search", "sync.stream"})

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
UUID_RE = re.compile(_UUID)
SEARCH = "/search/metadata"
MEMORIES = "/memories"
FILTER_KEYS = frozenset({"albumIds", "type", "visibility", "isOffline", "isFavorite"})
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# the closed allow-list: (method, path below <url>/api)
ALLOWED: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("GET", re.compile(r"/server/version")),
    ("GET", re.compile(r"/api-keys/me")),
    ("GET", re.compile(r"/albums")),
    ("GET", re.compile(rf"/albums/{_UUID}")),
    ("POST", re.compile(SEARCH)),
    ("GET", re.compile(MEMORIES)),
    ("GET", re.compile(rf"/assets/{_UUID}/thumbnail")),
)


class ImmichError(Exception):
    """The source cannot work as it is; the message is shown in the source's status."""


class Gone(ImmichError):
    """What was asked for is not there, or this user may not see it."""


def _uuid(v: Any) -> str:
    return v if isinstance(v, str) and UUID_RE.fullmatch(v) else ""


def _chosen(ctx: Context) -> list[str]:
    """The chosen album ids, as Immich writes them (lower case), each once."""
    return list(dict.fromkeys(a.lower() for a in ctx.config.get("albums") or [] if _uuid(a)))


def _epoch(v: Any) -> float:
    if not isinstance(v, str) or not v:
        return 0.0
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return max(0.0, (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp())
    except (ValueError, OverflowError, OSError):
        return 0.0


def _size(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 < v < 1_000_000 else 0


def _show(ctx: Context) -> str:
    v = ctx.config.get("show")
    return v if v in NEEDED else "albums"


def parse_asset(a: Any) -> Photo | None:
    """A photo that may be shown, or None. Nothing but these fields is taken from the answer."""
    if not isinstance(a, dict) or not _uuid(a.get("id")):
        return None
    if a.get("type") != "IMAGE" or a.get("visibility") != "timeline":
        return None
    if any(a.get(k) for k in ("isArchived", "isTrashed", "isOffline")):
        return None
    return Photo(a["id"], width=_size(a.get("width")), height=_size(a.get("height")),
                 taken=_epoch(a.get("fileCreatedAt")), added=_epoch(a.get("createdAt")))


def _check_request(method: str, path: str, params: Any, body: Any) -> None:
    """Raises before anything is sent. A violation is a programming error, not a condition of the server."""
    if not any(m == method and p.fullmatch(path) for m, p in ALLOWED):
        raise RuntimeError("request outside the read-only allow-list")
    if path == MEMORIES:
        if not (isinstance(params, dict) and set(params) == {"for", "type"} and params["type"] == MEMORY_TYPE
                and isinstance(params["for"], str) and _DATE.fullmatch(params["for"])):
            raise RuntimeError("query outside the read-only allow-list")
    elif params != (PREVIEW if path.startswith("/assets/") else None):
        raise RuntimeError("query outside the read-only allow-list")
    if path != SEARCH:
        if body is not None:
            raise RuntimeError("a body outside the read-only allow-list")
        return
    flt = body.get("filter") if isinstance(body, dict) else None
    if not isinstance(flt, dict) or not set(flt) <= FILTER_KEYS or flt.get("visibility") != {"eq": "timeline"}:
        raise RuntimeError("a search must ask for the timeline only")
    if "albumIds" in flt:
        ids = (flt["albumIds"] or {}).get("any")
        if not ids or not all(_uuid(i) for i in ids):
            raise RuntimeError("a search must name its albums")
    elif flt.get("isFavorite") != {"eq": True}:
        raise RuntimeError("a search without albums must ask for favourites only")


class LibraryWidget:
    """How many photos the source has: counts only, never a picture or a name."""

    size_hints = SizeHints((20, 4), (32, 6))
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}

    def __init__(self, options: Any = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        facts = view.facts
        if "photos" not in facts:
            notice(canvas, view, "no photos listed yet")
            return
        rows = [[label, str(facts.get(key, "-"))]
                for label, key in (("Photos", "photos"), ("Albums", "albums"), ("New", "new"))
                if key != "albums" or key in facts]                # favourites and memories have none
        draw_table(canvas, (Column("", 6, 10), Column("", 3, 9, "r")), rows, header=False)


class ImmichPlugin(Plugin):
    api = 1
    name = "immich"
    title = "Immich photos"
    category = "media"
    page_scenes = ("photos",)
    summary = "Immich: photos of albums, favourites or memories on a full-screen photo page."
    keywords = ("photos", "pictures", "album", "slideshow", "picture frame")
    default_interval = 300.0
    widgets = {"library": LibraryWidget, "photo": PhotoWidget, "strip": StripWidget}
    secrets = {"api_key": "Immich API key. Albums: album.read, asset.read and asset.view. Favourites: asset.read and "
                          "asset.view. Memories: memory.read and asset.view. Nothing more"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Immich URL",
                    "description": "https://photos.example.com, the address of the web interface",
                    "x-ttywall": {"order": 1, "group": "Connection"}},
            "show": {"type": "string", "enum": ["albums", "favourites", "memories"], "default": "albums",
                     "title": "Show",
                     "description": "albums: the albums chosen below. favourites: every favourite of the key's user. "
                                    "memories: Immich's \"on this day\" photos of today",
                     "x-ttywall": {"order": 2, "group": "Photos"}},
            "albums": {"type": "array", "items": {"type": "string", "pattern": f"^{_UUID}$"}, "maxItems": 50,
                       "uniqueItems": True, "title": "Albums",
                       "description": "With Show: albums. Choose from the list (album ids, one per line)",
                       "x-ttywall": {"order": 3, "group": "Photos", "choices": "albums"}},
            "favourites_only": {"type": "boolean", "default": False, "title": "Favourites only",
                                "description": "Of the albums or the memories, only the photos marked as favourite",
                                "x-ttywall": {"order": 4, "group": "Photos"}},
            "max_photos": {"type": "integer", "minimum": 1, "maximum": 100000, "default": DEFAULT_MAX_PHOTOS,
                           "title": "Photos at most",
                           "description": "With more, the ones taken most recently are shown",
                           "x-ttywall": {"order": 5, "group": "Photos", "advanced": True}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "description": "With Show: memories. Which day is today",
                         "x-ttywall": {"order": 6, "group": "Photos", "advanced": True}},
        },
    }

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time) -> None:
        self._clock, self._wall = clock, wall_clock
        self.marks_new = True                # the photo hub: False for memories, which change with the day
        self._photos: tuple[Photo, ...] | None = None
        self._signature: Any = None
        self._listed_at = 0.0
        self._new = 0
        self._bad_preview = False

    @classmethod
    def check_config(cls, options: Any, *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        bad = check_url(str(options.get("url", "")), ("http", "https"))
        if bad:
            return ["url"], bad
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "at-least-one-minute"
        return None

    # ---- requests ------------------------------------------------------------------------------------------

    async def _request(self, ctx: Context, method: str, path: str, *, params: dict[str, str] | None = None,
                       body: dict[str, Any] | None = None, auth: bool = True) -> tuple[bytes, str]:
        """The one way to the server: ``(body, content type)``."""
        _check_request(method, path, params, body)
        base = str(ctx.config["url"]).rstrip("/")
        base = base.removesuffix("/api") + "/api"
        headers = {"Accept": "application/json" if not path.startswith("/assets/") else "image/*"}
        if auth:
            key = ctx.secret("api_key")
            if not key:
                raise AuthError("no API key configured")
            headers["x-api-key"] = key
        async with ctx.http().request(method, base + path, params=params, json=body, headers=headers,
                                      allow_redirects=False) as r:
            if r.status == 401:
                raise AuthError("Immich refused the API key")
            if r.status == 403:
                need = ("asset.view" if path.startswith("/assets/") else "asset.read" if path == SEARCH
                        else "memory.read" if path == MEMORIES else "album.read")
                raise AuthError(f"the API key lacks a permission: {need}")
            if r.status in (400, 404) and (path.startswith("/albums/") or path.startswith("/assets/")):
                raise Gone(f"not found or not shared with this user (HTTP {r.status})")
            if r.status >= 500 or r.status == 429:
                raise ConnectionError(f"Immich answered HTTP {r.status}")
            if r.status != 200:
                raise ImmichError(f"Immich answered HTTP {r.status}: is the URL the address of its web interface?")
            limit = MAX_PICTURE if path.startswith("/assets/") else MAX_JSON
            try:
                data = await read_limited(r, limit)
            except ValueError:
                raise ImmichError("the answer is too large") from None
            return data, r.content_type

    async def _json(self, ctx: Context, method: str, path: str, want: type, **kw: Any) -> Any:
        data, _type = await self._request(ctx, method, path, **kw)
        try:
            out = json.loads(data)
        except (ValueError, RecursionError):
            out = None
        if not isinstance(out, want):
            raise ImmichError("unexpected answer: is the URL the address of an Immich server?")
        return out

    async def _version(self, ctx: Context) -> tuple[int, int, int]:
        d = await self._json(ctx, "GET", "/server/version", dict, auth=False)
        v = tuple(d.get(k) for k in ("major", "minor", "patch"))
        if not all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 10_000 for n in v):
            raise ImmichError("unexpected answer: is the URL the address of an Immich server?")
        if v[:2] < MIN_VERSION:
            raise ImmichError("Immich {}.{}.{} is too old: ttywall needs 3.2 or newer".format(*v))
        return v

    async def _permissions(self, ctx: Context) -> list[str]:
        """The key's permissions; one missing for what is shown is an ``AuthError`` that names it."""
        d = await self._json(ctx, "GET", "/api-keys/me", dict)
        got = [p for p in d.get("permissions") or [] if isinstance(p, str)]
        show = _show(ctx)
        missing = [p for p in NEEDED[show] if p not in got and "all" not in got]
        if missing:
            raise AuthError(f"the API key lacks the permission {', '.join(missing)}, needed to show {show}")
        return got

    async def _album(self, ctx: Context, album: str) -> tuple[str, int, str, str] | None:
        """``(id, assetCount, updatedAt, lastModifiedAssetTimestamp)``, None when this user cannot see it."""
        try:
            d = await self._json(ctx, "GET", f"/albums/{album}", dict)
        except Gone:
            return None
        n = d.get("assetCount")
        return (album, n if isinstance(n, int) else 0, str(d.get("updatedAt") or ""),
                str(d.get("lastModifiedAssetTimestamp") or ""))

    async def _list(self, ctx: Context, albums: Sequence[str]) -> tuple[Photo, ...]:
        """The photos of ``albums``; with none, the favourites."""
        limit = int(ctx.config.get("max_photos", DEFAULT_MAX_PHOTOS))
        flt: dict[str, Any] = {"type": {"eq": "IMAGE"}, "visibility": {"eq": "timeline"}, "isOffline": {"eq": False}}
        if albums:
            flt = {"albumIds": {"any": list(albums)}, **flt}
        favourite = not albums or bool(ctx.config.get("favourites_only"))
        if favourite:
            flt["isFavorite"] = {"eq": True}
        out: dict[str, Photo] = {}
        cursor: str | None = None
        cursors: set[str] = set()
        while len(out) < limit:
            body: dict[str, Any] = {"filter": flt, "orderBy": {"field": "fileCreatedAt", "direction": "desc"},
                                    "size": PAGE_SIZE}
            if cursor:
                body["cursor"] = cursor
            d = await self._json(ctx, "POST", SEARCH, dict, body=body)
            page = d.get("assets")
            items = page.get("items") if isinstance(page, dict) else None
            if not isinstance(items, list):
                raise ImmichError("unexpected answer to the search")
            for a in items:
                p = parse_asset(a)
                # without albums Immich also searches partners' photos; isFavorite is true on one's own only
                if p is not None and not albums and a.get("isFavorite") is not True:
                    p = None
                if p is not None and len(out) < limit:
                    out[p.id] = p
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                break
            cursors.add(cursor)
        return tuple(out.values())

    async def _memories(self, ctx: Context) -> tuple[Photo, ...]:
        """The photos of today's "on this day" memories, the oldest year first. Of a memory nothing but its type and
        its assets is read."""
        try:
            zone = ZoneInfo(str(ctx.config.get("timezone") or "UTC"))
        except (KeyError, ValueError, OSError):
            zone = ZoneInfo("UTC")
        today = datetime.fromtimestamp(self._wall(), zone).date().isoformat()
        memories = await self._json(ctx, "GET", MEMORIES, list, params={"for": today, "type": MEMORY_TYPE})
        limit = int(ctx.config.get("max_photos", DEFAULT_MAX_PHOTOS))
        only = bool(ctx.config.get("favourites_only"))
        out: dict[str, Photo] = {}
        for m in memories:
            assets = m.get("assets") if isinstance(m, dict) and m.get("type") == MEMORY_TYPE else None
            for a in assets if isinstance(assets, list) else ():
                p = parse_asset(a)
                if p is not None and len(out) < limit and (not only or a.get("isFavorite") is True):
                    out[p.id] = p
        return tuple(sorted(out.values(), key=lambda p: (p.taken, p.id)))

    # ---- the source ----------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        version = await self._version(ctx)
        await self._permissions(ctx)
        show = _show(ctx)
        self.marks_new = show != "memories"
        if show != "albums":        # no album to watch for a change: asked for at every check
            photos = await (self._memories(ctx) if show == "memories" else self._list(ctx, ()))
            before = None if self._photos is None else {p.id for p in self._photos}
            self._new = 0 if before is None or not self.marks_new else sum(p.id not in before for p in photos)
            if photos != self._photos:
                self._photos = photos
            return self._snapshot(version)
        chosen = _chosen(ctx)
        if not chosen:
            raise ImmichError("no album chosen: edit the source and choose one from the list")
        found = [x for x in [await self._album(ctx, a) for a in chosen] if x is not None]
        if not found:
            self._photos, self._signature = (), None      # deleted or no longer shared: nothing stays on the wall
            raise ImmichError("none of the chosen albums can be read (deleted, or no longer shared with this user)")
        signature = tuple(found)
        now = self._clock()
        if self._photos is None or signature != self._signature or now - self._listed_at >= RELIST_EVERY:
            photos = await self._list(ctx, [x[0] for x in found])
            before = None if self._photos is None else {p.id for p in self._photos}
            self._new = 0 if before is None else sum(p.id not in before for p in photos)
            if photos != self._photos:                     # the same object while nothing changed
                self._photos = photos
            self._signature, self._listed_at = signature, now
        changed = max((_epoch(x[2]) for x in found), default=0.0)
        return self._snapshot(version, albums=len(found), missing=len(chosen) - len(found), chosen=len(chosen),
                              changed=changed)

    def _snapshot(self, version: tuple[int, int, int], *, albums: int | None = None, missing: int = 0,
                  chosen: int = 0, changed: float = 0.0) -> Snapshot:
        assert self._photos is not None
        items = []
        if missing:
            items.append(Item("albums", "Albums", Severity.INFO,
                              f"{missing} of {chosen} chosen albums cannot be read (deleted or not shared)"))
        if self._bad_preview:
            items.append(Item("previews", "Previews", Severity.INFO,
                              "Immich's previews are in a format ttywall cannot read: set them to JPEG or WebP"))
        facts: dict[str, Any] = {"photos": len(self._photos), "new": self._new,
                                 "server_version": "{}.{}.{}".format(*version)}
        if albums is not None:
            facts["albums"] = albums
        if changed:
            facts["last_change"] = changed
        return Snapshot(items=tuple(items), facts=facts)

    def photos(self, ctx: Context) -> Sequence[Photo] | None:
        return self._photos

    async def picture(self, ctx: Context, photo_id: str) -> bytes:
        if not _uuid(photo_id):
            raise ImmichError("not a photo id")
        data, ctype = await self._request(ctx, "GET", f"/assets/{photo_id}/thumbnail", params=PREVIEW)
        self._bad_preview = ctype not in PICTURE_TYPES
        if self._bad_preview:
            raise ImmichError("the preview is not a JPEG, WebP or PNG picture")
        return data

    # ---- the web form --------------------------------------------------------------------------------------

    async def _albums(self, ctx: Context) -> list[dict[str, Any]]:
        return [a for a in await self._json(ctx, "GET", "/albums", list) if isinstance(a, dict) and _uuid(a.get("id"))]

    async def choices(self, ctx: Context, field: str) -> list[dict[str, Any]]:
        if field != "albums":
            raise NotImplementedError(field)
        await self._version(ctx)
        out = []
        for a in await self._albums(ctx):
            n = a.get("assetCount")
            out.append({"value": a["id"], "label": str(a.get("albumName") or "(no name)"),
                        "detail": f"{n} item{'' if n == 1 else 's'}" if isinstance(n, int) else "",
                        "group": "Shared albums" if a.get("shared") is True else "Albums"})
        return sorted(out, key=lambda c: (c["group"], c["label"].lower()))

    async def test(self, ctx: Context) -> str:
        version = await self._version(ctx)
        got = await self._permissions(ctx)
        show = _show(ctx)
        chosen = _chosen(ctx)
        parts = ["Immich {}.{}.{}".format(*version)]
        if version[0] > TESTED_MAJOR:
            parts.append(f"not tested with Immich {version[0]}")
        if show == "favourites":
            parts.append(f"{len(await self._list(ctx, ()))} favourite photos")
        elif show == "memories":
            n = len(await self._memories(ctx))
            parts.append(f"{n} photos in today's memories" if n else
                         "no memories today (Immich makes them once a night, and only with memories switched on)")
        elif chosen:
            albums = {a["id"]: a for a in await self._albums(ctx)}
            found = [albums[a] for a in chosen if a in albums]
            n = sum(a["assetCount"] for a in found if isinstance(a.get("assetCount"), int))
            parts.append(f"{len(found)} of {len(chosen)} chosen albums readable, {n} items in them")
        else:
            parts.append(f"{len(await self._albums(ctx))} albums readable, none chosen yet")
        writes = sorted(p for p in got if p not in READ_ONLY and not p.endswith(READ_SUFFIXES))
        if "all" in writes:
            parts.append("WARNING: the key has 'all' permissions; make one with only " + ", ".join(NEEDED[show]))
        elif writes:
            more = f" and {len(writes) - 5} more" if len(writes) > 5 else ""
            parts.append("WARNING: the key can change things ({}{}); make one with only {}".format(
                ", ".join(writes[:5]), more, ", ".join(NEEDED[show])))
        return "; ".join(parts)
