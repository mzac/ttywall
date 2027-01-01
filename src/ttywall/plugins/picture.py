"""picture plugin: one still picture from a URL, with caption, age and credit (docs/plugins/picture.md).

Presets: NASA EPIC (the sunlit side of the Earth, about two days old; the default) and NOAA GOES full disk (about ten
minutes old; opt-in), or a URL of your own with a credit you enter. Read-only: GET and HEAD. The plugin only asks what
is current; the picture itself is fetched when a display shows it (the photo hub and the camera hub ask for it) and is
kept in memory only. A URL with a token and extra request headers are secrets."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Photo, Plugin, Severity, Snapshot
from ttywall.plugins._camera import check_url
from ttywall.plugins._picture import InfoWidget, PictureWidget, check_pixels, fetch, taken_text

log = logging.getLogger(__name__)

PRESETS = ("epic", "goes_east", "goes_west", "custom")
EPIC_BASE = "https://epic.gsfc.nasa.gov"
GOES_BASE = "https://cdn.star.nesdis.noaa.gov"
#: preset: (satellite, the longitude it stands over, degrees east)
GOES = {"goes_east": ("GOES-19", "GOES19", -75.2), "goes_west": ("GOES-18", "GOES18", -137.0)}
MIN_INTERVAL = 600
EPIC_LIST_AGE = 3600.0
EPIC_LIST_KEEP = 86400.0                            # a list this old is still used while NASA does not answer
EPIC_LIST_WAIT, EPIC_PICTURE_WAIT = 150.0, 70.0     # seen: 20 to 60 s for the list, 25 s for a picture
EPIC_KEEP_BYTES = 12 * 1024 * 1024                  # the day's set as files is 2 to 3 MB
WAIT = 25.0
TEST_WAIT = 17.0                                    # below the time the web interface gives a test
LIST_LIMIT = 2 * 1024 * 1024
MAX_BYTES, MAX_PIXELS = 8 * 1024 * 1024, 40_000_000
OLD_HOURS = {"epic": 96.0, "goes_east": 1.0, "goes_west": 1.0, "custom": 0.0}
CREDITS = {"epic": "NASA EPIC / DSCOVR", "goes_east": "NOAA / NESDIS / STAR", "goes_west": "NOAA / NESDIS / STAR"}
CAPTIONS = {"epic": "The sunlit side of the Earth, from DSCOVR", "custom": "Picture"}
SMALL = "#small"                                    # core/photos.py THUMB
_IMAGE = re.compile(r"[A-Za-z0-9_-]{1,80}")


def _hash(*parts: Any) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:24]


def _headers(text: str) -> dict[str, str]:
    """``Name: value`` lines of the ``headers`` secret. No message quotes a line."""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        name, colon, value = line.partition(":")
        name, value = name.strip(), value.strip()
        if not colon or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", name) or not value.isprintable() \
                or name.lower() in ("host", "content-length", "transfer-encoding", "connection"):
            raise ValueError("secret headers: one 'Name: value' per line")
        out[name] = value
    return out


def _epic_entries(doc: Any) -> list[dict[str, Any]]:
    """``[{image, taken, lat, lon}]`` of the EPIC list, oldest first. Rows that are not as expected are left out."""
    if not isinstance(doc, list):
        raise ValueError("EPIC: the answer is not a list of pictures")
    out = []
    for row in doc[:100]:
        if not isinstance(row, Mapping) or not isinstance(row.get("image"), str) or not _IMAGE.fullmatch(row["image"]):
            continue
        try:
            when = datetime.strptime(str(row["date"]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        entry: dict[str, Any] = {"image": row["image"], "taken": when.timestamp(),
                                 "day": f"{when.year:04d}/{when.month:02d}/{when.day:02d}"}
        centre = row.get("centroid_coordinates")
        if isinstance(centre, Mapping):
            lat, lon = centre.get("lat"), centre.get("lon")
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon)) \
                    and abs(lat) <= 90 and abs(lon) <= 360:
                entry.update(lat=float(lat), lon=float(lon))
        out.append(entry)
    if not out:
        raise ValueError("EPIC: the list holds no picture")
    return sorted(out, key=lambda e: e["taken"])


class PicturePlugin(Plugin):
    api = 1
    name = "picture"
    title = "Picture from a URL (Earth from space)"
    category = "media"
    summary = "One picture that changes over the day: the Earth from space, or a URL of your own."
    keywords = ("earth", "nasa", "epic", "goes", "noaa", "satellite", "image", "url", "webcam", "still")
    page_scenes = ("picture", "photos", "cameras")
    default_interval = float(MIN_INTERVAL)
    small_pictures = True                  # ``picture(id + "#small")`` answers a smaller file where there is one
    secrets = {"private_url": "Address of your own picture when it holds a token (preset custom)",
               "headers": "Extra request headers for your own picture, one 'Name: value' per line"}
    secrets_multiline = ("headers",)
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "preset": {"enum": list(PRESETS), "default": "epic", "title": "Picture",
                       "description": "epic = NASA EPIC, about two days old, clear terms; goes_east/goes_west = NOAA, "
                                      "near live, experimental, reuse terms not stated; custom = your own address",
                       "x-ttywall": {"order": 1}},
            "url": {"type": "string", "maxLength": 2000, "title": "Address",
                    "description": "Preset custom: a JPEG or PNG over http(s). With a token in it use the secret private_url",
                    "x-ttywall": {"order": 2}},
            "caption": {"type": "string", "maxLength": 100, "title": "Caption",
                        "description": "What the picture shows (empty: the preset's own)", "x-ttywall": {"order": 3}},
            "credit": {"type": "string", "maxLength": 100, "title": "Credit",
                       "description": "Who to name. Needed for your own address; presets name their source",
                       "x-ttywall": {"order": 4}},
            "old_after": {"type": "number", "minimum": 0, "maximum": 8760, "title": "Old after",
                          "description": "A picture older than this is marked old (0 = never; default: EPIC 96, "
                                         "GOES 1, own 0)", "x-ttywall": {"order": 5, "unit": "hours"}},
            "stale": {"enum": ["none", "info", "warn"], "default": "none", "title": "Old picture is a problem",
                      "description": "Also raise an item when the picture is old", "x-ttywall": {"order": 6}},
            "max_bytes": {"type": "integer", "minimum": 10_000, "maximum": 16 * 1024 * 1024, "default": MAX_BYTES,
                          "title": "Largest file", "x-ttywall": {"order": 7, "unit": "bytes", "advanced": True}},
            "max_pixels": {"type": "integer", "minimum": 10_000, "maximum": MAX_PIXELS, "default": MAX_PIXELS,
                           "title": "Most pixels", "x-ttywall": {"order": 8, "advanced": True}},
            "mirror": {"type": "string", "format": "uri", "title": "Service URL",
                       "description": "Presets only: a mirror or a test server instead of the service",
                       "x-ttywall": {"order": 9, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._list: list[dict[str, Any]] = []          # EPIC: the day's set
        self._listed = -EPIC_LIST_AGE
        self._list_retry = 0.0
        self._files: dict[str, bytes] = {}             # EPIC: the files of the current set
        self._photos: list[Photo] | None = None
        self._refs: dict[str, tuple[str, str]] = {}    # photo id -> (full address, small address); never published

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> Any:
        preset = options.get("preset") or "epic"
        url = str(options.get("url") or "")
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "at-least-10-minutes"
        if url:
            if preset != "custom":
                return ["url"], "needs-preset-custom"
            bad = check_url(url, ("http", "https"))
            if bad:
                return ["url"], bad
        if preset == "custom" and not str(options.get("credit") or "").strip():
            return ["credit"], "credit-required"
        return None

    # -- options

    @staticmethod
    def _preset(ctx: Context) -> str:
        return str(ctx.config.get("preset") or "epic")

    def _own(self, ctx: Context) -> tuple[str, dict[str, str]]:
        url = ctx.secret("private_url") or str(ctx.config.get("url") or "")
        if not url:
            raise ValueError("preset custom needs the option url or the secret private_url")
        return url.strip(), _headers(ctx.secret("headers") or "")

    async def _fetch(self, ctx: Context, url: str, **kw: Any) -> tuple[bytes, Mapping[str, str]]:
        kw.setdefault("limit", int(ctx.config.get("max_bytes") or MAX_BYTES))
        kw.setdefault("headers", {})
        wait = kw.pop("wait", None)
        try:
            return await asyncio.wait_for(fetch(ctx.http(), url, timeout=wait, **kw), wait or WAIT)
        except asyncio.TimeoutError:
            limit = f" within {wait:g} s" if wait else " in time"
            raise TimeoutError(f"{kw.get('what', 'the picture')}: no answer{limit}") from None

    async def _epic_list(self, ctx: Context, base: str, now: float) -> None:
        """Read the day's set once an hour. While NASA does not answer, the last one stays: every picture has its
        own time, so the page and ``old_after`` still tell the truth."""
        if self._list and now - self._listed < EPIC_LIST_AGE or now < self._list_retry:
            return
        try:
            body, _h = await self._fetch(ctx, f"{base}/api/natural", limit=LIST_LIMIT, what="EPIC",
                                         wait=EPIC_LIST_WAIT)
            try:
                doc = json.loads(body)
            except (ValueError, RecursionError):
                raise ValueError("EPIC: the answer is not JSON") from None
            self._list, self._listed = _epic_entries(doc), now
        except (AuthError, OSError, ValueError) as e:      # OSError: ConnectionError and TimeoutError too
            if not self._list or now - self._listed >= EPIC_LIST_KEEP:
                raise
            self._list_retry = now + MIN_INTERVAL
            log.info("the list of EPIC pictures could not be read (%s), the last one is kept", type(e).__name__)
            return
        held = {e["image"] for e in self._list}
        self._files = {k: v for k, v in self._files.items() if k.removesuffix(SMALL) in held}

    # -- what is current

    async def _current(self, ctx: Context) -> dict[str, Any]:
        """``{id, taken, lat, lon, frames}`` of the current picture, and the list behind ``photos()``."""
        preset = self._preset(ctx)
        now = self._now()
        if preset == "epic":
            base = str(ctx.config.get("mirror") or EPIC_BASE).rstrip("/")
            await self._epic_list(ctx, base, now)
            at = int(now // max(MIN_INTERVAL, ctx.interval)) % len(self._list)     # the set in turn, one per interval
            photos, refs = [], {}
            for e in self._list:
                photos.append(Photo(e["image"], taken=e["taken"]))
                stem = f"{base}/archive/natural/{e['day']}"
                refs[e["image"]] = (f"{stem}/jpg/{e['image']}.jpg", f"{stem}/thumbs/{e['image']}.jpg")
            self._set([photos[at], *photos[:at], *photos[at + 1:]], refs)
            entry = self._list[at]
            return {"taken": entry["taken"], "lat": entry.get("lat"), "lon": entry.get("lon"),
                    "frames": len(self._list)}
        headers: dict[str, str] = {}
        lon = None
        if preset in GOES:
            base = str(ctx.config.get("mirror") or GOES_BASE).rstrip("/")
            _name, folder, lon = GOES[preset]
            url = f"{base}/{folder}/ABI/FD/GEOCOLOR/1808x1808.jpg"
        else:
            url, headers = self._own(ctx)
        taken, tag = None, ""
        try:
            _b, answer = await self._fetch(ctx, url, headers=headers, method="HEAD")
        except (AuthError, ConnectionError) as e:
            if preset != "custom" or " HTTP " not in str(e):
                raise
            # a server without HEAD, or a signed address that is good for GET only: GET, without reading the picture
            _b, answer = await self._fetch(ctx, url, headers=headers, body=False)
        tag = answer.get("ETag", "")
        try:
            taken = parsedate_to_datetime(answer["Last-Modified"]).timestamp()
        except (KeyError, ValueError, TypeError, OverflowError):
            pass
        # a new id means a new picture: by the server's own stamp, else once an interval
        pid = _hash(url, taken or "", tag) if taken or tag else _hash(url, int(now // max(MIN_INTERVAL, ctx.interval)))
        self._set([Photo(pid, taken=taken or 0.0)], {pid: (url, url)})
        return {"taken": taken, "lat": 0.0 if lon is not None else None, "lon": lon, "frames": 1}

    def _set(self, photos: list[Photo], refs: dict[str, tuple[str, str]]) -> None:
        if photos != self._photos:       # the same object while nothing changed (plugin API)
            self._photos = photos
        self._refs = refs

    # -- pictures

    def photos(self, ctx: Context) -> list[Photo] | None:
        return self._photos

    async def picture(self, ctx: Context, photo_id: str) -> bytes:
        pid, small = photo_id.removesuffix(SMALL), photo_id.endswith(SMALL)
        ref = self._refs.get(pid)
        if ref is None:
            raise ValueError("no such picture")
        preset = self._preset(ctx)
        if photo_id in self._files:
            return self._files[photo_id]
        headers = _headers(ctx.secret("headers") or "") if preset == "custom" else {}
        wait = {"wait": EPIC_PICTURE_WAIT} if preset == "epic" else {}
        body, _h = await self._fetch(ctx, ref[1] if small else ref[0], headers=headers, **wait)
        check_pixels(body, int(ctx.config.get("max_pixels") or MAX_PIXELS))
        # an EPIC picture never changes and comes round again: keep the file, so NASA is asked once for each
        if preset == "epic" and pid in self._refs and sum(map(len, self._files.values())) + len(body) <= EPIC_KEEP_BYTES:
            self._files[photo_id] = body
        return body

    async def frames(self, ctx: Context, camera: str, *, interval: float):  # type: ignore[override]
        """The current picture as a camera (the ``picture`` box and camera pages): fetched once, then only when a new
        one is current."""
        if camera != "picture":
            raise ValueError("this source has one camera: picture")
        last = ""
        while True:
            if self._photos and self._photos[0].id != last:
                pid = self._photos[0].id
                yield await self.picture(ctx, pid)
                last = pid
            await asyncio.sleep(max(1.0, min(interval, 30.0)))

    # -- the source itself

    async def poll(self, ctx: Context) -> Snapshot:
        preset = self._preset(ctx)
        current = await self._current(ctx)
        name = GOES[preset][0] if preset in GOES else ""
        caption = str(ctx.config.get("caption") or "").strip() or (
            f"{name} GeoColor, full disc" if name else CAPTIONS[preset])
        old_after = ctx.config.get("old_after")
        old_after = 3600.0 * float(OLD_HOURS[preset] if old_after is None else old_after)
        facts: dict[str, Any] = {
            "preset": preset, "caption": caption, "satellite": name, "frames": current["frames"],
            "every": float(max(MIN_INTERVAL, ctx.interval)), "old_after": old_after,
            "credit": str(ctx.config.get("credit") or "").strip() or CREDITS.get(preset, ""),
            "credit_required": True, "stamp": "taken" if preset == "epic" else "published", "camera/picture/name": caption[:60]}
        if current["taken"]:
            facts["taken"] = current["taken"]
        if current["lon"] is not None:
            facts["view_lat"], facts["view_lon"] = current["lat"], current["lon"]
        items: tuple[Item, ...] = ()
        level = str(ctx.config.get("stale") or "none")
        if level != "none" and current["taken"] and old_after and self._now() - current["taken"] > old_after:
            items = (Item("picture/old", caption[:60], Severity.parse(level),
                          f"the newest picture is from {taken_text(current['taken'])}", current["taken"] + old_after),)
        return Snapshot(items=items, facts=facts)

    async def test(self, ctx: Context) -> str:
        try:
            async with asyncio.timeout(TEST_WAIT):
                current = await self._current(ctx)
                data = await self.picture(ctx, self._photos[0].id)  # type: ignore[index]
        except TimeoutError:
            if self._preset(ctx) != "epic":
                raise ConnectionError("the picture's server did not answer in time") from None
            raise ConnectionError(f"NASA did not answer within {TEST_WAIT:g} s. Its service is often this slow: the "
                                  "source itself waits longer, so save it and look at it in a few minutes") from None
        from ttywall.plugins._camera import describe

        word = "taken" if self._preset(ctx) == "epic" else "published"
        when = f", {word} {taken_text(current['taken'])}" if current["taken"] else ""
        return f"connected; {describe(data)}{when}"


PicturePlugin.widgets = {"info": InfoWidget, "picture": PictureWidget}
