"""Photos for graphics pages (scene ``photos``, docs/photos.md, docs/INTERFACES.md section 36): the ``PhotoHub`` beside
the ``CameraHub``. A source offers a list of photos (``Plugin.photos``, no I/O) and one picture on demand
(``Plugin.picture``, plugin API 1.18); the hub runs one slideshow per (source, order, duration), so displays with the
same settings show the same photo and it is fetched once.

Pairs (#905 step 3): a display whose layout may show two photos at once (``auto``, ``pair``) names the shape of its
screen (``pair``, width / height). Its slideshow then puts two upright photos (two wide ones on an upright screen)
into one frame: the partner is taken from the next ``PAIR_AHEAD`` photos and does not get a turn of its own, so every
photo is still shown once. Displays of another shape, or of another layout, have their own slideshow.

Walls (``collage``, ``polaroids``, ``filmstrip``): the slideshow of such a display holds several photos in one frame
(``PhotoFrame.tiles``, ``core/photowall.py``) and each step changes as little as it can: the oldest print, one tile of
the collage, or the large photo of the filmstrip with its strip moving up. Tile pictures are reduced before they are
kept.

Boxes of ordinary pages (``row<n>``, #905 step 4): their own slideshows, beside those of a photo page of the same source.

A display's own view (keys on a photo page, #905 step 4): ``browse`` copies the running slideshow into one of its own
for that display, which ``step`` moves back and forth and which may be paused; ``end_view`` drops it. It records
nothing about what was shown.

Privacy: pictures and the list live in MEMORY ONLY and only while a display shows them; 30 s after the last one they
are forgotten. What stays is which photos were shown, so that a page in a rotation, and a restarted server, go on where
they were: in memory the ids (random strings), in the runtime state (the database, so also a backup) only short hashes
of them, at most ``SHOWN_MAX`` per slideshow. Nothing else here reaches the database, MQTT or an export, and no log
line holds an id, a caption or a message of the source: only the source's id and the kind of failure.

Still pictures (scene ``picture``, #815): ``picture_set`` gives a page one source's current picture, small copies of
its other ones (or of the ones shown earlier) and keeps the last good one while a new one cannot be had. Same decode,
limits, memory bound and forgetting as the slideshows.

``want()`` is called by every render pass of a display that shows the photos (never blocks); without it nothing is
fetched and the slideshow stands still. ``peek()`` (text displays, the mirror) never fetches."""
from __future__ import annotations

import asyncio
import bisect
import hashlib
import io
import logging
import random
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from ttywall.core import photowall as W
from ttywall.core.photowall import CROP_MAX, is_panorama, lost_by_filling
from ttywall.plugins.base import AuthError, Photo

log = logging.getLogger(__name__)

MAX_BYTES = 16 * 1024 * 1024         # one encoded picture
MAX_PIXELS = 40_000_000              # refused before it is decoded
MAX_SIDE = (1920, 1920)              # decoded pictures are shrunk to fit this (landscape and upright screens)
FORMATS = ("JPEG", "PNG", "WEBP")
MAX_PHOTOS = 100_000                 # entries of one list
MAX_ID = 128
MAX_SHOWS = 6                        # slideshows of photo pages at once (a display's own view counts)
MAX_BOX_SHOWS = 6                    # and of photo boxes, counted apart so that boxes cannot starve the pages
MAX_MEMORY = 192 * 1024 * 1024       # decoded pictures; current + next of MAX_SHOWS fit, held ones give way
HELD = 3                             # earlier pictures kept per show, shown again while the source cannot deliver
ACTIVE = 5.0                         # a show nobody asked for this long stands still (nothing is fetched)
FETCH_TIMEOUT = 30.0
STILL_TIMEOUT = 75.0                 # a picture page has one picture and nothing to show meanwhile: wait for a slow service
ATTEMPTS = 3                         # pictures tried one after the other before a pause
BACKOFF_START, BACKOFF_MAX, AUTH_WAIT = 5.0, 60.0, 900.0
MAX_STILLS = 48                      # still pictures held by id at once (small ones wait beyond it)
EARLIER = 8                          # small pictures beside the current one
THUMB_SIDE = 330
THUMB = "#small"                     # added to an id for a plugin with ``small_pictures``
HISTORY = 8                          # of a source with one picture at a time: earlier ones, kept small
HISTORY_STEP, HISTORY_SPAN = 3 * 3600 - 300, 86400.0
MEMORIES = 32                        # shows whose position is remembered after their pictures are gone
SHOWN_MAX = 5000                     # shown photos of one slideshow kept across a restart
ORDERS = ("shuffle", "newest", "oldest", "chronological")

MIN_LONG = 200                       # a photo smaller than this on its long side is left out
PAIR_MIN_LONG = 600                  # a smaller one is not paired (it would be enlarged too much)
NEARLY_SQUARE = 1.05                 # up to this a photo still counts as upright (and from 1 / this as wide)
PAIR_AHEAD = 5                       # how far ahead the partner of a pair is looked for


def pairable(iw: int, ih: int, screen: float) -> bool:
    """Would a photo of iw x ih share a screen of shape ``screen`` (width / height) with another one: upright (on an
    upright screen: wide), not filling the screen by itself, neither a panorama nor tiny."""
    if max(iw, ih) < PAIR_MIN_LONG or is_panorama(iw, ih) or lost_by_filling(iw, ih, screen, 1.0) <= CROP_MAX:
        return False
    return iw / ih <= NEARLY_SQUARE if screen >= 1.0 else iw / ih >= 1.0 / NEARLY_SQUARE


_pool: ThreadPoolExecutor | None = None


def _decoder_pool() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ttywall-photo")   # one decode at a time
    return _pool


class DecodeError(ValueError):
    """The bytes are not a picture we accept (the message never quotes them)."""


def decode(data: bytes, side: int = 0) -> Any:
    """An upright RGB ``PIL.Image`` of at most ``MAX_SIDE`` (and ``side`` on its long side, when given) without any
    metadata, from JPEG, PNG or WebP bytes."""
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
        if side and max(img.size) > side:
            img.thumbnail((side, side), Image.Resampling.BICUBIC, reducing_gap=2.0)
    except DecodeError:
        raise
    except Exception:  # noqa: BLE001 Pillow raises many things; none of their messages are worth showing
        raise DecodeError("not a JPEG, PNG or WebP picture") from None
    img.info.clear()
    return img


def _nbytes(image: Any) -> int:
    return image.size[0] * image.size[1] * 4       # Pillow keeps RGB in four bytes a pixel


@dataclass(frozen=True)
class Tile:
    """One photo of a wall (collage, polaroids) or of the strip of a filmstrip."""

    image: Any
    photo: Photo
    serial: int                      # when it came on: the lowest is the oldest
    slot: int = 0                    # polaroids: which of the places
    box: "W.Box | None" = None       # collage: its place, as fractions of the screen
    new: bool = False
    pick: "_Pick | None" = None      # filmstrip: how to give it back when it was never the large one


@dataclass(frozen=True)
class PhotoFrame:
    image: Any                       # PIL.Image, RGB, never modified
    photo: Photo
    seq: int
    new: bool = False                # shown for the first time since it was added to the source
    partner: Any = None              # the second picture of a pair
    partner_photo: Photo | None = None
    wall: str = ""                   # collage, polaroids or filmstrip; "" = one photo or a pair
    tiles: tuple[Tile, ...] = ()     # filmstrip: the small ones (``image`` is the large one); else all photos shown

    @property
    def photos(self) -> tuple[Photo, ...]:
        if self.wall and self.wall != "filmstrip" and self.tiles:
            return tuple(t.photo for t in self.tiles)
        first = (self.photo,) if self.partner_photo is None else (self.photo, self.partner_photo)
        return first + tuple(t.photo for t in self.tiles)

    @property
    def images(self) -> tuple[Any, ...]:
        both = (self.image,) if self.partner is None else (self.image, self.partner)
        return both + tuple(t.image for t in self.tiles)

    @property
    def nbytes(self) -> int:
        return sum(_nbytes(i) for i in {id(i): i for i in self.images}.values())


@dataclass(frozen=True)
class Still:
    """A small earlier picture of a ``PictureState``; ``image`` is None while it is fetched."""

    photo: Photo
    image: Any = None


@dataclass(frozen=True)
class PictureState:
    """What the picture page reads (hashable by identity of its images)."""

    listed: bool = False             # the source has listed its pictures (``current`` None: it has none)
    current: Photo | None = None     # what the source says is current
    shown: Photo | None = None       # the photo of ``image``: the current one, or the last good one
    image: Any = None
    error: str = ""                  # why the current one cannot be had, a kind word only
    earlier: tuple[Still, ...] = ()  # in time order
    history: bool = False            # ``earlier`` are pictures shown before, not the source's set


@dataclass
class _Fetch:
    """One picture by id, fetched once and kept while it is asked for."""

    token: Any
    image: Any = None
    error: str = ""
    task: asyncio.Task | None = None
    retry_at: float = 0.0
    backoff: float = BACKOFF_START
    last_want: float = 0.0


@dataclass
class _Board:
    """Per source: the last good picture and the small copies of earlier ones."""

    token: Any
    shown: Photo | None = None
    image: Any = None
    history: "deque[Still]" = field(default_factory=lambda: deque(maxlen=HISTORY))
    last_want: float = 0.0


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
    partner: tuple[str, str, int] | None = None     # (id, where it was taken from, place there)
    passed: tuple[str, ...] = ()     # partners of earlier photos passed over on the way to this one (ordered)


def _sort_key(order: str, p: Photo) -> tuple[float, str]:
    if order == "newest":
        return -(p.added or p.taken), p.id
    if order == "oldest":
        return (p.added or p.taken), p.id
    return (p.taken or p.added), p.id


def _digest(photo_id: str) -> str:
    return hashlib.sha256(photo_id.encode("utf-8", "replace")).hexdigest()[:12]


class Sequence:
    """Which photo comes when. Holds ids and sort keys only. ``shown``: what ``shown_text`` gave before a restart."""

    def __init__(self, order: str, rnd: random.Random, shown: str = "") -> None:
        self.order, self._rnd = order, rnd
        #: digests of the photos that were on the screen (shuffle: in this round), the latest last
        self.shown: dict[str, None] = dict.fromkeys(shown.split()[-SHOWN_MAX:])
        self.seen: set[str] | None = None     # None: nothing listed yet, so nothing is "new"
        self.remaining: list[str] = []        # shuffle: still to come in this round
        self.fresh: list[str] = []            # added since the first listing, shown next
        self.cursor: tuple[float, str] | None = None
        self.last = ""
        self.skip: set[str] = set()           # ordered: taken early as a partner, not due again this round
        self._keys: list[tuple[float, str]] = []

    def copy(self) -> "Sequence":
        """The same place in the same slideshow, to be moved on its own."""
        c = Sequence(self.order, self._rnd)
        c.shown, c.seen = dict(self.shown), None if self.seen is None else set(self.seen)
        c.remaining, c.fresh, c.skip = list(self.remaining), list(self.fresh), set(self.skip)
        c.cursor, c.last, c._keys = self.cursor, self.last, self._keys
        return c

    def mark(self, ids: Any, at: str = "") -> None:
        """These photos came on the screen. In an order the show goes on after the last one of ``shown``: that is
        ``at``, the photo whose turn it was; without one (only newly added ones came on) it stays where it was."""
        keep = _digest(at) if at else next(reversed(self.shown), "") if self.order != "shuffle" else ""
        for d in [_digest(i) for i in ids] + [keep]:
            if d:
                self.shown.pop(d, None)
                self.shown[d] = None
        while len(self.shown) > SHOWN_MAX:
            del self.shown[next(iter(self.shown))]

    def shown_text(self) -> str:
        return " ".join(self.shown)

    def _resume(self, photos: dict[str, Photo]) -> None:
        """The first listing after a restart: go on where the show was instead of beginning again."""
        if not self.shown:
            return
        by_digest = {_digest(i): i for i in photos}
        done = [by_digest[d] for d in self.shown if d in by_digest]
        if not done:                                        # another library, or all of them are gone
            self.shown.clear()
            return
        self.last = done[-1]
        if self.order == "shuffle":
            self.remaining = sorted(set(photos) - set(done))  # empty: the round was complete, a new one begins
            self._rnd.shuffle(self.remaining)
        else:
            self.cursor = _sort_key(self.order, photos[done[-1]])

    def update(self, photos: dict[str, Photo], mark_new: bool = True) -> None:
        """``mark_new`` False: an id that appears is not a newly added photo (another day's memories)."""
        if self.order != "shuffle":
            self._keys = sorted(_sort_key(self.order, p) for p in photos.values())
        ids = set(photos)
        if self.seen is None:
            self.seen = ids
            self._resume(photos)
            return
        new = ids - self.seen
        self.fresh = [i for i in self.fresh if i in ids]
        self.remaining = [i for i in self.remaining if i in ids]
        if mark_new:
            self.fresh += sorted(new, key=lambda i: (photos[i].added or photos[i].taken, i))
        elif self.order == "shuffle" and self.remaining:     # they join the running round
            for i in sorted(new):
                self.remaining.insert(self._rnd.randrange(len(self.remaining) + 1), i)
        self.skip &= ids
        self.seen = ids

    def take(self, total: int) -> _Pick | None:
        if not self.seen:
            return None
        passed: list[str] = []
        if self.fresh:
            i, new, before = self.fresh.pop(0), True, self.cursor
        else:
            new, before = False, self.cursor
            if self.order == "shuffle":
                if not self.remaining:
                    if self.last:                       # a round is over: the next one starts from nothing shown
                        self.shown.clear()
                    self.remaining = sorted(self.seen)
                    self._rnd.shuffle(self.remaining)
                    if len(self.remaining) > 1 and self.remaining[0] == self.last:
                        self.remaining.append(self.remaining.pop(0))
                i = self.remaining.pop(0)
            else:
                k = 0 if self.cursor is None else bisect.bisect_right(self._keys, self.cursor)
                for _ in range(len(self._keys) + 1):
                    self.cursor = self._keys[k % len(self._keys)]
                    i = self.cursor[1]
                    if i not in self.skip:
                        break
                    self.skip.discard(i)
                    passed.append(i)
                    k = k % len(self._keys) + 1
        self.last = i
        if self.order == "shuffle":
            pos = total - len(self.remaining)
        else:
            pos = next((n for n, k in enumerate(self._keys, 1) if k[1] == i), 0)
        return _Pick(i, max(1, min(total, pos)), new, before, passed=tuple(passed))

    def upcoming(self, n: int) -> list[str]:
        """The ids that come next, at most ``n``, in this round only (nothing is taken)."""
        out = list(self.fresh[:n])
        if self.order == "shuffle":
            rest: Any = self.remaining
        else:
            k = 0 if self.cursor is None else bisect.bisect_right(self._keys, self.cursor)
            rest = (i for _key, i in self._keys[k:k + n + len(self.skip)] if i not in self.skip)
        for i in rest:
            if len(out) >= n:
                break
            if i not in out:
                out.append(i)
        return out

    def claim(self, i: str) -> tuple[str, str, int]:
        """Take one of the ``upcoming`` ids early (the second photo of a pair): it has had its turn."""
        for where, ids in (("fresh", self.fresh), ("remaining", self.remaining)):
            if i in ids:
                n = ids.index(i)
                del ids[n]
                return i, where, n
        self.skip.add(i)
        return i, "skip", 0

    def untake(self, p: _Pick) -> None:
        """A pick that was not shown goes back to the front."""
        if self.seen is None:
            return
        if p.partner is not None:
            i, where, n = p.partner
            if where == "skip":
                self.skip.discard(i)
            elif i in self.seen:
                (self.fresh if where == "fresh" else self.remaining).insert(n, i)
        if p.id not in self.seen:
            return
        self.skip.update(i for i in p.passed if i in self.seen)      # they have had their turn: pass them again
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
    next: "tuple[PhotoFrame, int, tuple[_Pick, ...]] | None" = None     # frame, position, the picks it took
    wall: str = ""                        # collage, polaroids, filmstrip or ""
    shown: PhotoFrame | None = None       # a wall: what was last on the screen (kept while a removed photo goes)
    serial: int = 0                       # of the last tile that came on
    held: "deque[tuple[PhotoFrame, int]]" = field(default_factory=lambda: deque(maxlen=HELD))
    since: float = 0.0
    last_want: float = 0.0
    pair: float = 0.0                     # the screen's shape when two photos may share a frame, else 0
    key: tuple = ()
    ahead: "dict[str, tuple[Photo, Any]]" = field(default_factory=dict)   # looked at for a pair, not yet shown
    retry_at: float = 0.0
    backoff: float = BACKOFF_START
    task: asyncio.Task | None = None
    past: "deque[tuple[PhotoFrame, int]]" = field(default_factory=lambda: deque(maxlen=HELD))    # shown before this one
    future: "list[tuple[PhotoFrame, int]]" = field(default_factory=list)  # a view that stepped back: what comes again
    private: bool = False                 # one display's own view
    paused: bool = False
    asked: bool = False                   # a step forward is wanted as soon as the next picture is there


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
                 rnd: random.Random | None = None, state: Any = None) -> None:
        """``state``: where the shown photos are kept across a restart (the ``Store``: ``photo_shown`` and
        ``set_photo_shown``), None = in memory only."""
        self.provider, self.clock, self.linger, self.on_frame = provider, clock, linger, on_frame
        self.saved = state
        self.autorun = autorun
        self._rnd = rnd or random.Random()
        self._shows: dict[tuple, _Show] = {}
        self._memory: OrderedDict[tuple, tuple[Any, Sequence]] = OrderedDict()
        self._reaper: asyncio.Task | None = None
        self._logged: set[tuple[str, str]] = set()
        self._seq = 0
        self._stills: dict[tuple[str, str, int], _Fetch] = {}
        self._boards: dict[str, _Board] = {}
        self._gate: asyncio.Semaphore | None = None

    # ---- still pictures (scene ``picture``) ----------------------------------------------------------------

    def picture_set(self, source: str, *, fetch: bool = True) -> PictureState:
        """The source's current picture (``photos()[0]``) and up to ``EARLIER`` others: the source's other pictures
        when it lists several, else small copies of those shown here before (``HISTORY_STEP`` apart, one day).
        Never blocks; ``fetch`` False (a dark screen) starts nothing. Call on every render pass that shows it."""
        src = self.provider(source)
        if src is None:
            return PictureState()
        now = self.clock()
        board = self._boards.get(source)
        if board is None or board.token != src.token:
            board = self._boards[source] = _Board(src.token)
        board.last_want = now
        lst = self._listing(src)
        if lst is None:
            return PictureState(False, None, board.shown, board.image, "", tuple(board.history), True)
        photos = [p for p in list(lst)[:MAX_PHOTOS] if isinstance(p, Photo) and isinstance(p.id, str)
                  and 0 < len(p.id) <= MAX_ID]
        if not photos:
            board.shown = board.image = None
            return PictureState(True)
        current = photos[0]
        got = self._still(src, source, current, 0, fetch)
        if got is not None and got.image is not None and got.image is not board.image:
            board.shown, board.image = current, got.image
            self._remember(board, current, got.image, now)
        elif got is not None and got.image is not None:
            board.shown = current
        error = got.error if got is not None else ""
        others = {p.id: p for p in photos}
        if len(others) > 1:
            ordered = sorted(others.values(), key=lambda p: (p.taken, p.id))
            if len(ordered) > EARLIER:
                at = next((i for i, p in enumerate(ordered) if p.id == current.id), 0)
                step = len(ordered) / EARLIER
                picked = [int(i * step) for i in range(EARLIER)]
                if at not in picked:                       # the one on the screen is always among them
                    picked[min(range(EARLIER), key=lambda i: abs(picked[i] - at))] = at
                ordered = [ordered[i] for i in sorted(picked)]
            small = []
            for p in ordered:
                one = self._still(src, source, p, THUMB_SIDE, fetch)
                small.append(Still(p, None if one is None else one.image))
            return PictureState(True, current, board.shown, board.image, error, tuple(small))
        return PictureState(True, current, board.shown, board.image, error, tuple(board.history), True)

    @staticmethod
    def _remember(board: _Board, photo: Photo, image: Any, now: float) -> None:
        taken = photo.taken
        if not taken:
            return
        while board.history and board.history[0].photo.taken < taken - HISTORY_SPAN:
            board.history.popleft()
        if board.history and taken - board.history[-1].photo.taken < HISTORY_STEP:
            return
        small = image.copy()
        small.thumbnail((THUMB_SIDE, THUMB_SIDE))
        board.history.append(Still(photo, small))

    def _still(self, src: Any, source: str, photo: Photo, side: int, fetch: bool) -> _Fetch | None:
        key = (source, photo.id, side)
        now = self.clock()
        s = self._stills.get(key)
        if s is not None and s.token != src.token:
            self._drop_still(key)
            s = None
        if s is None:
            if not fetch or (side and len(self._stills) >= MAX_STILLS):     # the current picture always has a place
                return None
            s = self._stills[key] = _Fetch(src.token)
        s.last_want = now
        if fetch and s.image is None and now >= s.retry_at and (s.task is None or s.task.done()):
            s.task = asyncio.get_running_loop().create_task(self._fetch_still(key, s), name=f"picture:{source}")
        if self.autorun and (self._reaper is None or self._reaper.done()):
            self._reaper = asyncio.get_running_loop().create_task(self._reap_loop(), name="photo-reaper")
        return s

    async def _fetch_still(self, key: tuple[str, str, int], s: _Fetch) -> None:
        source, photo_id, side = key
        if self._gate is None:
            self._gate = asyncio.Semaphore(2)
        try:
            async with self._gate:
                src = self.provider(source)
                if src is None:
                    raise ConnectionError("the source is not running")
                ask = photo_id + THUMB if side and getattr(src.plugin, "small_pictures", False) else photo_id
                data = await asyncio.wait_for(src.plugin.picture(src.ctx, ask), STILL_TIMEOUT)
                image = await asyncio.get_running_loop().run_in_executor(_decoder_pool(), decode, data,
                                                                        *((side,) if side else ()))
            self._make_room(_nbytes(image))
            if self.held_bytes() + _nbytes(image) > MAX_MEMORY:
                raise DecodeError("no room for the picture")
            s.image, s.error, s.backoff = image, "", BACKOFF_START
            self._logged = {k for k in self._logged if k[0] != source or k[1] == "list"}
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 anything a source does is a failure of that picture
            kind = _kind(e)
            if (source, kind) not in self._logged:       # the kind only: a message may hold a URL
                self._logged.add((source, kind))
                log.warning("a picture of source %s could not be shown (%s)", source, kind)
            s.error = kind
            s.retry_at = self.clock() + (AUTH_WAIT if kind == "auth" else s.backoff)
            s.backoff = min(s.backoff * 2, BACKOFF_MAX)
        self._changed()

    def _drop_still(self, key: tuple[str, str, int]) -> None:
        s = self._stills.pop(key, None)
        if s is not None and s.task is not None:
            s.task.cancel()

    # ---- demand ------------------------------------------------------------------------------------------

    @staticmethod
    def _variant(key: tuple) -> str:
        return "|".join(str(k) for k in key[1:])          # order, duration, and the shape or layout

    def _sequence(self, key: tuple) -> Sequence:
        shown = self.saved.photo_shown(key[0], self._variant(key)) if self.saved is not None else ""
        return Sequence(key[1], self._rnd, shown)

    @staticmethod
    def key(source: str, order: str, duration: float, pair: float = 0.0, wall: str = "") -> tuple:
        base = (source, order, float(duration))
        if wall:
            return (*base, round(float(pair) or 1.78, 2), wall)
        return (*base, round(float(pair), 2)) if pair else base

    def want(self, source: str, order: str, duration: float, pair: float = 0.0, wall: str = "") -> PhotoState:
        """Demand for one slideshow (call on every render pass that shows it). Never blocks. ``pair``: the shape
        (width / height) of a screen that may show two photos at once, 0 = one at a time. ``wall``: ``collage``,
        ``polaroids`` or ``filmstrip``, then ``pair`` is the screen's shape."""
        key = self.key(source, order, duration, pair, wall)
        now = self.clock()
        s = self._shows.get(key)
        if s is None:
            if self._full(wall):
                return PhotoState(error="too many slideshows")
            token, seq = self._memory.pop(key, (None, None))
            s = self._shows[key] = _Show(source, order, float(duration), seq or self._sequence(key), token=token,
                                         pair=key[3] if len(key) > 3 else 0.0, wall=wall, key=key)
            s.since = s.last_want = now
            if self.autorun:
                loop = asyncio.get_running_loop()
                s.task = loop.create_task(self._run(key), name=f"photos:{source}")
        if now - s.last_want > ACTIVE and s.next is not None and now - s.since >= s.duration:
            frame, position, picks = s.next      # back after a pause (a page rotation): start with the photo that is
            s.next = None                        # due, not with the old one for half a second
            self._show(s, frame, position, picks)
        s.last_want = now
        self._start_reaper()
        return s.state

    def _start_reaper(self) -> None:
        if self.autorun and (self._reaper is None or self._reaper.done()):
            self._reaper = asyncio.get_running_loop().create_task(self._reap_loop(), name="photo-reaper")

    def _full(self, wall: str) -> bool:
        box = wall.startswith("row")
        return sum(s.wall.startswith("row") == box for s in self._shows.values()) >= (MAX_BOX_SHOWS if box else MAX_SHOWS)

    # ---- one display's own view (keys on a photo page) ---------------------------------------------------

    def _view_key(self, display: str) -> tuple | None:
        return next((k for k, s in self._shows.items() if s.private and k[-1] == display), None)

    def browse(self, display: str, source: str, order: str, duration: float, pair: float = 0.0,
               wall: str = "") -> str:
        """Give ``display`` a view of its own of this slideshow, starting at the picture it shows now. "" = there is
        one, else why not: ``none`` (nothing shown yet) or ``full`` (too many slideshows)."""
        base = self.key(source, order, duration, pair, wall)
        key = (*base, "view", display)
        now = self.clock()
        if key in self._shows:
            self._shows[key].last_want = now
            return ""
        self.end_view(display)
        shared = self._shows.get(base)
        if shared is None or shared.state.frame is None:
            return "none"
        if self._full(wall):
            return "full"
        seq = shared.seq.copy()
        st = shared.state
        s = _Show(source, order, float(duration), seq, PhotoState(st.frame, st.count, st.position), shared.token,
                  shared.listing, shared.photos, pair=shared.pair, wall=wall, key=key, private=True,
                  shown=shared.shown, serial=shared.serial, since=now, last_want=now,
                  next=shared.next)                          # prepared for the others: it is next here too
        s.past.extend(shared.past)
        self._shows[key] = s
        if self.autorun:
            s.task = asyncio.get_running_loop().create_task(self._run(key), name=f"photos:{source}")
        self._start_reaper()
        return ""

    def view_state(self, display: str, source: str, order: str, duration: float, pair: float = 0.0,
                   wall: str = "", *, paused: bool = False) -> PhotoState | None:
        """The demand for a display's own view (as ``want``), or None when it has none for these settings."""
        s = self._shows.get((*self.key(source, order, duration, pair, wall), "view", display))
        if s is None:
            return None
        now = self.clock()
        if s.paused and not paused:
            s.since = now                                    # the picture gets its full time again
        s.paused, s.last_want = paused, now
        return s.state

    def step(self, display: str, direction: int) -> bool:
        """The view of ``display`` one picture on (+1) or back (-1). False when there is none to go back to."""
        key = self._view_key(display)
        if key is None:
            return False
        s = self._shows[key]
        s.last_want = self.clock()
        if direction < 0:
            s.asked = False                                  # a step forward still waiting for its picture is off
            if not s.past:
                return False
            if s.state.frame is not None:
                s.future.append((s.state.frame, s.state.position))
            self._put(s, *s.past.pop())
        elif s.future:
            if s.state.frame is not None:
                s.past.append((s.state.frame, s.state.position))
            self._put(s, *s.future.pop())
        elif s.next is not None:
            frame, position, picks = s.next
            s.next = None
            self._show(s, frame, position, picks)
        else:
            s.asked = True                                   # the tick shows it when it is there
        return True

    def end_view(self, display: str) -> None:
        key = self._view_key(display)
        if key is not None:
            self._stop(key)
            self._changed()

    def _put(self, s: _Show, frame: PhotoFrame, position: int) -> None:
        s.state.frame, s.state.position = frame, position
        s.since = self.clock()
        self._changed()

    def drawn(self, source: str, order: str, duration: float, pair: float = 0.0, wall: str = "") -> PhotoState:
        """The state of exactly this slideshow, for drawing what ``want`` asked for. Called from the graphics worker
        thread: one lookup, no loop over the slideshows and no call into the source."""
        s = self._shows.get(self.key(source, order, duration, pair, wall))
        return s.state if s is not None else PhotoState(error="too many slideshows")      # else ``want`` had made it

    def peek(self, source: str, order: str, duration: float, pair: float = 0.0, wall: str = "") -> PhotoState:
        """What is known without fetching anything: the running show (of this shape, else any with these settings),
        else only how many photos the source lists."""
        key = self.key(source, order, duration, pair, wall)
        shows = [self._shows.get(key)] if key in self._shows else []
        shows += [s for k, s in self._shows.items()
                  if k[:3] == key[:3] and not s.private and s.wall.startswith("row") == wall.startswith("row")]
        for s in shows:
            if s is not None and s.state.count is not None:
                return s.state
        src = self.provider(source)
        lst = self._listing(src) if src is not None else None
        return PhotoState(count=None if lst is None else len(lst))

    def held_bytes(self) -> int:
        images = {}
        for s in self._shows.values():
            for f in self._frames(s):
                for image in f.images:
                    images[id(image)] = _nbytes(image)
            for _photo, image in s.ahead.values():
                images[id(image)] = _nbytes(image)
        stills = [f.image for f in self._stills.values()]
        for b in self._boards.values():
            stills += [b.image, *(h.image for h in b.history)]
        images.update({id(i): _nbytes(i) for i in stills if i is not None})
        return sum(images.values())

    @staticmethod
    def _frames(s: _Show) -> list[PhotoFrame]:
        out = [s.state.frame] if s.state.frame is not None else []
        if s.next is not None:
            out.append(s.next[0])
        if s.shown is not None and s.shown is not s.state.frame:
            out.append(s.shown)
        return out + [f for f, _pos in (*s.held, *s.past, *s.future)]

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
            if s.private:
                self._stop(s.key)
                return
            self._clear(s)
            s.seq = self._sequence(s.key)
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
            self._untake(s)                                  # a new photo goes first
        s.photos = photos
        if not photos:
            s.shown = None
        s.seq.update(photos, getattr(src.plugin, "marks_new", True))
        if s.next is not None and any(p.id not in photos for p in s.next[0].photos):
            self._untake(s)                                  # the one of a pair that stays gets its turn back
        s.ahead = {i: a for i, a in s.ahead.items() if i in photos}
        for old in (s.held, s.past, s.future):
            kept = [(f, pos) for f, pos in old if all(p.id in photos for p in f.photos)]
            old.clear()
            old.extend(kept)
        s.state.count = len(photos)
        if s.state.frame is not None and any(p.id not in photos for p in s.state.frame.photos):
            s.state.frame, s.state.position = None, 0        # removed photos disappear at once
        s.retry_at = 0.0
        if had_fresh != s.seq.fresh or s.state.frame is None:
            self._changed()

    def _untake(self, s: _Show) -> None:
        """The prepared frame is not shown: what it took goes back, the last first."""
        if s.next is not None:
            for pick in reversed(s.next[2]):
                s.seq.untake(pick)
            s.next = None

    # ---- pictures ----------------------------------------------------------------------------------------

    def _cached(self, source: str, photo: Photo) -> Any:
        """The decoded picture of a photo, when a slideshow of the source holds it."""
        for s in self._shows.values():
            if s.source == source:
                for f in self._frames(s):
                    if f.wall and f.wall != "filmstrip":
                        continue                          # reduced pictures
                    if f.photo == photo:
                        return f.image
                    if f.partner_photo == photo:
                        return f.partner
                held = s.ahead.get(photo.id)
                if held is not None and held[0] == photo:
                    return held[1]
        return None

    def _same_frame(self, source: str, photo: Photo, partner: Photo | None) -> PhotoFrame | None:
        for s in self._shows.values():
            if s.source == source:
                for f in self._frames(s):
                    if not f.wall and f.photo == photo and f.partner_photo == partner:
                        return f
        return None

    def _make_room(self, need: int) -> None:
        while self.held_bytes() + need > MAX_MEMORY:
            victim = max((s for s in self._shows.values() if s.held or s.past),
                         key=lambda s: len(s.held) + len(s.past), default=None)
            if victim is not None:
                for old in (victim.held, victim.past):
                    if old:
                        old.popleft()
                continue
            looked = next((s for s in self._shows.values() if s.ahead), None)
            if looked is None:
                return
            looked.ahead.pop(next(iter(looked.ahead)))

    async def _fetch(self, s: _Show, photo: Photo, side: int = 0) -> Any:
        src = self.provider(s.source)
        if src is None:
            raise ConnectionError("the source is not running")
        data = await asyncio.wait_for(src.plugin.picture(src.ctx, photo.id), FETCH_TIMEOUT)
        return await asyncio.get_running_loop().run_in_executor(_decoder_pool(), decode, data, *((side,) if side else ()))

    def _failed(self, s: _Show, e: BaseException) -> str:
        kind = _kind(e)
        if (s.source, kind) not in self._logged:        # the kind only: a message may hold a URL or an id
            self._logged.add((s.source, kind))
            log.warning("a photo of source %s could not be shown (%s)", s.source, kind)
        return kind

    async def _image(self, s: _Show, photo: Photo) -> Any:
        img = self._cached(s.source, photo)
        if img is None:
            img = await self._fetch(s, photo)
            self._make_room(_nbytes(img))
            self._logged = {k for k in self._logged if k[0] != s.source or k[1] == "list"}
        if max(img.size) < MIN_LONG:
            raise DecodeError("picture too small")
        return img

    async def _partner(self, s: _Show, first: str) -> tuple[Photo, Any] | None:
        """A second photo for the frame among the next few. The sizes a source names only say which to look at first:
        the picture itself decides. One that does not suit is kept until its turn, so it is fetched once."""
        ids = [i for i in s.seq.upcoming(PAIR_AHEAD) if i != first and i in s.photos]
        s.ahead = {i: a for i, a in s.ahead.items() if i in ids or i == first}

        def unlikely(i: str) -> bool:
            p = s.photos[i]
            return bool(p.width and p.height) and not pairable(p.width, p.height, s.pair)

        for i in sorted(ids, key=unlikely):
            photo = s.photos.get(i)
            if photo is None:
                continue
            try:
                img = await self._image(s, photo)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 it is skipped here and tried again when it is its turn
                if self._failed(s, e) in DOWN:
                    return None
                continue
            if i not in s.photos:                               # removed while it was fetched
                continue
            if pairable(*img.size, s.pair):
                return photo, img
            s.ahead[i] = (photo, img)
        return None

    async def _prepare(self, s: _Show) -> "tuple[PhotoFrame, int, tuple[_Pick, ...]] | None":
        if s.wall:
            return await self._prepare_wall(s)
        failed: list[tuple[_Pick, str]] = []
        for _ in range(min(ATTEMPTS, len(s.photos))):
            pick = s.seq.take(len(s.photos))
            if pick is None:
                break
            photo = s.photos[pick.id]
            partner: tuple[Photo, Any] | None = None
            try:
                img = await self._image(s, photo)
                if s.pair and pick.id in s.photos and pairable(*img.size, s.pair):
                    partner = await self._partner(s, pick.id)
            except asyncio.CancelledError:
                s.seq.untake(pick)
                raise
            except Exception as e:  # noqa: BLE001 anything a source does is a failure of that picture
                kind = self._failed(s, e)
                failed.append((pick, kind))
                if kind == "auth":
                    break
                continue
            if pick.id not in s.photos:                     # removed while it was fetched
                continue
            s.ahead.pop(pick.id, None)
            second = None
            if partner is not None and partner[0].id in s.photos:
                second = partner[0]
                s.ahead.pop(second.id, None)
                new = pick.new or second.id in s.seq.fresh
                pick = replace(pick, partner=s.seq.claim(second.id), new=new)
            frame = self._same_frame(s.source, photo, second)
            if frame is None:
                self._seq += 1
                frame = PhotoFrame(img, photo, self._seq, pick.new,
                                   partner[1] if second is not None else None, second)
            elif frame.new != pick.new:
                frame = replace(frame, new=pick.new)
            s.state.error, s.backoff = "", BACKOFF_START
            return frame, pick.position, (pick,)
        self._give_up(s, failed)
        return None

    def _give_up(self, s: _Show, failed: list[tuple[_Pick, str]]) -> None:
        """Nothing could be prepared: say so and wait."""
        if not failed:
            return
        if all(kind in DOWN for _p, kind in failed):
            for pick, _kind_ in reversed(failed):
                s.seq.untake(pick)
        s.state.error = failed[-1][1]
        s.retry_at = self.clock() + (AUTH_WAIT if failed[-1][1] == "auth" else s.backoff)
        s.backoff = min(s.backoff * 2, BACKOFF_MAX)
        self._changed()

    # ---- walls (collage, polaroids, filmstrip) -------------------------------------------------------------

    async def _take(self, s: _Show, n: int, on: set[str], wall: str, side: int,
                    failed: list[tuple[_Pick, str]]) -> "tuple[list[tuple[_Pick, Photo, Any]], tuple | None]":
        """Up to ``n`` further photos that are not on the screen and may have a place, with their pictures; and, for a
        screen on which none may, the first of the others (to be shown whole)."""
        got: list[tuple[_Pick, Photo, Any]] = []
        other: tuple | None = None
        again: list[_Pick] = []
        passed: list[_Pick] = []                             # no place for them here
        used, size = set(on), 0
        for _ in range(min(2 * len(s.photos), n + 8)):
            if len(got) >= n:
                break
            pick = s.seq.take(len(s.photos))
            if pick is None:
                break
            photo = s.photos[pick.id]
            if pick.id in used:
                if all(p.id != pick.id for p in again):
                    again.append(pick)
                continue
            used.add(pick.id)
            if other is not None and photo.width and photo.height and not W.eligible(wall, photo.width, photo.height):
                passed.append(pick)                          # the listing says enough: no fetch
                continue
            try:
                if side:
                    img = await self._fetch(s, photo, side)
                    self._make_room(size + _nbytes(img))
                    if self.held_bytes() + size + _nbytes(img) > MAX_MEMORY:
                        s.seq.untake(pick)                   # the bound: fewer tiles
                        break
                    if max(img.size) < MIN_LONG:
                        raise DecodeError("picture too small")
                else:
                    img = await self._image(s, photo)
            except asyncio.CancelledError:
                for p, _photo, _img in reversed(got):
                    s.seq.untake(p)
                s.seq.untake(pick)
                raise
            except Exception as e:  # noqa: BLE001 anything a source does is a failure of that picture
                kind = self._failed(s, e)
                failed.append((pick, kind))
                if kind in DOWN:
                    break
                continue
            if pick.id not in s.photos:
                continue
            if W.eligible(wall, *img.size):
                got.append((pick, photo, img))
                size += _nbytes(img)
            elif other is None:
                other = (pick, photo, img)
            else:
                passed.append(pick)
        if not got:                                          # ``other`` alone is shown: the rest keep their turn
            for pick in reversed(passed):
                s.seq.untake(pick)
        if got:                                              # the source failed after some: they keep their turn
            for pick, kind in reversed(failed):
                if kind in DOWN:
                    s.seq.untake(pick)
        if s.seq.order == "shuffle":
            for pick in reversed(again):
                s.seq.untake(pick)
        return got, other

    def _tile(self, s: _Show, pick: _Pick, photo: Photo, img: Any, slot: int = 0, keep: bool = False) -> Tile:
        s.serial += 1
        return Tile(img, photo, s.serial, slot, new=pick.new, pick=pick if keep else None)

    def _wall_frame(self, s: _Show, image: Any, photo: Photo, tiles: "tuple[Tile, ...]", new: bool = False) -> PhotoFrame:
        self._seq += 1
        return PhotoFrame(image, photo, self._seq, new, wall=s.wall, tiles=tiles)

    @staticmethod
    def _arranged(s: _Show, tiles: list[Tile], newest_goes: bool = False) -> list[Tile]:
        """A collage's places: when too much would be cut, one tile fewer (down to ``W.FEWEST``): the oldest goes, or
        the last taken when the collage is filled."""
        tiles = sorted(tiles, key=lambda t: t.serial)[-W.PLACES["collage"]:]
        while len(tiles) > 1:
            boxes, worst = W.arrange(tuple(t.image.size for t in tiles), s.pair)
            if worst <= CROP_MAX or len(tiles) <= W.FEWEST:
                return [replace(t, box=b) for t, b in zip(tiles, boxes)]
            tiles = tiles[:-1] if newest_goes else tiles[1:]
        return [replace(t, box=None) for t in tiles]

    async def _prepare_wall(self, s: _Show) -> "tuple[PhotoFrame, int, tuple[_Pick, ...]] | None":
        """The next state of a collage or of the polaroids (``_prepare_strip`` for a filmstrip), or None when nothing
        on the screen has to change."""
        if s.wall == "filmstrip":
            return await self._prepare_strip(s)
        old = s.shown
        slots = s.wall != "collage"                           # polaroids and rows: places that keep their number
        tiles = [replace(t, photo=s.photos[t.photo.id], new=False) for t in (old.tiles if old else ())
                 if t.photo.id in s.photos]
        # the same screen again, without the "new" mark, or without the photos that were removed
        stale = old is not None and bool(tiles) and (len(tiles) != len(old.tiles) or any(t.new for t in old.tiles))
        places = min(W.PLACES[s.wall], len(s.photos))
        want = places - len(tiles)
        on = {t.photo.id for t in tiles}
        failed: list[tuple[_Pick, str]] = []
        got, other = [], None
        if any(i not in on for i in s.photos):
            got, other = await self._take(s, max(1, want), on, s.wall, W.TILE_SIDE[s.wall], failed)
            got = [g for g in got if g[1].id in s.photos]
        tiles = [t for t in tiles if t.photo.id in s.photos]
        position = s.state.position
        picks: list[_Pick] = []
        # a collage that had to leave a place empty does not move every tile at each step to fill it again
        fill = want > 0 and (slots or old is None or len(tiles) < len(old.tiles) or not old.tiles
                             or len(s.photos) <= W.PLACES["collage"])
        if got:
            if fill:                                          # places to fill
                free = [i for i in range(W.PLACES[s.wall]) if i not in {t.slot for t in tiles}]
                added = [self._tile(s, pick, photo, img, slot=slot) for (pick, photo, img), slot in zip(got, free)]
                tiles += added
                if s.wall == "collage":
                    # a first collage takes fewer; later the oldest goes, so that every photo gets its turn
                    tiles = self._arranged(s, tiles, newest_goes=len(added) == len(tiles))
                    # what did not fit comes first next time
                    kept = {t.photo.id for t in tiles}
                    for pick, photo, _img in reversed(got):
                        if photo.id not in kept:
                            s.seq.untake(pick)
                    got = [g for g in got if g[1].id in kept]
                picks = [pick for pick, _photo, _img in got]
            else:
                pick, photo, img = got[0]
                picks = [pick]
                oldest = min(tiles, key=lambda t: t.serial)
                tile = self._tile(s, pick, photo, img)
                if slots:
                    tiles[tiles.index(oldest)] = replace(tile, slot=oldest.slot)
                else:
                    fits = [t for t in tiles if t.box is not None
                            and W.lost_by_filling(*img.size, *W.box_shape(t.box, s.pair)) <= CROP_MAX]
                    # one tile changes; only when the photo fits none, or a tile has stayed too long, all move
                    if fits and tile.serial - oldest.serial <= 2 * len(tiles):
                        out = min(fits, key=lambda t: t.serial)
                        tiles[tiles.index(out)] = replace(tile, box=out.box)
                    else:
                        if len(tiles) >= W.PLACES["collage"]:
                            tiles.remove(oldest)
                        tiles = self._arranged(s, tiles + [tile])
            position = picks[-1].position if picks else position
        elif not tiles and other is not None:                 # nothing may have a tile: one photo, whole
            pick, photo, img = other
            s.state.error, s.backoff = "", BACKOFF_START
            frame = self._wall_frame(s, img, photo, (), pick.new)
            return frame, pick.position, (pick,)
        elif not stale:
            if failed:
                self._give_up(s, failed)
            elif any(i not in on for i in s.photos):
                s.retry_at = self.clock() + s.duration        # nothing else suits this layout
            return None
        if not tiles:
            return None
        if failed and not got:
            self._give_up(s, failed)
        else:
            s.state.error, s.backoff = "", BACKOFF_START
        if s.wall == "collage" and not picks and len(tiles) != len(old.tiles if old else ()):
            tiles = self._arranged(s, tiles)                  # one was removed
        elif slots:                                           # the places are counted from the number of prints
            tiles = [replace(t, slot=i) for i, t in enumerate(sorted(tiles, key=lambda t: t.slot))]
        newest = max(tiles, key=lambda t: t.serial)
        return self._wall_frame(s, newest.image, newest.photo, tuple(tiles)), position, tuple(picks)

    async def _prepare_strip(self, s: _Show) -> "tuple[PhotoFrame, int, tuple[_Pick, ...]] | None":
        """A filmstrip: the strip is a queue of the photos that will be large next. A newly added photo goes in front."""
        old = s.shown
        queue = [replace(t, photo=s.photos[t.photo.id]) for t in (old.tiles if old else ()) if t.photo.id in s.photos]
        current = old.photo.id if old is not None and old.photo.id in s.photos else None
        if len(s.photos) == 1 and current is not None and not old.new and not old.tiles:
            return None                                       # one photo: nothing moves
        picks: list[_Pick] = []
        failed: list[tuple[_Pick, str]] = []
        big: tuple | None = None                              # (photo, image, position, new)

        def small(taken: tuple) -> Tile:                      # a panorama that was due: it goes into the strip
            pick, tile_photo, tile_img = taken
            tile_img = tile_img.copy()                        # the full picture may belong to another slideshow
            tile_img.thumbnail((W.TILE_SIDE["filmstrip"],) * 2)
            picks.append(pick)
            return self._tile(s, pick, tile_photo, tile_img, keep=True)

        front: list[Tile] = []
        if s.seq.fresh:
            got, other = await self._take(s, 1, {t.photo.id for t in queue}, "filmstrip", 0, failed)
            if got and (got[0][0].new or not queue):
                pick, photo, img = got[0]
                big = (photo, img, pick.position, pick.new)
            elif got:                                         # the new one has no large place: the strip goes on
                s.seq.untake(got[0][0])
            if other is not None and (big is not None or queue):
                front.append(small(other))
            elif other is not None:
                pick, photo, img = other
                big = (photo, img, pick.position, pick.new)
            if big is not None and got:
                picks.append(got[0][0])
            elif big is not None:
                picks.append(other[0])
            elif failed and not front and not got:
                self._give_up(s, failed)
                return None
        while queue and big is None:
            # a panorama had its turn in the strip: it is not shown large while another photo waits
            k = next((n for n, t in enumerate(queue) if not is_panorama(*t.image.size)), 0)
            tile = queue[k]
            del queue[:k + 1]
            pick = tile.pick
            try:
                img = await self._image(s, tile.photo)
            except asyncio.CancelledError:
                for p in reversed(picks):
                    s.seq.untake(p)
                raise
            except Exception as e:  # noqa: BLE001
                if self._failed(s, e) in DOWN:
                    for p in reversed(picks):
                        s.seq.untake(p)
                    s.state.error = _kind(e)
                    s.retry_at = self.clock() + s.backoff
                    s.backoff = min(s.backoff * 2, BACKOFF_MAX)
                    self._changed()
                    return None
                continue
            if tile.photo.id in s.photos:
                big = (tile.photo, img, pick.position if pick else 0, tile.new)
        if big is None:
            got, other = await self._take(s, 1, {t.photo.id for t in queue + front}, "filmstrip", 0, failed)
            first = got[0] if got else other
            if first is None:
                for p in reversed(picks):
                    s.seq.untake(p)
                self._give_up(s, failed)
                return None
            if got and other is not None:
                front.append(small(other))
            pick, photo, img = first
            picks.append(pick)
            big = (photo, img, pick.position, pick.new)
        queue = front + queue
        photo, img, position, new = big
        queue = [t for t in queue if t.photo.id != photo.id and t.photo.id in s.photos]
        length = min(W.PLACES["filmstrip"], len(s.photos) - 1)
        for tile in reversed(queue[length:]):                 # pushed out: it keeps its turn
            if tile.pick is not None:
                s.seq.untake(tile.pick)
        queue = queue[:length]
        if len(queue) < length:
            on = {photo.id} | {t.photo.id for t in queue}
            got, other = await self._take(s, length - len(queue), on, "strip", W.TILE_SIDE["filmstrip"], failed)
            for pick, tile_photo, tile_img in got:
                if tile_photo.id in s.photos and len(queue) < length:
                    picks.append(pick)
                    queue.append(self._tile(s, pick, tile_photo, tile_img, keep=True))
        if photo.id not in s.photos:
            return None
        queue = [t for t in queue if t.photo.id in s.photos]
        s.state.error, s.backoff = "", BACKOFF_START
        return self._wall_frame(s, img, photo, tuple(queue), new), position, tuple(picks)

    def _show(self, s: _Show, frame: PhotoFrame, position: int, picks: tuple[_Pick, ...]) -> None:
        """``picks``: what was taken for it; none for a picture shown again while the source cannot deliver."""
        old = s.state.frame
        if s.wall:
            s.shown = frame
        elif old is not None and old.image is not frame.image:
            s.held.append((old, s.state.position))
        if old is not None and picks and not s.wall.startswith("row"):     # for stepping back
            s.past.append((old, s.state.position))
        s.asked = False
        s.state.frame, s.state.position = frame, position
        s.since = self.clock()
        if frame.wall == "filmstrip":        # the small ones have not had their turn: they come large later
            s.seq.mark([frame.photo.id], "" if frame.new else frame.photo.id)
        elif picks:
            s.seq.mark([i for p in picks for i in (p.id, p.partner[0] if p.partner else "") if i],
                       next((p.id for p in reversed(picks) if not p.new), ""))
        if s.private:
            self._changed()
            return                                            # a display's own view records nothing
        if self.saved is not None and self.provider(s.source) is not None:      # not for one just deleted
            self.saved.set_photo_shown(s.source, self._variant(s.key), s.seq.shown_text())
        self._changed()

    def _changed(self) -> None:
        if self.on_frame is not None:
            self.on_frame()

    # ---- the task of one slideshow -----------------------------------------------------------------------

    async def tick(self, key: tuple) -> None:
        """One step of a slideshow: read the list, show what is due, prepare the next picture."""
        s = self._shows.get(key)
        if s is None or self.clock() - s.last_want > ACTIVE:
            return
        self._sync(s)
        if s.private and (base := self._shows.get(key[:-2])) is not None:
            self._sync(base)                                 # it waits for this display: removed photos go there too
        if not s.photos:
            return
        if s.state.frame is None:
            ready = s.next or (await self._prepare(s) if self.clock() >= s.retry_at else None)
            s.next = None
            if ready is not None:
                self._show(s, *ready)
        due = s.state.frame is not None and (s.asked or not s.paused and self.clock() - s.since >= s.duration)
        if due and s.future:                                 # a view that stepped back goes forward again
            if s.state.frame is not None:
                s.past.append((s.state.frame, s.state.position))
            s.asked = False
            self._put(s, *s.future.pop())
        elif due and s.next is not None:
            frame, position, picks = s.next
            s.next = None
            self._show(s, frame, position, picks)
        elif due and not s.private and s.state.error and s.held:           # the source cannot deliver: go round the ones we have
            frame, position = s.held.popleft()
            self._show(s, replace(frame, new=False), position, ())
        if s.state.frame is not None and s.next is None and self.clock() >= s.retry_at:
            s.next = await self._prepare(s)

    async def _run(self, key: tuple) -> None:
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
        s.next, s.listing, s.photos, s.shown = None, None, {}, None
        s.held.clear()
        s.past.clear()
        s.future.clear()
        s.ahead.clear()

    def _stop(self, key: tuple) -> None:
        s = self._shows.pop(key, None)
        if s is None:
            return
        if s.task is not None:
            s.task.cancel()
        if s.private:                                        # nothing of a view is remembered
            self._clear(s)
            return
        self._untake(s)
        if s.wall == "filmstrip" and s.shown is not None:
            for tile in reversed(s.shown.tiles):             # the strip was never large: it comes again
                if tile.pick is not None:
                    s.seq.untake(tile.pick)
        self._memory[key] = (s.token, s.seq)      # ids only
        while len(self._memory) > MEMORIES:
            self._memory.popitem(last=False)
        self._clear(s)

    def reap(self) -> list[tuple]:
        """Forget what nobody wanted for ``linger`` seconds: the pictures and the list go."""
        now = self.clock()
        # the slideshow a display left for a view of its own stays as long as that view, so it can be gone back to
        left = {k[:-2] for k, s in self._shows.items() if s.private and now - s.last_want <= self.linger}
        gone = [k for k, s in self._shows.items() if now - s.last_want > self.linger and k not in left]
        for k in gone:
            self._stop(k)
        for key in [k for k, f in self._stills.items() if now - f.last_want > self.linger]:
            self._drop_still(key)
        for sid in [k for k, b in self._boards.items() if now - b.last_want > self.linger]:
            del self._boards[sid]
        return gone

    async def _reap_loop(self) -> None:
        while self._shows or self._stills or self._boards:
            await asyncio.sleep(max(0.2, min(2.0, self.linger / 3)))
            self.reap()

    async def close(self) -> None:
        tasks = [s.task for s in self._shows.values() if s.task is not None]
        for key in list(self._shows):
            self._stop(key)
        tasks += [f.task for f in self._stills.values() if f.task is not None]
        for still in list(self._stills):
            self._drop_still(still)
        self._boards.clear()
        if self._reaper is not None:
            self._reaper.cancel()
            tasks.append(self._reaper)
        await asyncio.gather(*tasks, return_exceptions=True)
