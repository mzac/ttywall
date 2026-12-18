"""Detailed local vector map of the graphics radar (``map: detailed``): an OpenStreetMap extract of the receiver's area,
downloaded once from an Overpass server (or read from a file you made) and kept as a compact, pre-projected, simplified
file under ``<data dir>/cache/osm``. It is drawn into the radar's static layer as phosphor lines: roads, railways,
water, built-up areas, runways and place names, with detail chosen by the view range.

Privacy: the area query sends a bounding box around the receiver (rounded to 0.05 degrees) to the Overpass server; the
cache holds coordinates relative to that rounded centre only, and no position is ever logged. Data: (c) OpenStreetMap
contributors, ODbL (the scope draws the attribution)."""
from __future__ import annotations

import array
import hashlib
import itertools
import json
import logging
import math
import os
import struct
import sys
import threading
import time
import unicodedata
import zlib
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlencode

from ttywall.render.gfx.geo import Proj
from ttywall.render.gfx.map import KM_DEG, OSM_ATTRIBUTION, airports_near, user_agent  # noqa: F401

log = logging.getLogger("ttywall.osm")

MAGIC = b"TTOSM1\n"
DEFAULT_OVERPASS = "https://overpass-api.de/api/interpreter"
MAX_AREA_KM = 400.0               # the area is never larger than this radius around the receiver
CELL_M = 25_000                   # spatial cells of the file (blocks are decoded per cell)
TOLS = (6.0, 30.0, 150.0)         # Douglas-Peucker tolerance in metres per level of detail (0 = finest)
DETAIL = {"low": 0.5, "normal": 1.0, "high": 1.5}
RETRY_S = 900.0                   # a failed build is tried again after this long
REQUEST_GAP_S = 5.0               # pause between the queries of one build (Overpass usage policy: be gentle)
BACKOFF_S = (10.0, 30.0, 90.0)    # waits before the retries of one query
QUERY_TIMEOUT_S = 120

# layer -> (reach km: drawn when the view range is at most this, phosphor level at brightness 1.0, width)
LAYERS: dict[str, tuple[float, int, int]] = {
    "built": (60.0, 40, 1), "street": (25.0, 70, 1), "rail": (150.0, 95, 1), "secondary": (120.0, 105, 1),
    "water": (250.0, 150, 1), "river": (250.0, 110, 1), "primary": (400.0, 135, 1), "motorway": (400.0, 180, 2),
    "coast": (400.0, 200, 1), "taxi": (60.0, 125, 1), "runway": (60.0, 225, 2),
}
DRAW_ORDER = ("built", "street", "rail", "secondary", "water", "river", "primary", "motorway", "coast", "taxi", "runway")
FILL_LEVEL = 10                   # faint fill of built-up areas
PLACE_REACH = {"city": 400.0, "town": 400.0, "suburb": 40.0, "village": 40.0, "hamlet": 20.0}
PLACE_RANK = {"city": 0, "town": 1, "suburb": 2, "village": 3, "hamlet": 4}
PLACE_LEVEL = {"city": 150, "town": 135, "suburb": 100, "village": 100, "hamlet": 85}

# Overpass: (group, [(statement, radius km)]); the radius is scaled by ``map_detail`` and capped at MAX_AREA_KM
_HW = 'way["highway"~"^({})$"]'
GROUPS: list[tuple[str, list[tuple[str, float]]]] = [
    ("roads", [(_HW.format("motorway|trunk|primary"), 400.0)]),
    ("roads2", [(_HW.format("secondary|tertiary"), 120.0)]),
    ("streets", [(_HW.format("residential|unclassified|living_street"), 25.0)]),
    ("rail", [('way["railway"="rail"]', 150.0)]),
    ("water", [('way["waterway"="river"]', 250.0), ('way["waterway"="canal"]', 120.0),
               ('way["natural"="coastline"]', 400.0), ('way["natural"="water"]', 250.0),
               ('rel["natural"="water"]', 250.0)]),
    ("urban", [('way["landuse"="residential"]', 60.0), ('node["place"~"^(city|town)$"]', 400.0),
               ('node["place"~"^(village|suburb|hamlet)$"]', 40.0)]),
    ("aero", [('way["aeroway"~"^(runway|taxiway|apron|helipad)$"]', 60.0)]),
]


# ---- classification and parsing of OSM data ----------------------------------------------------------------------
def classify(tags: dict[str, str]) -> str | None:
    hw = tags.get("highway")
    if hw:
        return {"motorway": "motorway", "trunk": "motorway", "primary": "primary", "secondary": "secondary",
                "tertiary": "secondary", "residential": "street", "unclassified": "street",
                "living_street": "street"}.get(hw)
    if tags.get("railway") == "rail":
        return "rail"
    if tags.get("waterway") in ("river", "canal"):
        return "river"
    nat = tags.get("natural")
    if nat == "coastline":
        return "coast"
    if nat == "water" or tags.get("landuse") in ("reservoir", "basin"):
        return "water"
    if tags.get("landuse") == "residential":
        return "built"
    aw = tags.get("aeroway")
    if aw == "runway":
        return "runway"
    if aw in ("taxiway", "apron", "helipad"):
        return "taxi"
    return None


def place_name(tags: dict[str, str]) -> str:
    """The label: English or international name when there is one, folded to ASCII (the bundled font has no more)."""
    raw = tags.get("name:en") or tags.get("int_name") or tags.get("name") or ""
    folded = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    return "".join(c for c in folded if c.isprintable()).strip()[:28]


Feature = tuple[str, list[list[tuple[float, float]]]]        # (layer, polylines of (lat, lon))
Place = tuple[str, str, float, float]                         # (kind, name, lat, lon)


def parse_osm(data: bytes) -> tuple[list[Feature], list[Place]]:
    """Overpass JSON (``out geom``) or plain ``.osm`` XML. Raises ValueError for anything else (a ``.osm.pbf`` needs
    converting first, see docs/plugins/adsb.md)."""
    head = data[:64].lstrip()
    if head[:1] == b"{":
        return _parse_json(data)
    if head[:1] == b"<":
        return _parse_xml(data)
    raise ValueError("not Overpass JSON or .osm XML (convert a .osm.pbf with osmium first)")


def _parse_json(data: bytes) -> tuple[list[Feature], list[Place]]:
    doc = json.loads(data)
    feats: list[Feature] = []
    places: list[Place] = []
    for el in doc.get("elements", ()):
        tags = el.get("tags") or {}
        typ = el.get("type")
        if typ == "node":
            kind = tags.get("place")
            name = place_name(tags)
            if kind in PLACE_RANK and name and "lat" in el and "lon" in el:
                places.append((kind, name, float(el["lat"]), float(el["lon"])))
            continue
        layer = classify(tags)
        if layer is None:
            continue
        lines: list[list[tuple[float, float]]] = []
        if typ == "way":
            geoms = [el.get("geometry")]
        elif typ == "relation":
            geoms = [m.get("geometry") for m in el.get("members", ()) if m.get("type") == "way"]
        else:
            continue
        for g in geoms:
            if g and len(g) >= 2:
                lines.append([(float(p["lat"]), float(p["lon"])) for p in g if p])
        if lines:
            feats.append((layer, lines))
    return feats, places


def _parse_xml(data: bytes) -> tuple[list[Feature], list[Place]]:
    import io
    import xml.etree.ElementTree as ET
    nodes: dict[str, tuple[float, float]] = {}
    ways: dict[str, tuple[list[str], dict[str, str]]] = {}
    rels: list[tuple[list[str], dict[str, str]]] = []
    places: list[Place] = []
    for _, el in ET.iterparse(io.BytesIO(data), events=("end",)):
        tag = el.tag
        if tag == "node":
            lat, lon = el.get("lat"), el.get("lon")
            if lat is not None and lon is not None:
                nodes[el.get("id", "")] = (float(lat), float(lon))
                tags = {t.get("k", ""): t.get("v", "") for t in el.findall("tag")}
                kind = tags.get("place")
                name = place_name(tags)
                if kind in PLACE_RANK and name:
                    places.append((kind, name, float(lat), float(lon)))
            el.clear()
        elif tag == "way":
            ways[el.get("id", "")] = ([n.get("ref", "") for n in el.findall("nd")],
                                      {t.get("k", ""): t.get("v", "") for t in el.findall("tag")})
            el.clear()
        elif tag == "relation":
            rels.append(([m.get("ref", "") for m in el.findall("member") if m.get("type") == "way"],
                         {t.get("k", ""): t.get("v", "") for t in el.findall("tag")}))
            el.clear()

    def geom(refs: list[str]) -> list[tuple[float, float]]:
        return [nodes[r] for r in refs if r in nodes]

    feats: list[Feature] = []
    for refs, tags in ways.values():
        layer = classify(tags)
        if layer and len(refs) >= 2:
            g = geom(refs)
            if len(g) >= 2:
                feats.append((layer, [g]))
    for members, tags in rels:
        layer = classify(tags)
        if layer:
            lines = [g for w in members if w in ways for g in [geom(ways[w][0])] if len(g) >= 2]
            if lines:
                feats.append((layer, lines))
    return feats, places


# ---- simplification and the file format --------------------------------------------------------------------------
def dp(pts: list[tuple[int, int]], tol: float) -> list[tuple[int, int]]:
    """Douglas-Peucker (iterative) on metre coordinates."""
    n = len(pts)
    if n < 3:
        return pts
    keep = bytearray(n)
    keep[0] = keep[-1] = 1
    t2 = tol * tol
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        ax, ay = pts[a]
        dx, dy = pts[b][0] - ax, pts[b][1] - ay
        l2 = dx * dx + dy * dy
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            px, py = pts[i]
            if l2:
                c = (px - ax) * dy - (py - ay) * dx
                d = c * c / l2
            else:
                d = float((px - ax) ** 2 + (py - ay) ** 2)
            if d > best:
                best, bi = d, i
        if best > t2:
            keep[bi] = 1
            stack.append((a, bi))
            stack.append((bi, b))
    return [p for p, k in zip(pts, keep) if k]


def _subdivide(pts: list[tuple[int, int]], step: int) -> list[tuple[int, int]]:
    """No segment longer than ``step`` (so a chunk filed under its first point's cell reaches at most one cell on)."""
    out = [pts[0]]
    for p in pts[1:]:
        q = out[-1]
        d = max(abs(p[0] - q[0]), abs(p[1] - q[1]))
        if d > step:
            m = d // step
            for i in range(1, m + 1):
                out.append((q[0] + (p[0] - q[0]) * i // (m + 1), q[1] + (p[1] - q[1]) * i // (m + 1)))
        out.append(p)
    return out


def _put(arr: array.array, chunk: list[tuple[int, int]]) -> None:
    arr.append(len(chunk))
    x0, y0 = chunk[0]
    arr.append(x0)
    arr.append(y0)
    px, py = x0, y0
    for x, y in chunk[1:]:
        arr.append(x - px)
        arr.append(y - py)
        px, py = x, y


def _tobytes(arr: array.array) -> bytes:
    if sys.byteorder == "big":
        arr = array.array("i", arr)
        arr.byteswap()
    return arr.tobytes()


class Builder:
    """Collects polylines (projected to metres around ``frame``'s centre) and places, then writes the file."""

    def __init__(self, frame: Proj) -> None:
        self.frame = frame
        self.layers: dict[str, list[list[tuple[int, int]]]] = {k: [] for k in LAYERS}
        self.places: list[list[Any]] = []
        self._seen: set[tuple[str, int, int]] = set()

    def add_features(self, feats: Iterable[Feature]) -> None:
        fwd = self.frame.fwd
        for layer, lines in feats:
            if layer not in self.layers:
                continue
            for ln in lines:
                pts: list[tuple[int, int]] = []
                for la, lo in ln:
                    e, n = fwd(la, lo)
                    p = (round(e * 1000), round(n * 1000))
                    if not pts or pts[-1] != p:
                        pts.append(p)
                pts = dp(pts, TOLS[0])
                if len(pts) >= 2:
                    self.layers[layer].append(pts)

    def add_places(self, places: Iterable[Place]) -> None:
        for kind, name, la, lo in places:
            e, n = self.frame.fwd(la, lo)
            key = (name, round(e / 200), round(n / 200))
            if key not in self._seen:
                self._seen.add(key)
                self.places.append([kind, name, round(e * 1000), round(n * 1000)])

    def finish(self) -> bytes:
        blocks: dict[str, array.array] = {}
        for layer, lines in self.layers.items():
            cur = lines
            for lod, tol in enumerate(TOLS):
                if lod:
                    nxt = []
                    for pts in cur:
                        q = dp(pts, tol)
                        xs, ys = [p[0] for p in q], [p[1] for p in q]
                        if len(q) >= 2 and max(max(xs) - min(xs), max(ys) - min(ys)) >= 2 * tol:
                            nxt.append(q)
                    cur = nxt
                for pts in cur:
                    pts = _subdivide(pts, CELL_M // 2)
                    chunk = [pts[0]]
                    cell = (pts[0][0] // CELL_M, pts[0][1] // CELL_M)
                    for p in pts[1:]:
                        c = (p[0] // CELL_M, p[1] // CELL_M)
                        chunk.append(p)
                        if c != cell:
                            self._emit(blocks, layer, lod, cell, chunk)
                            chunk, cell = [p], c
                    self._emit(blocks, layer, lod, cell, chunk)
        body = bytearray()
        index: dict[str, list[int]] = {}
        for key in sorted(blocks):
            z = zlib.compress(_tobytes(blocks[key]), 6)
            index[key] = [len(body), len(z)]
            body += z
        head = zlib.compress(json.dumps({"v": 1, "built": time.time(), "tols": TOLS, "cell": CELL_M, "index": index,
                                         "places": self.places}, separators=(",", ":")).encode())
        return MAGIC + struct.pack("<I", len(head)) + head + bytes(body)

    @staticmethod
    def _emit(blocks: dict[str, array.array], layer: str, lod: int, cell: tuple[int, int],
              chunk: list[tuple[int, int]]) -> None:
        if len(chunk) >= 2:
            _put(blocks.setdefault(f"{layer}:{lod}:{cell[0]}:{cell[1]}", array.array("i")), chunk)


class OsmStore:
    """A built file, decoded per (layer, level of detail, cell) on demand."""

    def __init__(self, raw: bytes) -> None:
        if not raw.startswith(MAGIC):
            raise ValueError("not a ttywall osm file")
        n = struct.unpack("<I", raw[len(MAGIC):len(MAGIC) + 4])[0]
        s = len(MAGIC) + 4
        head = json.loads(zlib.decompress(raw[s:s + n]))
        self.raw, self.base = raw, s + n
        self.built = float(head["built"])
        self.cell = int(head["cell"])
        self.places: list[tuple[str, str, int, int]] = [tuple(p) for p in head["places"]]   # type: ignore[misc]
        self.index: dict[tuple[str, int], dict[tuple[int, int], tuple[int, int]]] = {}
        for key, (off, ln) in head["index"].items():
            layer, lod, cx, cy = key.split(":")
            self.index.setdefault((layer, int(lod)), {})[(int(cx), int(cy))] = (off, ln)
        self._cache: dict[tuple, list[tuple[list[int], list[int]]]] = {}

    def block(self, layer: str, lod: int, cx: int, cy: int) -> list[tuple[list[int], list[int]]]:
        key = (layer, lod, cx, cy)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        ent = self.index.get((layer, lod), {}).get((cx, cy))
        out: list[tuple[list[int], list[int]]] = []
        if ent:
            a = array.array("i")
            a.frombytes(zlib.decompress(self.raw[self.base + ent[0]:self.base + ent[0] + ent[1]]))
            if sys.byteorder == "big":
                a.byteswap()
            pos, total = 0, len(a)
            acc = itertools.accumulate
            while pos < total:
                n = a[pos]
                d = a[pos + 3:pos + 3 + 2 * (n - 1)]
                out.append((list(acc(d[0::2], initial=a[pos + 1])), list(acc(d[1::2], initial=a[pos + 2]))))
                pos += 3 + 2 * (n - 1)
        if len(self._cache) > 1500:
            self._cache.clear()
        self._cache[key] = out
        return out

    def lines(self, layer: str, lod: int, x0: float, y0: float, x1: float, y1: float):
        """Polylines (xs, ys in metres) of the cells that touch the box (and one cell around it)."""
        c = self.cell
        cells = self.index.get((layer, lod))
        if not cells:
            return
        for cx in range(int(x0 // c) - 1, int(x1 // c) + 2):
            for cy in range(int(y0 // c) - 1, int(y1 // c) + 2):
                if (cx, cy) in cells:
                    yield from self.block(layer, lod, cx, cy)


# ---- the area: download or read a file, build in a background thread, refresh -------------------------------------------
_NET = threading.Lock()                  # one Overpass request at a time in the whole process


def _round_centre(home: tuple[float, float]) -> tuple[float, float]:
    return round(round(home[0] / 0.05) * 0.05, 2), round(round(home[1] / 0.05) * 0.05, 2)


def bbox(centre: tuple[float, float], radius_km: float) -> tuple[float, float, float, float]:
    r = min(radius_km, MAX_AREA_KM)
    dlat = r / KM_DEG
    dlon = min(180.0, r / (KM_DEG * max(0.05, math.cos(math.radians(centre[0])))))
    return (max(-90.0, centre[0] - dlat), max(-180.0, centre[1] - dlon),
            min(90.0, centre[0] + dlat), min(180.0, centre[1] + dlon))


def queries(centre: tuple[float, float], detail: str) -> list[tuple[str, str]]:
    """The bounded Overpass queries (one per group) for the area."""
    f = DETAIL.get(detail, 1.0)
    out = []
    for name, stmts in GROUPS:
        body = []
        for st, r in stmts:
            s, w, n, e = bbox(centre, r * f)
            body.append(f"  {st}({s:.4f},{w:.4f},{n:.4f},{e:.4f});")
        out.append((name, f"[out:json][timeout:{QUERY_TIMEOUT_S}][maxsize:536870912];\n(\n" + "\n".join(body)
                    + "\n);\nout geom qt;"))
    return out


class OsmArea:
    def __init__(self, centre: tuple[float, float], *, url: str | None, detail: str, file: str | None,
                 cache_dir: str | None, refresh_days: float) -> None:
        self.centre, self.url, self.detail, self.file = centre, url or DEFAULT_OVERPASS, detail, file
        self.cache_dir, self.refresh_s = cache_dir, max(1.0, float(refresh_days)) * 86400
        self.frame = Proj(*centre)
        self.store: OsmStore | None = None
        self.state = "idle"               # idle | building | ready | failed
        self.failed_at = 0.0
        self.thread: threading.Thread | None = None
        self.path = Path(cache_dir) / f"{self.key()}.bin" if cache_dir else None
        self._load_cache()

    def key(self) -> str:
        src = self.file or self.url
        st = ""
        if self.file:
            try:
                s = os.stat(self.file)
                st = f"{s.st_size}:{s.st_mtime_ns}"
            except OSError:
                pass
        raw = f"v1|{self.centre[0]:.2f},{self.centre[1]:.2f}|{src}|{self.detail}|{st}"
        return hashlib.sha256(raw.encode()).hexdigest()[:20]

    @property
    def ready(self) -> bool:
        return self.store is not None

    def _load_cache(self) -> None:
        if self.path is not None and self.path.exists():
            try:
                self.store = OsmStore(self.path.read_bytes())
                self.state = "ready"
            except (OSError, ValueError, KeyError, zlib.error):
                self.store = None

    def poll(self, now: float | None = None) -> None:
        """Called whenever the map is wanted: starts the first build, a refresh after ``map_refresh_days``, or a retry."""
        now = time.time() if now is None else now
        if self.state == "building":
            return
        if self.store is None:
            if self.state != "failed" or now - self.failed_at > RETRY_S:
                self._start()
        elif not self.file and now - self.store.built > self.refresh_s and now - self.failed_at > RETRY_S:
            self._start()

    def _start(self) -> None:
        self.state = "building"
        self.thread = threading.Thread(target=self._run, name="ttywall-osm", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            raw = self.build()
            store = OsmStore(raw)
            if self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_bytes(raw)
                    os.replace(tmp, self.path)
                except OSError:
                    pass
            self.store, self.state = store, "ready"
            log.info("detailed map ready (%d kB)", len(raw) // 1024)
        except Exception as e:      # noqa: BLE001
            self.failed_at = time.time()
            self.state = "ready" if self.store is not None else "failed"
            log.warning("detailed map could not be built (%s); %s", type(e).__name__,
                        "the old extract stays" if self.store is not None else "the vector map is used")

    def build(self) -> bytes:
        b = Builder(self.frame)
        if self.file:
            feats, places = parse_osm(Path(self.file).read_bytes())
            b.add_features(feats)
            b.add_places(places)
        else:
            for i, (_, q) in enumerate(queries(self.centre, self.detail)):
                if i:
                    time.sleep(REQUEST_GAP_S)
                feats, places = parse_osm(self.fetch(q))
                b.add_features(feats)
                b.add_places(places)
        return b.finish()

    def fetch(self, query: str) -> bytes:
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.url, data=urlencode({"data": query}).encode(), method="POST",
                                     headers={"User-Agent": user_agent(), "Accept": "application/json"})
        last: Exception | None = None
        for attempt in range(len(BACKOFF_S) + 1):
            if attempt:
                time.sleep(BACKOFF_S[attempt - 1])
            try:
                with _NET, urllib.request.urlopen(req, timeout=QUERY_TIMEOUT_S + 30) as r:
                    data = r.read(512 << 20)
                if b'"remark"' in data[-600:] and b"error" in data[-600:]:
                    raise OSError("overpass remark")           # a runtime error answered with 200: try again
                return data
            except urllib.error.HTTPError as e:
                last = e
                if e.code not in (429, 500, 502, 503, 504):
                    break
            except Exception as e:      # noqa: BLE001
                last = e
        raise last or OSError("fetch failed")


_AREAS: dict[tuple, OsmArea] = {}
_LOCK = threading.Lock()


def area_for(home: tuple[float, float], *, url: str | None = None, detail: str = "normal", file: str | None = None,
             cache_dir: str | None = None, refresh_days: float = 30) -> OsmArea:
    """The (shared) area object for a receiver position; starts or refreshes its build in the background."""
    centre = _round_centre(home)
    k = (centre, url, detail, file, cache_dir)
    with _LOCK:
        a = _AREAS.get(k)
        if a is None:
            if len(_AREAS) > 8:
                _AREAS.pop(next(iter(_AREAS)))
            a = _AREAS[k] = OsmArea(centre, url=url, detail=detail, file=file, cache_dir=cache_dir,
                                    refresh_days=refresh_days)
    a.poll()
    return a


# ---- drawing ------------------------------------------------------------------------------------------------------
def lod_for(range_km: float, R: int) -> int:
    """Coarsest level whose tolerance stays under 0.7 pixel."""
    m_px = range_km * 1000.0 / max(1, R)
    lod = 0
    for i, t in enumerate(TOLS):
        if t <= 0.7 * m_px:
            lod = i
    return lod


def _flat(xs: list[int], ys: list[int], ox: float, oy: float, cx: int, cy: int, s: float) -> list[float]:
    flat: list[float] = [0.0] * (2 * len(xs))
    flat[0::2] = [cx + (x - ox) * s for x in xs]
    flat[1::2] = [cy - (y - oy) * s for y in ys]
    return flat


def _dashes(flat: list[float], on: float, off: float):
    """Segments (x0, y0, x1, y1) of a dashed polyline."""
    pen, drawing = 0.0, True
    for i in range(0, len(flat) - 2, 2):
        x0, y0, x1, y1 = flat[i], flat[i + 1], flat[i + 2], flat[i + 3]
        ln = math.hypot(x1 - x0, y1 - y0)
        t = 0.0
        while t < ln:
            lim = on if drawing else off
            step = min(ln - t, lim - pen)
            if drawing:
                a, b = t / ln, (t + step) / ln
                yield (x0 + (x1 - x0) * a, y0 + (y1 - y0) * a, x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)
            t += step
            pen += step
            if pen >= lim - 1e-9:
                pen, drawing = 0.0, not drawing


def render_detailed(area: OsmArea, S: int, cx: int, cy: int, R: int, proj: Proj, range_km: float, *,
                    brightness: float = 0.7, labels: bool = True, label_font=None, airports_on: bool = True,
                    k: float = 1.0):
    """The detailed map as an ``L`` picture (S x S, ramp indices, 0 outside the range circle)."""
    from PIL import Image, ImageDraw

    from ttywall.render.gfx.map import RANGE_LABELS, _clip_circle, _lv, world
    store = area.store
    assert store is not None
    im = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(im)
    s = R / (range_km * 1000.0)                     # pixels per metre
    oe, on = (v * 1000.0 for v in area.frame.fwd(proj.lat0, proj.lon0))    # the view's centre in the area frame
    half = range_km * 1000.0 * 1.05
    box = (oe - half, on - half, oe + half, on + half)
    f = DETAIL.get(area.detail, 1.0)
    lod = lod_for(range_km, R)
    lv = lambda v: max(1, min(235, round(v * brightness)))          # noqa: E731
    # borders of the bundled data (OpenStreetMap extracts here hold none), under everything
    for layer, lvl in (("admin1", 80), ("border", 130)):
        for pts in world().lines(layer, proj, range_km):
            d.line([(cx + e / range_km * R, cy - n / range_km * R) for e, n in pts], fill=lv(lvl))
    for layer in DRAW_ORDER:
        reach, level, width = LAYERS[layer]
        if range_km > reach * f:
            continue
        fill = lv(level)
        w = width if layer != "runway" or range_km > 30 else 3
        for xs, ys in store.lines(layer, lod, *box):
            if len(xs) < 2:
                continue
            flat = _flat(xs, ys, oe, on, cx, cy, s)
            if layer == "built":
                if xs[0] == xs[-1] and ys[0] == ys[-1] and len(xs) >= 4:
                    d.polygon(flat, fill=max(1, round(FILL_LEVEL * brightness)))
                d.line(flat, fill=fill, width=1)
            elif layer == "rail":
                for seg in _dashes(flat, 7 * k, 4 * k):
                    d.line(seg, fill=fill, width=1)
            elif w > 1:
                d.line(flat, fill=fill, width=w, joint="curve")
            else:
                d.line(flat, fill=fill, width=1)
    if airports_on:
        for code, e, n, size, segs in airports_near(proj, range_km):
            from ttywall.render.gfx.map import RANGE_AIRPORTS
            if range_km > RANGE_AIRPORTS[size]:
                continue
            x, y = cx + e / range_km * R, cy - n / range_km * R
            osm_runways = range_km <= LAYERS["runway"][0] * f
            if not osm_runways:                      # beyond the extract's runways: the bundled strokes
                drawn = False
                for e1, n1, e2, n2 in segs:
                    a = (cx + e1 / range_km * R, cy - n1 / range_km * R)
                    b = (cx + e2 / range_km * R, cy - n2 / range_km * R)
                    if math.hypot(a[0] - b[0], a[1] - b[1]) >= 3:
                        d.line((a, b), fill=_lv("runway", brightness), width=1)
                        drawn = True
                if not drawn:
                    d.line((x - 3, y, x + 3, y), fill=_lv("airport", brightness))
                    d.line((x, y - 3, x, y + 3), fill=_lv("airport", brightness))
            if label_font is not None and range_km <= RANGE_LABELS[size]:
                d.text((x + 6 * k, y + 4 * k), code, font=label_font, fill=_lv("label", brightness))
    if labels and label_font is not None:
        _place_labels(d, store, label_font, box, oe, on, cx, cy, R, s, range_km, f, lv, k)
    return _clip_circle(im, cx, cy, R)


def _place_labels(d, store: OsmStore, font, box, oe: float, on: float, cx: int, cy: int, R: int, s: float,
                  range_km: float, f: float, lv, k: float) -> None:
    cand = [p for p in store.places if range_km <= PLACE_REACH.get(p[0], 0) * f
            and box[0] <= p[2] <= box[2] and box[1] <= p[3] <= box[3]]
    cand.sort(key=lambda p: PLACE_RANK[p[0]])
    taken: list[tuple[float, float, float, float]] = []
    for kind, name, e, n in cand[:400]:
        x, y = cx + (e - oe) * s, cy - (n - on) * s
        if (x - cx) ** 2 + (y - cy) ** 2 > (R - 6) ** 2:
            continue
        bb = d.textbbox((x + 5 * k, y - 8 * k), name, font=font)
        rect = (bb[0] - 3, bb[1] - 2, bb[2] + 3, bb[3] + 2)
        if any(rect[0] < t[2] and t[0] < rect[2] and rect[1] < t[3] and t[1] < rect[3] for t in taken):
            continue
        taken.append(rect)
        lvl = lv(PLACE_LEVEL[kind])
        d.rectangle((x - 1, y - 1, x + 1, y + 1), fill=lvl)
        d.text((x + 5 * k, y - 8 * k), name, font=font, fill=lvl)
