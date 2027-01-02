"""The page editor's picture of a page as a graphics display shows it (issue #243, ``POST /api/v1/pages/preview``
with ``mode: graphics``).

Nothing here draws a page of its own: a throwaway ``ViewerRegistry`` with one made-up graphics display runs the same
code a real display runs (scene choice, options, theme, data fed to the scene, pixel boxes), and a stand-in for the
picture pump keeps the scene so that one picture can be taken from it. Text pages are the console font (the bundled
Terminus bitmaps) with the pixel boxes of ``LayerScene`` pasted over it, as the client composes them.

Cost is bounded: one render at a time per signed-in session (an older waiting request is dropped), one worker thread
for all previews, a size cap, and a small cache. Camera pictures are placeholders unless asked for by a signed-in
administrator; live ones come from the camera hub in memory and are never cached or stored.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import io
import json
import logging
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Mapping

from ttywall.config import DisplayConfig
from ttywall.control.metrics import Metrics
from ttywall.core.cameras import CameraState
from ttywall.core.dashboards import FONT_NAME, font_cell
from ttywall.core import photowall
from ttywall.core.photos import PhotoFrame, PhotoState, PictureState, Tile
from ttywall.plugins.base import Photo
from ttywall.render import themes as T
from ttywall.render.cells import Grid
from ttywall.render.info import HeaderInfo
from ttywall.render.term import LINUX
from ttywall.transport.viewers import Viewer, ViewerRegistry

log = logging.getLogger("ttywall.web")

PREVIEW_PAGE = "preview"
DISPLAY_ID = "~preview"                            # not an id a display can have: no runtime state of a real one applies
MIN_SIZE, MAX_SIZE = (320, 200), (3840, 2160)     # pixels; a 4K panel is the largest
DEFAULT_CELL = (8, 16)
CACHE_TTL, CACHE_MAX = 5.0, 8                     # seconds, pictures
CAMERA_WAIT = 3.0                                 # seconds a live preview waits for the first camera pictures
MAP_WAIT = 3.0                                    # seconds a picture waits for the map tiles of a radar page
CAMERA_HEADROOM = 2                               # hub streams a preview always leaves to the real displays

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gfx-preview")


class Superseded(Exception):
    """A newer preview request of the same session arrived while this one waited."""


class _PlaceholderHub:
    """Stands in for the camera hub: no fetch, every camera is a labelled placeholder tile."""

    def want(self, source: str, camera: str, interval: float) -> CameraState:
        return CameraState(error="not shown in the preview", interval=interval)

    def peek(self, source: str, camera: str) -> CameraState:
        return CameraState(error="not shown in the preview")


class _PlaceholderPhotos:
    """Stands in for the photo hub: drawn landscapes, never a photo of a source."""

    def want(self, source: str, order: str, duration: float, pair: float = 0.0, wall: str = "") -> Any:
        taken = 1718000000.0
        img = _landscape(0)
        if not wall:
            return PhotoState(PhotoFrame(img, Photo("placeholder", taken=taken), 1), 12, 3)
        small = [_landscape(n) for n in range(1, photowall.PLACES[wall] + 1)]
        tiles = [Tile(p, Photo(f"placeholder{n}", taken=taken + 2_600_000 * n), n, slot=n) for n, p in enumerate(small)]
        if wall == "collage":
            boxes = photowall.arrange(tuple(t.image.size for t in tiles), round(pair or 1.78, 2))[0]
            tiles = [dataclasses.replace(t, box=b) for t, b in zip(tiles, boxes)]
        frame = PhotoFrame(img, Photo("placeholder", taken=taken), 1, wall=wall, tiles=tuple(tiles))
        return PhotoState(frame, 12, 3)

    peek = drawn = want

    def end_view(self, display: str) -> None:
        """A preview has no keys, so no view of its own."""

    def picture_set(self, source: str, *, fetch: bool = True) -> Any:
        photo = Photo("placeholder", taken=1718000000.0)
        return PictureState(True, photo, photo, _landscape(2))


def _landscape(n: int) -> Any:
    """A drawn landscape with the words "placeholder picture"; ``n`` varies the colours and the shape."""
    from PIL import Image, ImageDraw

    w, h = ((1440, 960), (960, 1440), (1440, 1080))[n % 3]
    sky = ((110, 150, 196), (206, 150, 120), (96, 128, 160), (150, 170, 190), (80, 112, 170))[n % 5]
    img = Image.new("RGB", (w, h), sky)
    d = ImageDraw.Draw(img)
    sx, sy = w / 1440, h / 960
    d.ellipse([1080 * sx, 130 * sy, 1080 * sx + 160, 130 * sy + 160], fill=(244, 214, 130))
    for points, colour in ((((0, 640), (360, 300), (700, 640), (960, 420), (1440, 700), (1440, 960), (0, 960)), (78, 102, 88)),
                           (((0, 760), (540, 620), (1440, 820), (1440, 960), (0, 960)), (52, 72, 58))):
        d.polygon([(x * sx, y * sy) for x, y in points], fill=colour)
    d.text((w / 2, 200 * sy), "placeholder picture", fill=(255, 255, 255), anchor="mm", font=_placeholder_font())
    return img


def _placeholder_font() -> Any:
    from ttywall.render.gfx.scene import font

    return font(44)


class _LiveHub:
    """The real hub, remembering what was asked for (so the preview can wait for the first pictures) and leaving
    stream slots for the displays."""

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.states: dict[tuple[str, str], CameraState] = {}
        self.full = _PlaceholderHub()

    def want(self, source: str, camera: str, interval: float) -> CameraState:
        key = (source, camera)
        if key not in self.hub.active() and len(self.hub.active()) >= self.hub.max_streams - CAMERA_HEADROOM:
            return CameraState(error="too many cameras shown at once", interval=interval)
        st = self.states[key] = self.hub.want(source, camera, interval)
        return st

    def peek(self, source: str, camera: str) -> CameraState:
        return self.states.get((source, camera)) or self.full.peek(source, camera)

    def waiting(self) -> bool:
        return any(s.frame is None and not s.error for s in self.states.values())


class _Pump:
    """Stands in for ``GfxPump``: keeps the scene the registry made, feeds it at once, never sends."""

    running = True

    def __init__(self, scene: Any, scale: int) -> None:
        self.scene, self.scale = scene, scale

    def with_scene(self, fn: Any) -> None:
        fn(self.scene)

    def stats(self) -> dict[str, Any]:
        return {"fps": 0.0, "frames": 0, "skipped": 0, "bytes": 0, "render_seconds": 0.0}


class _Registry(ViewerRegistry):
    """A registry for one made-up display: it never touches the runtime state (no pruning of displays)."""

    def __init__(self, store: Any, config: Any, theme: T.Theme, cameras: Any, clock: Any) -> None:
        self._preview_theme = theme
        super().__init__(store, config, Metrics(), clock)
        self.cameras = cameras
        self.photos = _PlaceholderPhotos()

    def prune_unknown_displays(self) -> None:
        pass

    def _init_display_metrics(self) -> None:
        pass

    def base_theme_for(self, display_id: str) -> T.Theme:
        return self._preview_theme


@dataclasses.dataclass(frozen=True)
class Screen:
    """The made-up display: framebuffer pixels, cell size, text grid, console font, and whether its client can show
    pixel boxes over text and true-colour scenes."""

    w: int
    h: int
    cw: int
    ch: int
    cols: int
    rows: int
    font: str = ""
    layer: bool = True
    truecolour: bool = True


def screen_of(w: int, h: int, cell: tuple[int, int] | None = None, grid: tuple[int, int] | None = None,
              font: str = "", *, layer: bool = True, truecolour: bool = True) -> Screen:
    """A screen of w x h pixels. ``cell``/``grid`` are what a display reported; a grid without a cell size gives the
    cell of its font, or the largest one that fits; without both the default 8x16 font."""
    if cell is None and font and FONT_NAME.match(font):
        cell = font_cell(font)
    if cell is None and grid is not None:
        cell = (max(4, min(64, w // grid[0])), max(4, min(64, h // grid[1])))
    cw, ch = cell or DEFAULT_CELL
    cols, rows = grid or (w // cw, h // ch)
    cols, rows = max(1, min(cols, w // cw)), max(3, min(rows, h // ch))
    return Screen(w, h, cw, ch, cols, rows, font, layer, truecolour)


def _font_name(screen: Screen) -> str:
    """The bundled console font the text of the picture is drawn with: the display's own when it is bundled, else a
    Terminus of the same cell size; "" = approximated (DejaVu)."""
    from ttywall.render import fontpreview as FP

    if screen.font and FP.is_exact(screen.font):
        return screen.font
    for p in sorted(FP.CONSOLE_DIR.glob("Uni2-Terminus[0-9]*.psf.gz")):
        name = p.name[: -len(".psf.gz")]
        if font_cell(name) == (screen.cw, screen.ch):
            return name
    return ""


def _info(store: Any, cfg: Any, messages: tuple) -> HeaderInfo:
    return HeaderInfo(display_id="preview", page_name=PREVIEW_PAGE, page_index=0, page_count=1,
                      now=float(int(store.clock())), timezone=cfg.timezone, time_format=cfg.time_format,
                      header_clock=cfg.header_clock, header_date=cfg.header_date, header_seconds=cfg.header_seconds,
                      header_spinner=cfg.header_spinner, connected_since=None, rotating=False, camera_tiles=True,
                      messages=messages)


def _rgb_picture(scene: Any, img: Any) -> Any:
    """A scene's picture as RGB (an indexed scene, the radar, renders palette indices)."""
    from PIL import Image

    if img.mode in ("L", "P"):
        img = Image.frombytes("P", img.size, img.tobytes())
        img.putpalette(scene.palette())
    return img.convert("RGB")


def _scene_picture(scene: Any, now: float) -> Any:
    """(worker thread) The scene's picture. A radar page fetches its map tiles in the background and a display shows
    them some pictures later; this scene draws only once, so wait a little for them and draw again."""
    img = scene.render(now)
    jobs = list(getattr(scene, "_jobs", {}).values())
    if jobs:
        end = time.monotonic() + MAP_WAIT
        for job in jobs:
            if not job.done.wait(max(0.0, end - time.monotonic())):
                job.cancel()           # the tiles fetched so far stay in the cache for the next try
        img = scene.render(now)
    return _rgb_picture(scene, img)


def _compose(screen: Screen, scene: Any, boxes: list, grid: Grid | None, palette: tuple[str, ...],
             now: float, fmt: str) -> bytes:
    """(worker thread) the whole picture, encoded."""
    from PIL import Image

    from ttywall.render import fontpreview as FP

    if grid is None:
        img = _scene_picture(scene, now)
        if img.size != (screen.w, screen.h):
            img = img.resize((screen.w, screen.h), Image.Resampling.NEAREST)
    else:
        img = Image.new("RGB", (screen.w, screen.h), (0, 0, 0))
        img.paste(FP.draw_grid(grid, _font_name(screen), (screen.cw, screen.ch), palette), (0, 0))
        if scene is not None and boxes:
            layer = _scene_picture(scene, now)
            for x, y, w, h in boxes:
                img.paste(layer.crop((x, y, x + w, y + h)), (x, y))
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, "JPEG", quality=85)
    else:
        img.save(buf, "PNG", optimize=False, compress_level=3)
    return buf.getvalue()


class PreviewService:
    """One per server (``WebContext.preview``): the per-session queue and the picture cache."""

    def __init__(self) -> None:
        self._locks: dict[str, list] = {}
        self._latest: dict[tuple[str, str], int] = {}
        self._cache: OrderedDict[str, tuple[float, dict]] = OrderedDict()

    async def turn(self, session: str, kind: str, fn: Any) -> Any:
        """Run ``fn`` when the session's earlier render is done. ``Superseded`` when a newer request of the same
        ``kind`` (the editor's picture, the clock form's) came while this one waited."""
        key = (session, kind)
        entry = self._locks.setdefault(session, [asyncio.Lock(), 0])   # the lock and how many hold on to it
        entry[1] += 1
        n = self._latest[key] = self._latest.get(key, 0) + 1
        try:
            async with entry[0]:
                if self._latest.get(key) != n:
                    raise Superseded
                return await fn()
        finally:
            entry[1] -= 1
            if not entry[1]:
                self._locks.pop(session, None)
                for k in [k for k in self._latest if k[0] == session]:
                    del self._latest[k]

    def cached(self, key: str) -> dict | None:
        hit = self._cache.get(key)
        if hit is None or time.monotonic() - hit[0] > CACHE_TTL:
            return None
        self._cache.move_to_end(key)
        return hit[1]

    def keep(self, key: str, value: dict) -> None:
        self._cache[key] = (time.monotonic(), value)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX:
            self._cache.popitem(last=False)


def cache_key(page: Mapping[str, Any], screen: Screen, theme: T.Theme, stamp: tuple, extra: str = "") -> str:
    """(page revision, size, mode): the page document itself, the screen, the theme and the data it was drawn from."""
    doc = json.dumps([page, dataclasses.astuple(screen), theme.key, list(stamp), extra], sort_keys=True, default=str)
    return hashlib.blake2b(doc.encode(), digest_size=16).hexdigest()


async def render(store: Any, config: Any, page: dict, screen: Screen, theme: T.Theme, *, cameras: Any = None,
                 live: bool = False, clock: Any = time.time) -> dict[str, Any]:
    """The picture of ``page`` (a page document) on ``screen``. ``store`` must show the page as ``preview``
    (``api_layout._PreviewStore``). ``cameras`` is the hub, used only with ``live``. Returns ``image`` (data URL),
    ``scene``, ``region`` (the pixels the page's grid is spread over: x, y, w, h) and ``cameras``
    (``live``/``placeholder``, or None for a page without cameras)."""
    from ttywall.render import gfx
    from ttywall.render.gfx.truecolour import truecolour_format
    from ttywall.render.layout import render_page

    if not gfx.available():
        raise RuntimeError("previews need Pillow")
    hub = _LiveHub(cameras) if live and cameras is not None else _PlaceholderHub()
    cfg = dataclasses.replace(
        config, pages={**config.pages, PREVIEW_PAGE: page},
        displays={**config.displays, DISPLAY_ID: DisplayConfig(id=DISPLAY_ID, mode="graphics", bandwidth=0.0,
                                                               motion=False)})
    reg = _Registry(store, cfg, theme, hub, clock)
    made: list[_Pump] = []
    layer_boxes: list = []

    def start(make: Any, *, scale: int = 1, layer: Any = None, **_kw: Any) -> _Pump:
        if layer is not None:
            layer_boxes[:] = layer
        scene = make(screen.w // scale, screen.h // scale, "xrgb8888")
        made.append(_Pump(scene, scale))
        return made[-1]

    profile = T.apply_profile(LINUX, theme)
    v = Viewer(display_id=DISPLAY_ID, cols=screen.cols, rows=screen.rows, profile=profile, page=PREVIEW_PAGE,
               send=lambda b: None, framed=True,
               gfx={"w": screen.w, "h": screen.h, "bpp": 32, "fmt": "xrgb8888", "scale": [1], "layer": screen.layer,
                    "cell": [screen.cw, screen.ch], "enc": ["idx8z", *([truecolour_format("xrgb8888")] if screen.truecolour else [])]},
               gfx_start=start, gfx_stop=lambda: None)
    now = clock()
    info = _info(store, cfg, tuple(store.messages.active()))

    grid: Grid | None = None
    name = "text"
    full = reg._graphics(v, now)
    if not full:
        env = reg._layer_env(v, now, theme)
        kw = {} if env is None else {"pixels": env}
        grid = render_page(store, PREVIEW_PAGE, screen.cols, screen.rows, profile, 0, info, **kw)
        grid = T.recolour(grid, theme.remap())
        if env is not None:
            reg._layer(v, grid, now, theme, info, 0)
            if made:
                name = "boxes"
    else:
        name = str((page.get("graphics") or {}).get("scene") or "scene")

    pictures = bool(getattr(hub, "states", None)) or name == "cameras" \
        or any(str(b.get("widget", "")).endswith(".camera") for b in page.get("boxes") or [])
    if live and isinstance(hub, _LiveHub):
        end = time.monotonic() + CAMERA_WAIT
        while hub.waiting() and time.monotonic() < end:
            await asyncio.sleep(0.1)
        now = clock()

    scene = made[-1].scene if made else None
    region = [0, screen.ch, screen.cols * screen.cw, (screen.rows - 2) * screen.ch]
    if name == "cameras":
        region = list(scene._area)
    showing_live = pictures and isinstance(hub, _LiveHub)
    fmt = "JPEG" if showing_live else "PNG"
    try:
        data = await asyncio.get_running_loop().run_in_executor(
            _WORKER, _compose, screen, scene, layer_boxes, grid, theme.palette, now, fmt)
    except Exception as e:  # noqa: BLE001 a scene or widget bug must not be a 500 with a traceback body
        log.exception("page preview picture failed")
        raise RuntimeError("the picture could not be drawn") from e
    return {"image": f"data:image/{fmt.lower()};base64," + base64.b64encode(data).decode("ascii"),
            "width": screen.w, "height": screen.h, "cell": [screen.cw, screen.ch], "scene": name, "region": region,
            "cameras": ("live" if showing_live else "placeholder") if pictures else None}
