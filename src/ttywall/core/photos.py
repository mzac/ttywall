"""Photos for graphics pages (scene ``photos``, docs/photos.md, docs/INTERFACES.md section 36): the ``PhotoHub`` beside
the ``CameraHub``. A source offers a list of photos (``Plugin.photos``, no I/O) and one picture on demand
(``Plugin.picture``, plugin API 1.18); the hub runs one slideshow per (source, order, duration), so displays with the
same settings show the same photo and it is fetched once.

Privacy: pictures and the list live in MEMORY ONLY and only while a display shows them; 30 s after the last one they
are forgotten. What stays is which ids were shown (random strings, so that a page in a rotation goes on where it was),
also in memory only. Nothing here reaches the database, the state, MQTT, an export or a backup, and no log line holds
an id, a caption or a message of the source: only the source's id and the kind of failure.

``want()`` is called by every render pass of a display that shows the photos (never blocks); without it nothing is
fetched and the slideshow stands still. ``peek()`` (text displays, the mirror) never fetches."""
from __future__ import annotations

import asyncio
import bisect
import io
import logging
import random
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from ttywall.plugins.base import AuthError, Photo

log = logging.getLogger(__name__)

MAX_BYTES = 16 * 1024 * 1024         # one encoded picture
MAX_PIXELS = 40_000_000              # refused before it is decoded
MAX_SIDE = (1920, 1920)              # decoded pictures are shrunk to fit this (landscape and upright screens)
FORMATS = ("JPEG", "PNG", "WEBP")
MAX_PHOTOS = 100_000                 # entries of one list
MAX_ID = 128
MAX_SHOWS = 6                        # slideshows at once
MAX_MEMORY = 192 * 1024 * 1024       # decoded pictures; current + next of MAX_SHOWS fit, held ones give way
HELD = 3                             # earlier pictures kept per show, shown again while the source cannot deliver
ACTIVE = 5.0                         # a show nobody asked for this long stands still (nothing is fetched)
FETCH_TIMEOUT = 30.0
ATTEMPTS = 3                         # pictures tried one after the other before a pause
BACKOFF_START, BACKOFF_MAX, AUTH_WAIT = 5.0, 60.0, 900.0
MEMORIES = 32                        # shows whose position is remembered after their pictures are gone
ORDERS = ("shuffle", "newest", "oldest", "chronological")

_pool: ThreadPoolExecutor | None = None


def _decoder_pool() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ttywall-photo")   # one decode at a time
    return _pool


class DecodeError(ValueError):
    """The bytes are not a picture we accept (the message never quotes them)."""


def decode(data: bytes) -> Any:
    """An upright RGB ``PIL.Image`` of at most ``MAX_SIDE`` without any metadata, from JPEG, PNG or WebP bytes."""
    from PIL import Image, ImageOps

    if len(data) > MAX_BYTES:
        raise DecodeError("picture too large")
    try:
        img = Image.open(io.BytesIO(data), formats=FORMATS)
        if img.size[0] * img.size[1] > MAX_PIXELS:
            raise DecodeError("picture has too many pixels")
        if img.format == "JPEG":
            img.draft("RGB", MAX_SIDE)
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, (0, 0, 0))
            flat.paste(img, (0, 0), img)
            img = flat
        img = img.convert("RGB")
        if img.size[0] > MAX_SIDE[0] or img.size[1] > MAX_SIDE[1]:
            img.thumbnail(MAX_SIDE, Image.Resampling.BICUBIC, reducing_gap=2.0)
    except DecodeError:
        raise
    except Exception:  # noqa: BLE001 Pillow raises many things; none of their messages are worth showing
        raise DecodeError("not a JPEG, PNG or WebP picture") from None
    img.info.clear()
    return img


@dataclass(frozen=True)
class PhotoFrame:
    image: Any                       # PIL.Image, RGB, never modified
    photo: Photo
    seq: int
    new: bool = False                # shown for the first time since it was added to the source

    @property
    def nbytes(self) -> int:
        return self.image.size[0] * self.image.size[1] * 4       # Pillow keeps RGB in four bytes a pixel


@dataclass
class PhotoState:
    """What a scene reads; ``frame`` is replaced as a whole, never changed."""

    frame: PhotoFrame | None = None
    count: int | None = None         # None: the source has not listed its photos yet
    position: int = 0                # of the frame, 1 to count
    error: str = ""                  # why no new picture could be shown, a kind word only


@dataclass(frozen=True)
class _Pick:
    id: str
    position: int
    new: bool
    before: Any = None               # the cursor before this pick (ordered), for untake


def _sort_key(order: str, p: Photo) -> tuple[float, str]:
    if order == "newest":
        return -(p.added or p.taken), p.id
    if order == "oldest":
        return (p.added or p.taken), p.id
    return (p.taken or p.added), p.id


class Sequence:
    """Which photo comes when. Holds ids and sort keys only."""

    def __init__(self, order: str, rnd: random.Random) -> None:
        self.order, self._rnd = order, rnd
        self.seen: set[str] | None = None     # None: nothing listed yet, so nothing is "new"
        self.remaining: list[str] = []        # shuffle: still to come in this round
        self.fresh: list[str] = []            # added since the first listing, shown next
        self.cursor: tuple[float, str] | None = None
        self.last = ""
        self._keys: list[tuple[float, str]] = []

    def update(self, photos: dict[str, Photo]) -> None:
        if self.order != "shuffle":
            self._keys = sorted(_sort_key(self.order, p) for p in photos.values())
        ids = set(photos)
        if self.seen is None:
            self.seen = ids
            return
        new = ids - self.seen
        self.fresh = [i for i in self.fresh if i in ids]
        self.fresh += sorted(new, key=lambda i: (photos[i].added or photos[i].taken, i))
        self.remaining = [i for i in self.remaining if i in ids]
        self.seen = ids

    def take(self, total: int) -> _Pick | None:
        if not self.seen:
            return None
        if self.fresh:
            i, new, before = self.fresh.pop(0), True, self.cursor
        else:
            new, before = False, self.cursor
            if self.order == "shuffle":
                if not self.remaining:
                    self.remaining = sorted(self.seen)
                    self._rnd.shuffle(self.remaining)
                    if len(self.remaining) > 1 and self.remaining[0] == self.last:
                        self.remaining.append(self.remaining.pop(0))
                i = self.remaining.pop(0)
            else:
                k = 0 if self.cursor is None else bisect.bisect_right(self._keys, self.cursor)
                self.cursor = self._keys[k if k < len(self._keys) else 0]
                i = self.cursor[1]
        self.last = i
        if self.order == "shuffle":
            pos = total - len(self.remaining)
        else:
            pos = next((n for n, k in enumerate(self._keys, 1) if k[1] == i), 0)
        return _Pick(i, max(1, min(total, pos)), new, before)

    def untake(self, p: _Pick) -> None:
        """A pick that was not shown goes back to the front."""
        if self.seen is None or p.id not in self.seen:
            return
        if p.new:
            self.fresh.insert(0, p.id)
        elif self.order == "shuffle":
            self.remaining.insert(0, p.id)
        else:
            self.cursor = p.before


@dataclass
class _Show:
    source: str
    order: str
    duration: float
    seq: Sequence
    state: PhotoState = field(default_factory=PhotoState)
    token: Any = None                     # the source's configuration: another one is another library
    listing: Any = None                   # the list object last seen
    photos: dict[str, Photo] = field(default_factory=dict)
    next: tuple[PhotoFrame, _Pick] | None = None
    held: "deque[tuple[PhotoFrame, int]]" = field(default_factory=lambda: deque(maxlen=HELD))
    since: float = 0.0
    last_want: float = 0.0
    retry_at: float = 0.0
    backoff: float = BACKOFF_START
    task: asyncio.Task | None = None


def _kind(e: BaseException) -> str:
    import aiohttp

    if isinstance(e, AuthError):
        return "auth"
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    if isinstance(e, DecodeError):
        return "decode"
    if isinstance(e, (aiohttp.ClientConnectionError, ConnectionError, OSError)):
        return "unreachable"
    if isinstance(e, aiohttp.ClientError):
        return "http"
    return "other"


DOWN = ("auth", "timeout", "unreachable")     # the source's fault, not the photo's: the photo keeps its turn


class PhotoHub:
    """``provider(source_id)`` returns a ``scheduler.PhotoSource`` (plugin, ctx, token) or None."""

    def __init__(self, provider: Callable[[str], Any], *, clock: Callable[[], float] = time.monotonic,
                 linger: float = 30.0, on_frame: Callable[[], None] | None = None, autorun: bool = True,
                 rnd: random.Random | None = None) -> None:
        self.provider, self.clock, self.linger, self.on_frame = provider, clock, linger, on_frame
        self.autorun = autorun
        self._rnd = rnd or random.Random()
        self._shows: dict[tuple[str, str, float], _Show] = {}
        self._memory: OrderedDict[tuple[str, str, float], tuple[Any, Sequence]] = OrderedDict()
        self._reaper: asyncio.Task | None = None
        self._logged: set[tuple[str, str]] = set()
        self._seq = 0

    # ---- demand ------------------------------------------------------------------------------------------

    def want(self, source: str, order: str, duration: float) -> PhotoState:
        """Demand for one slideshow (call on every render pass that shows it). Never blocks."""
        key = (source, order, float(duration))
        now = self.clock()
        s = self._shows.get(key)
        if s is None:
            if len(self._shows) >= MAX_SHOWS:
                return PhotoState(error="too many slideshows")
            token, seq = self._memory.pop(key, (None, None))
            s = self._shows[key] = _Show(source, order, float(duration), seq or Sequence(order, self._rnd), token=token)
            s.since = s.last_want = now
            if self.autorun:
                loop = asyncio.get_running_loop()
                s.task = loop.create_task(self._run(key), name=f"photos:{source}")
        if now - s.last_want > ACTIVE and s.next is not None and now - s.since >= s.duration:
            frame, pick = s.next                 # back after a pause (a page rotation): start with the photo that is
            s.next = None                        # due, not with the old one for half a second
            self._show(s, frame, pick.position)
        s.last_want = now
        if self.autorun and (self._reaper is None or self._reaper.done()):
            self._reaper = asyncio.get_running_loop().create_task(self._reap_loop(), name="photo-reaper")
        return s.state

    def peek(self, source: str, order: str, duration: float) -> PhotoState:
        """What is known without fetching anything: the running show, else only how many photos the source lists."""
        s = self._shows.get((source, order, float(duration)))
        if s is not None and s.state.count is not None:
            return s.state
        src = self.provider(source)
        lst = self._listing(src) if src is not None else None
        return PhotoState(count=None if lst is None else len(lst))

    def held_bytes(self) -> int:
        frames = {id(f): f.nbytes for s in self._shows.values() for f in self._frames(s)}
        return sum(frames.values())

    @staticmethod
    def _frames(s: _Show) -> list[PhotoFrame]:
        out = [s.state.frame] if s.state.frame is not None else []
        if s.next is not None:
            out.append(s.next[0])
        return out + [f for f, _pos in s.held]

    # ---- the list ----------------------------------------------------------------------------------------

    def _listing(self, src: Any) -> Any:
        try:
            return src.plugin.photos(src.ctx)
        except Exception:  # noqa: BLE001 a plugin bug is "no list", never a broken page
            if (src.ctx.source_id, "list") not in self._logged:       # asked twice a second: said once
                self._logged.add((src.ctx.source_id, "list"))
                log.warning("photos of source %s could not be listed", src.ctx.source_id)
            return None

    def _sync(self, s: _Show) -> None:
        src = self.provider(s.source)
        if src is None:
            return
        if s.token is not None and src.token != s.token:     # the source was reconfigured: forget its pictures
            self._clear(s)
            s.seq = Sequence(s.order, self._rnd)
        s.token = src.token
        lst = self._listing(src)
        if lst is None or lst is s.listing:                  # not listed yet (or again): keep what there is
            return
        s.listing = lst
        photos: dict[str, Photo] = {}
        for p in list(lst)[:MAX_PHOTOS]:
            if isinstance(p, Photo) and isinstance(p.id, str) and 0 < len(p.id) <= MAX_ID:
                photos[p.id] = p
        if photos == s.photos and s.state.count is not None:
            return
        had_fresh = list(s.seq.fresh)
        if s.next is not None and (set(photos) - set(s.photos)) and s.photos:
            s.seq.untake(s.next[1])                          # a new photo goes first
            s.next = None
        s.photos = photos
        s.seq.update(photos)
        if s.next is not None and s.next[0].photo.id not in photos:
            s.next = None
        kept = [(f, pos) for f, pos in s.held if f.photo.id in photos]
        s.held.clear()
        s.held.extend(kept)
        s.state.count = len(photos)
        if s.state.frame is not None and s.state.frame.photo.id not in photos:
            s.state.frame, s.state.position = None, 0        # removed photos disappear at once
        s.retry_at = 0.0
        if had_fresh != s.seq.fresh or s.state.frame is None:
            self._changed()

    # ---- pictures ----------------------------------------------------------------------------------------

    def _cached(self, source: str, photo: Photo) -> PhotoFrame | None:
        for s in self._shows.values():
            if s.source == source:
                for f in self._frames(s):
                    if f.photo == photo:
                        return f
        return None

    def _make_room(self, need: int) -> None:
        while self.held_bytes() + need > MAX_MEMORY:
            victim = max((s for s in self._shows.values() if s.held), key=lambda s: len(s.held), default=None)
            if victim is None:
                return
            victim.held.popleft()

    async def _fetch(self, s: _Show, photo: Photo) -> Any:
        src = self.provider(s.source)
        if src is None:
            raise ConnectionError("the source is not running")
        data = await asyncio.wait_for(src.plugin.picture(src.ctx, photo.id), FETCH_TIMEOUT)
        return await asyncio.get_running_loop().run_in_executor(_decoder_pool(), decode, data)

    async def _prepare(self, s: _Show) -> tuple[PhotoFrame, _Pick] | None:
        failed: list[tuple[_Pick, str]] = []
        for _ in range(min(ATTEMPTS, len(s.photos))):
            pick = s.seq.take(len(s.photos))
            if pick is None:
                break
            photo = s.photos[pick.id]
            frame = self._cached(s.source, photo)
            if frame is None:
                try:
                    img = await self._fetch(s, photo)
                except asyncio.CancelledError:
                    s.seq.untake(pick)
                    raise
                except Exception as e:  # noqa: BLE001 anything a source does is a failure of that picture
                    kind = _kind(e)
                    if (s.source, kind) not in self._logged:        # the kind only: a message may hold a URL or an id
                        self._logged.add((s.source, kind))
                        log.warning("a photo of source %s could not be shown (%s)", s.source, kind)
                    failed.append((pick, kind))
                    if kind == "auth":
                        break
                    continue
                if pick.id not in s.photos:                     # removed while it was fetched
                    continue
                self._seq += 1
                frame = PhotoFrame(img, photo, self._seq)
                self._make_room(frame.nbytes)
                self._logged = {k for k in self._logged if k[0] != s.source or k[1] == "list"}
            frame = PhotoFrame(frame.image, photo, frame.seq, pick.new) if frame.new != pick.new else frame
            s.state.error, s.backoff = "", BACKOFF_START
            return frame, pick
        if failed:
            if all(kind in DOWN for _p, kind in failed):
                for pick, _kind_ in reversed(failed):
                    s.seq.untake(pick)
            s.state.error = failed[-1][1]
            s.retry_at = self.clock() + (AUTH_WAIT if failed[-1][1] == "auth" else s.backoff)
            s.backoff = min(s.backoff * 2, BACKOFF_MAX)
            self._changed()
        return None

    def _show(self, s: _Show, frame: PhotoFrame, position: int) -> None:
        old = s.state.frame
        if old is not None and old.image is not frame.image:
            s.held.append((old, s.state.position))
        s.state.frame, s.state.position = frame, position
        s.since = self.clock()
        self._changed()

    def _changed(self) -> None:
        if self.on_frame is not None:
            self.on_frame()

    # ---- the task of one slideshow -----------------------------------------------------------------------

    async def tick(self, key: tuple[str, str, float]) -> None:
        """One step of a slideshow: read the list, show what is due, prepare the next picture."""
        s = self._shows.get(key)
        if s is None or self.clock() - s.last_want > ACTIVE:
            return
        self._sync(s)
        if not s.photos:
            return
        if s.state.frame is None:
            ready = s.next or (await self._prepare(s) if self.clock() >= s.retry_at else None)
            s.next = None
            if ready is not None:
                self._show(s, ready[0], ready[1].position)
        due = s.state.frame is not None and self.clock() - s.since >= s.duration
        if due and s.next is not None:
            frame, pick = s.next
            s.next = None
            self._show(s, frame, pick.position)
        elif due and s.state.error and s.held:           # the source cannot deliver: go round the ones we have
            frame, position = s.held.popleft()
            self._show(s, PhotoFrame(frame.image, frame.photo, frame.seq), position)
        if s.state.frame is not None and s.next is None and self.clock() >= s.retry_at:
            s.next = await self._prepare(s)

    async def _run(self, key: tuple[str, str, float]) -> None:
        while key in self._shows:
            try:
                await self.tick(key)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 a bug must not end the slideshow
                log.warning("photo slideshow of source %s failed", key[0])
                await asyncio.sleep(10.0)
            await asyncio.sleep(0.5)

    # ---- forgetting --------------------------------------------------------------------------------------

    def _clear(self, s: _Show) -> None:
        s.state.frame, s.state.position, s.state.count, s.state.error = None, 0, None, ""
        s.next, s.listing, s.photos = None, None, {}
        s.held.clear()

    def _stop(self, key: tuple[str, str, float]) -> None:
        s = self._shows.pop(key, None)
        if s is None:
            return
        if s.task is not None:
            s.task.cancel()
        if s.next is not None:
            s.seq.untake(s.next[1])
        self._memory[key] = (s.token, s.seq)      # ids only
        while len(self._memory) > MEMORIES:
            self._memory.popitem(last=False)
        self._clear(s)

    def reap(self) -> list[tuple[str, str, float]]:
        """Forget what nobody wanted for ``linger`` seconds: the pictures and the list go."""
        now = self.clock()
        gone = [k for k, s in self._shows.items() if now - s.last_want > self.linger]
        for k in gone:
            self._stop(k)
        return gone

    async def _reap_loop(self) -> None:
        while self._shows:
            await asyncio.sleep(max(0.2, min(2.0, self.linger / 3)))
            self.reap()

    async def close(self) -> None:
        tasks = [s.task for s in self._shows.values() if s.task is not None]
        for key in list(self._shows):
            self._stop(key)
        if self._reaper is not None:
            self._reaper.cancel()
            tasks.append(self._reaper)
        await asyncio.gather(*tasks, return_exceptions=True)
