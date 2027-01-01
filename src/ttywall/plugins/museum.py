"""museum plugin: public-domain works of open museum collections, one at a time, as a picture frame
(docs/plugins/museum.md).

The Met Collection API and Cleveland Museum of Art Open Access; no account, no key. Read-only: GET only. The list of
works is asked for once a day, The Met's record of a work when its turn comes, and one picture per change, only while a
display shows it (the photo hub and the camera hub ask for it); pictures are kept in memory only. Only works the museum
marks public domain (The Met) or CC0 (Cleveland) are ever asked for."""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from ttywall.plugin_api import Context, Photo, Plugin, Snapshot
import ttywall.plugins._museum as M
from ttywall.plugins._common import PoliteError, PoliteFetch
from ttywall.plugins._picture import check_pixels, fetch

LIST_AGE = 86400.0
MIN_CHANGE = 60
LIST_BYTES = 8 * 1024 * 1024
MAX_BYTES, MAX_PIXELS = 8 * 1024 * 1024, 40_000_000
TRIES = 8                           # works looked at in one poll; at a change a minute that is 480 requests an hour


class MuseumPlugin(Plugin):
    api = 1
    name = "museum"
    title = "Museum picture frame"
    category = "media"
    summary = "Public-domain paintings and prints from museum collections, one at a time."
    keywords = ("art", "painting", "gallery", "met", "metropolitan", "cleveland", "artwork", "frame", "picture")
    page_scenes = ("museum", "cameras")
    default_interval = 60.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "provider": {"enum": list(M.PROVIDERS), "default": "cleveland", "title": "Museum",
                         "description": "cleveland = Cleveland Museum of Art, Open Access (CC0); met = The Metropolitan "
                                        "Museum of Art, works marked public domain",
                         "x-ttywall": {"order": 1}},
            "kind": {"enum": list(M.TYPES), "default": "paintings", "title": "Kind of work", "x-ttywall": {"order": 2}},
            "department": {"type": "string", "maxLength": 80, "title": "Department",
                           "description": "A department of the museum, for example European Paintings (The Met) or "
                                          "European Painting and Sculpture (Cleveland)", "x-ttywall": {"order": 3}},
            "keyword": {"type": "string", "maxLength": 80, "title": "Keyword",
                        "description": "Only works the museum finds for this word", "x-ttywall": {"order": 4}},
            "from_year": {"type": "integer", "minimum": -10000, "maximum": 2100, "title": "Made from the year",
                          "x-ttywall": {"order": 5}},
            "to_year": {"type": "integer", "minimum": -10000, "maximum": 2100, "title": "Made up to the year",
                        "x-ttywall": {"order": 6}},
            "change": {"type": "string", "pattern": "^(hourly|daily|[0-9]{2,6})$", "default": "hourly",
                       "title": "Change the work", "description": "hourly, daily, or a number of seconds (at least 60)",
                       "x-ttywall": {"order": 7}},
            "orientation": {"enum": list(M.ORIENTATIONS), "default": "any", "title": "Orientation",
                            "description": "landscape for a 16:9 screen without a label beside the work",
                            "x-ttywall": {"order": 8}},
            "family": {"type": "boolean", "default": True, "title": "For a public room",
                       "description": "Leaves out works whose department, title or subject words are unsuited to a "
                                      "public room. A word list, it cannot see the picture", "x-ttywall": {"order": 9}},
            "exclude": {"type": "array", "maxItems": 50, "items": {"type": "string", "maxLength": 40},
                        "title": "Words to leave out", "x-ttywall": {"order": 10}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "For the hourly and daily change (empty: the server's)",
                         "x-ttywall": {"order": 11, "advanced": True}},
            "mirror": {"type": "string", "format": "uri", "title": "Service URL",
                       "description": "A mirror or a test server instead of the museum",
                       "x-ttywall": {"order": 12, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._api = PoliteFetch(per_hour=600, max_bytes=LIST_BYTES, entries=2)
        self._ids: list[str] = []                    # the day's works, in the order they are shown
        self._works: dict[str, M.Work] = {}          # Cleveland: from the list; The Met: as their turn comes
        self._refused: set[str] = set()
        self._total = 0
        self._listed = -LIST_AGE
        self._slot: int | None = None
        self._work: M.Work | None = None
        self._photos: list[Photo] | None = None
        self._refs: dict[str, str] = {}              # photo id -> picture address; never published

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> Any:
        change = str(options.get("change") or "hourly")
        if change.isdigit() and int(change) < MIN_CHANGE:
            return ["change"], "at-least-60-seconds"
        department = str(options.get("department") or "").strip().lower()
        if department and options.get("provider") == "met" and department not in M.MET_DEPARTMENTS:
            return ["department"], "unknown-department"
        first, last = options.get("from_year"), options.get("to_year")
        if first is not None and last is not None and first > last:
            return ["to_year"], "before-from-year"
        return None

    # -- the list of works

    @staticmethod
    def _provider(ctx: Context) -> str:
        return str(ctx.config.get("provider") or "cleveland")

    async def _json(self, ctx: Context, url: str, what: str) -> Any:
        body = await asyncio.wait_for(self._api.get(ctx.http(), url, headers={"Accept": "application/json"},
                                                    what=what), 40)
        try:
            return json.loads(body)
        except (ValueError, RecursionError):
            raise ValueError(f"{what}: the answer is not JSON") from None

    async def _list(self, ctx: Context) -> None:
        """A new list once a day: another window of the collection each day when it is larger than one list."""
        now = self._now()
        if self._ids and now - self._listed < LIST_AGE:
            return
        provider, day = self._provider(ctx), int(now // LIST_AGE)
        pages = max(1, -(-self._total // M.LIST_SIZE))
        offset = (day % pages) * M.LIST_SIZE
        mirror = str(ctx.config.get("mirror") or "").rstrip("/")
        try:
            while True:
                works: dict[str, M.Work] = {}
                if provider == "met":
                    url = M.met_search(mirror or M.MET_API, ctx.config, offset)
                    ids, total = M.met_ids(await self._json(ctx, url, "The Met"))
                else:
                    url = M.cleveland_list(mirror or M.CLEVELAND_API, ctx.config, offset)
                    rows, total = M.cleveland_works(await self._json(ctx, url, "Cleveland"), mirror)
                    works = {w.id: w for w in rows if M.allowed(w, ctx.config)}
                    ids = list(works)
                if ids or not offset:
                    break
                offset = 0                               # the collection got smaller
        except (ConnectionError, ValueError, TimeoutError, OSError) as e:
            if not self._ids:
                raise
            ctx.logger.warning("the list of works was not renewed (%s)", type(e).__name__)
            self._listed = now - LIST_AGE + 3600          # yesterday's list, asked again in an hour
            return
        if not ids:
            raise ValueError("no work matches these options")
        seed = hashlib.sha256(f"{day}|{offset}".encode()).digest()
        random.Random(seed).shuffle(ids)
        self._ids, self._works, self._total, self._listed = ids, works, total, now
        self._refused = set()

    # -- which work is up

    def slot(self, ctx: Context) -> tuple[int, float]:
        """``(number of the current period, when the next begins)``."""
        now = self._now()
        change = str(ctx.config.get("change") or "hourly")
        if change.isdigit():
            every = max(MIN_CHANGE, int(change))
            return int(now // every), (now // every + 1) * every
        name = str(ctx.config.get("timezone") or "")
        d = datetime.fromtimestamp(now, ZoneInfo(name)) if name else datetime.fromtimestamp(now).astimezone()
        if change == "daily":
            midnight = d.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None) + timedelta(days=1)
            after = midnight.replace(tzinfo=d.tzinfo) if name else midnight.astimezone()
            return d.date().toordinal(), after.timestamp()
        past = d.minute * 60 + d.second + d.microsecond / 1e6
        return int((now - past + 1800) // 3600), now - past + 3600

    async def _candidate(self, ctx: Context, work_id: str) -> M.Work | None:
        work = self._works.get(work_id)
        if work is None and self._provider(ctx) == "met":
            mirror = str(ctx.config.get("mirror") or "").rstrip("/")
            url = f"{mirror or M.MET_API}/public/collection/v1/objects/{int(work_id)}"
            try:
                work = M.met_work(await self._json(ctx, url, "The Met"), mirror)
            except PoliteError as e:
                if e.status != 404:
                    raise
                work = None                              # a listed object that is gone
            if work is not None and not M.allowed(work, ctx.config):
                work = None
            if work is None:
                self._refused.add(work_id)
            else:
                self._works[work_id] = work
        return work

    async def _current(self, ctx: Context) -> tuple[M.Work, float]:
        await self._list(ctx)
        slot, next_at = self.slot(ctx)
        if slot == self._slot and self._work is not None:
            return self._work, next_at
        tried = 0
        for step in range(len(self._ids)):
            work_id = self._ids[(slot + step) % len(self._ids)]
            if work_id in self._refused:
                continue
            work = await self._candidate(ctx, work_id)
            if work is not None:
                self._slot, self._work = slot, work
                self._show(work)
                return work, next_at
            tried += 1
            if tried >= TRIES:
                break
        if self._work is not None:
            return self._work, next_at                  # the one that is up stays; more are tried next time
        raise ValueError("no work with a public-domain picture matches these options yet")

    def _show(self, work: M.Work) -> None:
        pid = hashlib.sha256(f"{work.id}|{work.image}".encode()).hexdigest()[:24]
        if self._photos and self._photos[0].id == pid:
            return
        self._photos = [Photo(pid)]
        self._refs = {**dict(list(self._refs.items())[-2:]), pid: work.image}

    # -- pictures

    def photos(self, ctx: Context) -> list[Photo] | None:
        return self._photos

    async def picture(self, ctx: Context, photo_id: str) -> bytes:
        url = self._refs.get(photo_id)
        if url is None:
            raise ValueError("no such picture")
        body, _h = await asyncio.wait_for(
            fetch(ctx.http(), url, headers={}, limit=MAX_BYTES, what="the museum's picture"), 25)
        check_pixels(body, MAX_PIXELS)
        return body

    async def frames(self, ctx: Context, camera: str, *, interval: float):  # type: ignore[override]
        """The work as a camera (the ``work`` box and camera pages): fetched once, then only when another is up."""
        if camera != "work":
            raise ValueError("this source has one camera: work")
        last = ""
        while True:
            if self._photos and self._photos[0].id != last:
                pid = self._photos[0].id
                yield await self.picture(ctx, pid)
                last = pid
            await asyncio.sleep(max(1.0, min(interval, 30.0)))

    # -- the source itself

    async def poll(self, ctx: Context) -> Snapshot:
        work, next_at = await self._current(ctx)
        provider = self._provider(ctx)
        museum = M.MUSEUMS[provider]
        facts: dict[str, Any] = {
            "work": self._photos[0].id, "title": work.title, "artist": work.artist, "date": work.date,  # type: ignore[index]
            "medium": work.medium, "museum": museum, "next_at": next_at, "works": len(self._ids),
            "credit": f"Picture and data: {museum}, Open Access (CC0)", "credit_required": False,
            "camera/work/name": f"{work.title}, {work.artist}"[:80]}
        return Snapshot(facts=facts)

    async def test(self, ctx: Context) -> str:
        work, _next = await self._current(ctx)
        data = await self.picture(ctx, self._photos[0].id)  # type: ignore[index]
        from ttywall.plugins._camera import describe

        return f"connected; {len(self._ids)} works in today's list; {describe(data)}: {work.title}"


MuseumPlugin.widgets = {"label": M.LabelWidget, "work": M.WorkWidget}
