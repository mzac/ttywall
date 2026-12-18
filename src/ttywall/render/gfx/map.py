"""Map layers of the graphics radar (issue #153): bundled vector data (``vector``), and raster tiles (``tiles``).
Both are drawn into the radar's static layer, once per (range, size, centre)."""
from __future__ import annotations

import gzip
import json
import logging
import math
import os
import struct
import threading
import time
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

from ttywall.render.gfx.geo import MAX_LAT, Proj, merc_px, merc_res_km

log = logging.getLogger("ttywall.map")

DATA_DIR = Path(__file__).resolve().parent / "mapdata"
LAYER_ORDER = ("admin1", "border", "rivers", "lakes", "coast")      # drawn dimmest first
KM_DEG = 111.195


# ---- bundled vector data ----------------------------------------------------------------------------------------
class MapData:
    """``world.bin`` (see scripts/build-mapdata.py): zlib blocks per (layer, 10 degree cell), decoded on demand."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DATA_DIR / "world.bin"
        raw = self.path.read_bytes()
        if not raw.startswith(b"TTMAP1\n"):
            raise ValueError("not a ttywall map file")
        n = struct.unpack("<I", raw[7:11])[0]
        head = json.loads(raw[11:11 + n])
        self.quant, self.cell, self.index = float(head["quant"]), int(head["cell"]), head["index"]
        self.raw, self.base = raw, 11 + n
        self._cache: dict[str, list[list[tuple[float, float]]]] = {}

    def block(self, layer: str, cell: int) -> list[list[tuple[float, float]]]:
        """Polylines [(lat, lon), ...] of one layer in one cell."""
        key = f"{layer}:{cell}"
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        ent = self.index.get(key)
        out: list[list[tuple[float, float]]] = []
        if ent:
            buf = zlib.decompress(self.raw[self.base + ent[0]:self.base + ent[0] + ent[1]])
            q, pos = self.quant, 0

            def rd(pos: int, signed: bool) -> tuple[int, int]:
                v = shift = 0
                while True:
                    b = buf[pos]
                    pos += 1
                    v |= (b & 0x7F) << shift
                    shift += 7
                    if not b & 0x80:
                        break
                return ((v >> 1) ^ -(v & 1) if signed else v), pos

            while pos < len(buf):
                n, pos = rd(pos, False)
                x, pos = rd(pos, True)
                y, pos = rd(pos, True)
                line = [(y / q, x / q)]
                for _ in range(n - 1):
                    dx, pos = rd(pos, True)
                    dy, pos = rd(pos, True)
                    x += dx
                    y += dy
                    line.append((y / q, x / q))
                out.append(line)
        if len(self._cache) > 400:
            self._cache.clear()
        self._cache[key] = out
        return out

    def cells(self, lat0: float, lon0: float, range_km: float) -> list[int]:
        """Cell numbers that can hold something within ``range_km`` of the centre."""
        c = self.cell
        dlat = range_km / KM_DEG + 0.2
        la0, la1 = max(-90.0, lat0 - dlat), min(90.0, lat0 + dlat)
        cosl = math.cos(math.radians(min(89.0, max(abs(la0), abs(la1)))))
        pole = abs(lat0) + dlat >= 89.5
        dlon = 360.0 if pole else min(360.0, (range_km / KM_DEG + 0.2) / max(cosl, 0.01))
        rows = range(min(17, int((la0 + 90) // c)), min(17, int((la1 + 90) // c)) + 1)
        if dlon >= 180:
            cols: list[int] = list(range(360 // c))
        else:
            a, b = int((lon0 - dlon + 180) // c), int((lon0 + dlon + 180) // c)
            cols = sorted({k % (360 // c) for k in range(a, b + 1)})
        return [r * (360 // c) + k for r in rows for k in cols]

    def lines(self, layer: str, proj: Proj, range_km: float) -> Iterator[list[tuple[float, float]]]:
        """Polylines of ``layer`` within range, projected to (east, north) km. Chunks entirely outside the range
        circle (by their bounding box) are skipped before any trigonometry beyond the first vertex."""
        lim = range_km * 1.25
        for cell in self.cells(proj.lat0, proj.lon0, range_km):
            for line in self.block(layer, cell):
                pts = [proj.fwd(la, lo) for la, lo in line]
                if any(abs(e) < lim and abs(n) < lim for e, n in pts):
                    yield pts


@lru_cache(maxsize=1)
def world() -> MapData:
    return MapData()


@lru_cache(maxsize=1)
def airports() -> list[tuple[str, float, float, str, list[tuple[float, float, float, float]]]]:
    with gzip.open(DATA_DIR / "airports.json.gz", "rt", encoding="utf-8") as f:
        rows = json.load(f)
    return [(r[0], r[1], r[2], r[3], [tuple(x) for x in r[4]]) for r in rows]


def airports_near(proj: Proj, range_km: float):
    """(code, e, n, size, [(e1, n1, e2, n2), ...]) of airports within the range circle."""
    la, lo = proj.lat0, proj.lon0
    dlat = range_km / KM_DEG + 0.1
    dlon = 360.0 if abs(la) + dlat > 89 else (range_km / KM_DEG + 0.1) / max(math.cos(math.radians(la)), 0.01)
    for code, lat, lon, size, rws in airports():
        if abs(lat - la) > dlat or (dlon < 180 and abs((lon - lo + 180) % 360 - 180) > dlon):
            continue
        e, n = proj.fwd(lat, lon)
        if math.hypot(e, n) > range_km:
            continue
        segs = []
        for a, b, c, d in rws:
            e1, n1 = proj.fwd(a, b)
            e2, n2 = proj.fwd(c, d)
            segs.append((e1, n1, e2, n2))
        yield code, e, n, size, segs


# ---- tiles ----------------------------------------------------------------------------------------------------------
DEFAULT_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_ATTRIBUTION = "\u00a9 OpenStreetMap contributors"
MAX_TILES = 48
MEM_TILES = 256        # tiles kept in memory by a TileCache (about 5 views of the largest size)
DEFAULT_TTL = 7 * 86400      # the OSM tile usage policy asks for at least 7 days of caching
RETRY_S = 900.0              # a failed or incomplete tile set is asked for again after this long
# at most two tile downloads at a time in the whole process, however many scenes and ranges are being drawn (the
# OpenStreetMap tile usage policy allows two connections)
_FETCH_SLOTS = threading.BoundedSemaphore(2)


def user_agent() -> str:
    try:
        from importlib.metadata import version
        v = version("ttywall")
    except Exception:
        v = "0"
    return f"ttywall/{v} (+https://github.com/mzac/ttywall)"


def pick_zoom(lat: float, range_km: float, radius_px: int, zmax: int = 17) -> int:
    """Smallest zoom whose resolution at ``lat`` is within 1.5 x of the scope's (km per scope pixel): a dim phosphor
    map does not need more, and fewer tiles are fetched."""
    want = 1.5 * range_km / max(1, radius_px)
    for z in range(0, zmax + 1):
        if merc_res_km(lat, z) <= want:
            return z
    return zmax


def tile_set(proj: Proj, range_km: float, z: int) -> list[tuple[int, int]]:
    """The minimal set of tiles of zoom ``z`` that touch the range circle (the circle's outline and, for the tiles
    inside, a sample grid), sorted."""
    n = 1 << z
    found: set[tuple[int, int]] = set()

    def add(lat: float, lon: float) -> None:
        px, py = merc_px(lat, lon, z)
        found.add((int(px // 256) % n, min(n - 1, max(0, int(py // 256)))))

    for k in range(96):
        a = 2 * math.pi * k / 96
        add(*proj.inv(range_km * math.sin(a), range_km * math.cos(a)))
    add(proj.lat0, proj.lon0)
    xs = [t[0] for t in found]
    ys = [t[1] for t in found]
    if max(xs) - min(xs) < n // 2:                    # not wrapped around the antimeridian: fill the inside
        px0, py0 = min(xs), min(ys)
        for ty in range(py0, max(ys) + 1):
            for tx in range(px0, max(xs) + 1):
                if (tx, ty) in found:
                    continue
                for sx in range(5):
                    for sy in range(5):
                        lat = _tile_lat(ty + sy / 4, z)
                        lon = (tx + sx / 4) / n * 360.0 - 180.0
                        e, nn = proj.fwd(lat, lon)
                        if math.hypot(e, nn) <= range_km:
                            found.add((tx, ty))
                            break
                    else:
                        continue
                    break
    return sorted(found, key=lambda t: (t[1], t[0]))


def _tile_lat(ty: float, z: int) -> float:
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * ty / (1 << z)))))


class TileCache:
    """XYZ tile source with an on-disk cache (``<dir>/<host>/<z>/<x>/<y>`` + ``.json`` for ETag and expiry; memory only
    when ``cache_dir`` is None). Never logs a tile address: it would give the receiver area away."""

    def __init__(self, url: str, cache_dir: str | os.PathLike[str] | None, *, ua: str | None = None,
                 timeout: float = 10.0) -> None:
        if not all(k in url for k in ("{z}", "{x}", "{y}")):
            raise ValueError("the tile URL needs {z}, {x} and {y}")
        self.url, self.ua, self.timeout = url, ua or user_agent(), timeout
        self.host = urlsplit(url).hostname or "tiles"
        self.dir = Path(cache_dir) / "".join(c if c.isalnum() or c in ".-" else "_" for c in self.host) if cache_dir else None
        self._mem: dict[tuple[int, int, int], tuple[bytes, dict]] = {}   # LRU (insertion order), MEM_TILES at most
        self._mem_lock = threading.Lock()                                 # fetches run in worker threads
        self.requests = 0

    def _paths(self, z: int, x: int, y: int) -> tuple[Path, Path] | None:
        if self.dir is None:
            return None
        base = self.dir / str(z) / str(x)
        return base / f"{y}.img", base / f"{y}.json"

    def _load(self, z: int, x: int, y: int) -> tuple[bytes, dict] | None:
        with self._mem_lock:
            hit = self._mem.pop((z, x, y), None)
            if hit:
                self._mem[(z, x, y)] = hit            # most recently used last
                return hit
        p = self._paths(z, x, y)
        if p and p[0].exists() and p[1].exists():
            try:
                return p[0].read_bytes(), json.loads(p[1].read_text())
            except (OSError, ValueError):
                return None
        return None

    def _store(self, z: int, x: int, y: int, data: bytes, meta: dict) -> None:
        with self._mem_lock:
            self._mem.pop((z, x, y), None)
            self._mem[(z, x, y)] = (data, meta)
            while len(self._mem) > MEM_TILES:
                del self._mem[next(iter(self._mem))]
        p = self._paths(z, x, y)
        if p:
            try:
                p[0].parent.mkdir(parents=True, exist_ok=True)
                p[0].write_bytes(data)
                p[1].write_text(json.dumps(meta))
            except OSError:
                pass

    @staticmethod
    def _ttl(headers, now: float) -> float:
        cc = (headers.get("Cache-Control") or "").lower()
        if "no-store" in cc:
            return now
        for part in cc.split(","):
            part = part.strip()
            if part.startswith("max-age="):
                try:
                    return now + max(0.0, float(part[8:]))
                except ValueError:
                    pass
        return now + DEFAULT_TTL

    def get(self, z: int, x: int, y: int, now: float | None = None) -> bytes | None:
        """Tile bytes (fresh from the cache, revalidated or fetched), or None on failure."""
        import urllib.error
        import urllib.request
        now = time.time() if now is None else now
        cached = self._load(z, x, y)
        if cached and cached[1].get("expires", 0) > now:
            return cached[0]
        req = urllib.request.Request(self.url.format(z=z, x=x, y=y), headers={"User-Agent": self.ua})
        if cached and cached[1].get("etag"):
            req.add_header("If-None-Match", cached[1]["etag"])
        if cached and cached[1].get("last_modified"):
            req.add_header("If-Modified-Since", cached[1]["last_modified"])
        self.requests += 1
        try:
            with _FETCH_SLOTS, urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = r.read(4 << 20)
                meta = {"etag": r.headers.get("ETag"), "last_modified": r.headers.get("Last-Modified"),
                        "expires": self._ttl(r.headers, now)}
                self._store(z, x, y, data, meta)
                return data
        except urllib.error.HTTPError as e:
            if e.code == 304 and cached:
                meta = dict(cached[1], expires=self._ttl(e.headers, now))
                self._store(z, x, y, cached[0], meta)
                return cached[0]
            return cached[0] if cached else None
        except Exception:
            return cached[0] if cached else None


class TileJob:
    """Fetches the tiles for one (range, size, centre) in a background thread and builds the scope-sized picture;
    ``result`` is None until it is ready or when it failed (``failed``). Nothing here blocks the frame loop."""

    def __init__(self, cache: TileCache, proj: Proj, range_km: float, radius_px: int, size, build,
                 reach_km: float | None = None) -> None:
        self.cache, self.proj, self.range_km, self.radius_px, self.size = cache, proj, range_km, radius_px, size
        self.reach_km = reach_km or range_km      # a rectangular scope needs tiles out to its corners
        self.result = None
        self.failed = False
        self.partial = False           # some tiles of the set could not be fetched (asked for again later)
        self.finished_at = 0.0
        self.done = threading.Event()
        self.cancelled = threading.Event()   # nobody wants this view any more: no further downloads
        self._build = build
        self.thread = threading.Thread(target=self._run, name="ttywall-tiles", daemon=True)
        self.thread.start()

    def cancel(self) -> None:
        """Stop after the tile being fetched (the tiles fetched so far stay in the cache)."""
        self.cancelled.set()

    def _run(self) -> None:
        try:
            z = pick_zoom(self.proj.lat0, self.range_km, self.radius_px)
            tiles = tile_set(self.proj, self.reach_km, z)
            while len(tiles) > MAX_TILES and z > 0:
                z -= 1
                tiles = tile_set(self.proj, self.reach_km, z)
            got = {}
            for t in tiles:
                if self.cancelled.is_set():
                    self.failed = True
                    return
                data = self.cache.get(z, *t)
                if data is not None:
                    got[t] = data
            self.partial = len(got) < len(tiles)
            if not got:
                self.failed = True
            else:
                self.result = self._build(self.proj, self.range_km, self.radius_px, self.size, z, got)
        except Exception as e:      # noqa: BLE001
            self.failed = True
            log.warning("map tiles failed (%s)", type(e).__name__)
        finally:
            self.finished_at = time.monotonic()
            self.done.set()


# ---- drawing (Pillow; imported here so the module itself loads without it) ----------------------------------------------
# Levels of the phosphor ramp (0..239) at brightness 1.0; the page option ``map_brightness`` scales them.
LEVELS = {"coast": 190, "lakes": 130, "rivers": 90, "border": 130, "admin1": 80, "runway": 220, "airport": 200,
          "label": 170}
RANGE_AIRPORTS = {"l": 250.0, "m": 100.0}         # an airport is drawn when the range (km) is at most this
RANGE_LABELS = {"l": 95.0, "m": 50.0}             # (95 km: still labelled on a 50 NM scope)             # ... and labelled when the range is at most this


def _lv(name: str, brightness: float) -> int:
    return max(1, min(235, round(LEVELS[name] * brightness)))


def size_of(S) -> tuple[int, int]:
    """A scope size given as one number (square) or as (width, height)."""
    return (S, S) if isinstance(S, int) else (int(S[0]), int(S[1]))


def reach_of(S, R: int, range_km: float, rect: bool) -> float:
    """Distance (km) from the centre the picture needs data for: the range for a round scope, the half diagonal of
    the rectangle for a square one (its corners lie beyond the range ring)."""
    if not rect:
        return range_km
    w, h = size_of(S)
    return range_km * max(1.0, math.hypot(w / 2, h / 2) / R)


def render_vector(S, cx: int, cy: int, R: int, proj: Proj, range_km: float, *, brightness: float = 0.7,
                  airports_on: bool = True, label_font=None, k: float = 1.0, rect: bool = False):
    """The vector map as an ``L`` picture (S x S or (w, h), ramp indices, 0 outside the range circle, or outside the
    picture for ``rect``: a square scope, the map fills it to the corners)."""
    from PIL import Image, ImageDraw
    W, H = size_of(S)
    im = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(im)
    s = R / range_km
    data = world()
    reach = reach_of(S, R, range_km, rect)
    for layer in LAYER_ORDER:
        lv = _lv(layer, brightness)
        for pts in data.lines(layer, proj, reach):
            xy = [(cx + e * s, cy - n * s) for e, n in pts]
            d.line(xy, fill=lv, width=1)
    if airports_on:
        for code, e, n, size, segs in airports_near(proj, reach):
            if range_km > RANGE_AIRPORTS[size]:
                continue
            x, y = cx + e * s, cy - n * s
            drawn = False
            for e1, n1, e2, n2 in segs:
                a, b = (cx + e1 * s, cy - n1 * s), (cx + e2 * s, cy - n2 * s)
                if math.hypot(a[0] - b[0], a[1] - b[1]) >= 3:
                    d.line((a, b), fill=_lv("runway", brightness), width=1)
                    drawn = True
            if not drawn:
                r = 3
                d.line((x - r, y, x + r, y), fill=_lv("airport", brightness))
                d.line((x, y - r, x, y + r), fill=_lv("airport", brightness))
            if label_font is not None and range_km <= RANGE_LABELS[size]:
                d.text((x + 6 * k, y + 4 * k), code, font=label_font, fill=_lv("label", brightness))
    return im if rect else _clip_circle(im, cx, cy, R)


def _clip_circle(im, cx: int, cy: int, R: int):
    from PIL import Image, ImageDraw
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).ellipse((cx - R, cy - R, cx + R, cy + R), fill=255)
    out = Image.new("L", im.size, 0)
    out.paste(im, mask=mask)
    return out


def render_tiles(proj: Proj, range_km: float, R: int, S, z: int, got: dict[tuple[int, int], bytes], *,
                 brightness: float = 0.7, rect: bool = False):
    """Reproject the fetched Web Mercator tiles into the scope: for a grid of destination vertices the source
    position in the tile mosaic is computed once (inverse azimuthal equidistant, then Mercator) and Pillow's MESH
    transform fills the cells. Luminance becomes a dim phosphor level (inverted: OSM land is light, the scope dark)."""
    import io

    from PIL import Image
    n = 1 << z
    W, H = size_of(S)
    cx, cy = W // 2, H // 2
    ctx, cty = merc_px(proj.lat0, proj.lon0, z)
    cpx = ctx

    def unwrap(tx: int) -> int:                  # tile column nearest to the centre (antimeridian)
        c = int(ctx // 256)
        return tx + n * round((c - tx) / n)

    cols = {t: unwrap(t[0]) for t in got}
    x0, x1 = min(cols.values()), max(cols.values())
    y0, y1 = min(t[1] for t in got), max(t[1] for t in got)
    mos = Image.new("L", ((x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256), 0)
    for t, data in got.items():
        try:
            tile = Image.open(io.BytesIO(data)).convert("L")
        except Exception:      # noqa: BLE001  (a broken tile is just missing)
            continue
        mos.paste(tile.resize((256, 256)) if tile.size != (256, 256) else tile, ((cols[t] - x0) * 256, (t[1] - y0) * 256))
    kmpp = range_km / R
    step = 24
    xs = list(range(0, W, step)) + [W]
    ys = list(range(0, H, step)) + [H]
    cache: dict[tuple[int, int], tuple[float, float]] = {}

    def src(x: int, y: int) -> tuple[float, float]:
        v = cache.get((x, y))
        if v is None:
            lat, lon = proj.inv((x - cx) * kmpp, (cy - y) * kmpp)
            px, py = merc_px(lat, lon, z)
            dx = (px - cpx + 128 * n) % (256 * n) - 128 * n
            v = (cpx + dx - x0 * 256, py - y0 * 256)
            cache[(x, y)] = v
        return v

    mesh = []
    for a, xa in enumerate(xs[:-1]):
        for b, ya in enumerate(ys[:-1]):
            xb, yb = xs[a + 1], ys[b + 1]
            q = (*src(xa, ya), *src(xa, yb), *src(xb, yb), *src(xb, ya))
            mesh.append(((xa, ya, xb, yb), q))
    out = mos.transform((W, H), Image.MESH, mesh, Image.BILINEAR)
    # Light tile styles (OpenStreetMap: land ~242, water ~200, roads near white, text dark) have little contrast once
    # inverted: stretch the inverted luminance inside the circle (1 % cut at both ends) so that the lightest ground is
    # 0 and the darkest detail is ``top``; water and roads then stand out above the scope's background.
    from PIL import ImageChops, ImageDraw
    mask = Image.new("L", (W, H), 255 if rect else 0)
    if not rect:
        ImageDraw.Draw(mask).ellipse((cx - R, cy - R, cx + R, cy + R), fill=255)
    inv = ImageChops.invert(out)
    hist = inv.histogram(mask=mask)
    total = sum(hist) or 1
    lo, hi, acc = 0, 255, 0
    for v in range(256):
        acc += hist[v]
        if acc > total * 0.01:
            lo = v
            break
    acc = 0
    for v in range(255, -1, -1):
        acc += hist[v]
        if acc > total * 0.01:
            hi = v
            break
    span = max(24, hi - lo)                  # a flat picture (one colour) stays dark instead of being stretched
    top = max(8, round(100 * brightness))
    lut = [round(top * min(1.0, max(0.0, (v - lo) / span)) ** 1.2) for v in range(256)]
    return inv.point(lut) if rect else _clip_circle(inv.point(lut), cx, cy, R)
