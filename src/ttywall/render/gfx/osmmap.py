"""Detailed local vector map of the graphics radar (``map: detailed``): an OpenStreetMap extract of the receiver's area,
downloaded once from an Overpass server (or read from a file you made) and kept as a compact, pre-projected, simplified
file under ``<data dir>/cache/osm``. It is drawn into the radar's static layer as phosphor lines: roads, railways,
water, built-up areas, runways and place names, with detail chosen by the view range.

Volume: OpenStreetMap is dense (measured: motorway + trunk + primary roads of a 50 x 50 km box around a large city
are 30 MB of Overpass JSON, residential streets ~300 points per km2), so each layer is downloaded only as far as it is
drawn (``LAYERS`` reach), the larger areas in a few tiles, and beyond its reach a layer gives way to the bundled
Natural Earth lines (coast, lakes, rivers).

Privacy: the area queries send bounding boxes around the receiver (centre rounded to 0.05 degrees) to the Overpass
server; the cache holds coordinates relative to that rounded centre only, and no position is ever logged. Data: (c)
OpenStreetMap contributors, ODbL (the scope draws the attribution)."""
from __future__ import annotations

import array
import collections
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

PARTIAL_MAGIC = b"TTOSP4\n"      # a build in progress: the tiles done and what they gave
PARTIAL_MAX_AGE_S = 2 * 86400     # an older partial build is thrown away (the map would be a mix of two dates)
PROGRESS_EVERY = 3                # a progress line in the log every this many tiles
MAGIC = b"TTOSM4\n"           # v4: sea and island rings, lake holes (v3 and older files are ignored)
FORMAT = 4
DEFAULT_OVERPASS = "https://overpass-api.de/api/interpreter"
# public instances tried in turn when the default is busy (502/503/429) or unreachable; an own overpass_url is used alone
OVERPASS_MIRRORS = (DEFAULT_OVERPASS, "https://overpass.openstreetmap.fr/api/interpreter",
                    "https://overpass.kumi.systems/api/interpreter", "https://overpass.private.coffee/api/interpreter")
MAX_AREA_KM = 400.0               # the area is never larger than this radius around the receiver
TOLS = (6.0, 30.0, 150.0)         # Douglas-Peucker tolerance in metres per level of detail (0 = finest)
CELLS = (5_000, 20_000, 50_000)   # spatial cell (m) per level of detail: blocks are decoded and drawn per cell
DETAIL = {"low": 0.5, "normal": 1.0, "high": 1.5}
RETRY_S = 900.0                   # a failed build is tried again after this long, doubled per failure ...
RETRY_MAX_S = 6 * 3600.0          # ... up to this
REQUEST_GAP_S = 5.0               # pause between the queries of one build (Overpass usage policy: be gentle)
BACKOFF_S = (30.0, 90.0, 240.0)   # waits before the retries of one query (server busy: 429/502/503/504, network)
RETRY_AFTER_MAX_S = 900.0
QUERY_TIMEOUT_S = 180
MAX_SPLIT = 2                     # a tile the server cannot answer in time is split in four, at most twice
READ_LIMIT = 256 << 20

# layer -> (reach km: drawn, and downloaded, when the view range is at most this; phosphor level at brightness 1.0;
# width). Reach is scaled by ``map_detail``. ``built`` and ``water`` are areas: the level is the fill, they never get
# an outline (a thin ring round every pond and field was the "small artifacts" of the old map).
LAYERS: dict[str, tuple[float, int, int]] = {
    "built": (25.0, 12, 1), "street": (8.0, 62, 1), "rail": (60.0, 88, 1), "secondary": (30.0, 82, 1),
    "water": (60.0, 22, 1), "river": (150.0, 105, 1), "canal": (15.0, 84, 1), "primary": (80.0, 112, 1),
    "trunk": (250.0, 140, 1), "motorway": (400.0, 175, 2), "coast": (150.0, 195, 1), "taxi": (15.0, 110, 1),
    "runway": (60.0, 225, 2),
    # the marine profile of the ships chart (#789, ``marine_plan``); the radar neither asks for nor draws these
    "pier": (20.0, 0, 1), "breakwater": (20.0, 0, 1), "ferry": (40.0, 0, 1), "dock": (20.0, 0, 1), "marina": (20.0, 0, 1),
    # derived areas (no Overpass statement of their own): ``sea`` and ``isle`` are rings assembled from the coastline
    # (water on its right: ``sea`` clockwise, ``isle`` counter-clockwise), ``hole`` the inner rings of lakes
    "sea": (150.0, 22, 1), "isle": (150.0, 0, 1), "hole": (60.0, 0, 1),
}
# line widths in pixels where they are not the whole number of LAYERS (drawn supersampled, so 1.3 is a real 1.3)
WIDTHS = {"coast": 1.3, "motorway": 1.6, "trunk": 1.2, "runway": 2.2}
SUPERSAMPLE = 2                   # the static map is drawn at this many times the size and averaged down: smooth lines
MAX_SS_PIXELS = 16_000_000        # ... unless that picture would be larger than this (then 1x, as before)
DRAW_ORDER = ("sea", "isle", "built", "water", "hole", "street", "secondary", "rail", "canal", "river", "primary", "trunk", "motorway",
              "coast", "taxi", "runway")
AREA_LAYERS = ("built", "water", "hole", "sea", "isle", "dock", "marina")   # drawn as fills of closed rings only
SEA_FRAC = 0.98                   # the sea is closed along a box this much of the downloaded coastline's box
MAX_SEA_POINTS = 3_000_000        # more coastline than this (points) is not assembled into sea: lines only
# size cuts, in pixels at the zoom drawn (see ``_keep``)
MIN_RING_PX = 9                   # a closed shape smaller than this (extent) is not drawn
MIN_LINE_PX = 14                  # a line that touches nothing else and is shorter than this is not drawn
MIN_RUNWAY_PX = 7
MIN_WATER_AREA_PX = 60            # a water body needs this many square pixels ...
MIN_WATER_THICK_PX = 2.0          # ... and a thickness (2 * area / perimeter) of this many pixels
ISOLATED_EXEMPT = ("coast", "runway", "built", "water", "hole", "sea", "isle")
NE_BEYOND = {"coast": "coast", "water": "lakes", "river": "rivers"}   # bundled stand-in past the layer's reach
NE_LEVEL = {"water": LAYERS["river"][1]}  # the bundled lakes are lines: at the river level, not the faint water fill
PLACE_REACH = {"city": 400.0, "town": 60.0, "suburb": 12.0, "village": 12.0, "hamlet": 0.0}   # hamlets: never
PLACE_RANK = {"city": 0, "town": 1, "suburb": 2, "village": 3, "hamlet": 4}
MAX_LABELS = 22                   # place names per picture (the biggest first); cities are drawn in capitals
PLACE_LEVEL = {"city": 150, "town": 130, "suburb": 95, "village": 95, "hamlet": 80}

# Overpass groups: (name, grid n: the area is asked for in n x n tiles (a city's primary roads in a 75 km tile are
# ~30 MB of JSON, ~150 MB while parsed), [(statement, layer whose reach is its radius)])
_HW = 'way["highway"~"^({})$"]'
GROUPS: list[tuple[str, int, list[tuple[str, str]]]] = [
    ("major", 3, [('way["highway"="motorway"]', "motorway"), ('way["highway"="trunk"]', "trunk")]),
    ("primary", 4, [('way["highway"="primary"]', "primary")]),
    ("secondary", 4, [(_HW.format("secondary|tertiary"), "secondary")]),
    ("streets", 2, [(_HW.format("residential|unclassified|living_street"), "street")]),
    ("water", 2, [('way["railway"="rail"]', "rail"), ('way["waterway"="river"]', "river"),
                  ('way["natural"="coastline"]', "coast"), ('way["waterway"="canal"]', "canal"),
                  ('way["natural"="water"]', "water"), ('way["landuse"="reservoir"]', "water"),
                  ('rel["natural"="water"]', "water")]),
    ("urban", 1, [('way["landuse"="residential"]', "built"), ('node["place"="city"]', "@city"),
                  ('node["place"="town"]', "@town"), ('node["place"~"^(village|suburb)$"]', "@village")]),
    ("aero", 1, [('way["aeroway"="runway"]', "runway"), ('way["aeroway"~"^(taxiway|apron)$"]', "taxi")]),
]


def reach(layer: str) -> float:
    if layer.startswith("@"):
        return PLACE_REACH[layer[1:]]
    return LAYERS[layer][0]


# ---- classification and parsing of OSM data ----------------------------------------------------------------------
def classify(tags: dict[str, str]) -> str | None:
    hw = tags.get("highway")
    if hw:
        return {"motorway": "motorway", "trunk": "trunk", "primary": "primary", "secondary": "secondary",
                "tertiary": "secondary", "residential": "street", "unclassified": "street",
                "living_street": "street"}.get(hw)
    if tags.get("railway") == "rail":
        return "rail"
    if tags.get("waterway") == "river":
        return "river"
    if tags.get("waterway") == "canal":
        return "canal"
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
    if aw in ("taxiway", "apron"):                  # helipads are never drawn
        return "taxi"
    return None


def classify_marine(tags: dict[str, str]) -> str | None:
    """The layers of the ships chart: coast, water, harbour structures and ferry routes. No roads, rail or towns."""
    made = tags.get("man_made")
    if made in ("pier", "quay", "groyne"):
        return "pier"
    if made == "breakwater":
        return "breakwater"
    water = tags.get("waterway")
    if water == "dock":
        return "dock"
    if tags.get("leisure") == "marina":
        return "marina"
    if tags.get("route") == "ferry":
        return "ferry"
    if water == "riverbank":
        return "water"
    layer = classify(tags)
    return layer if layer in ("coast", "water", "river", "canal") else None


def place_of(tags: dict[str, str], marine: bool) -> str:
    """The kind of a named node: a place, and on the ships chart also a harbour or a marina."""
    if marine and (tags.get("seamark:type") == "harbour" or tags.get("harbour") == "yes" or
                   tags.get("leisure") == "marina"):
        return "harbour"
    kind = tags.get("place", "")
    return kind if kind in PLACE_RANK else ""


def place_name(tags: dict[str, str]) -> str:
    """The label: English or international name when there is one, folded to ASCII (the bundled font has no more)."""
    raw = tags.get("name:en") or tags.get("int_name") or tags.get("name") or ""
    folded = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    return "".join(c for c in folded if c.isprintable()).strip()[:28]


Feature = tuple[str, list[list[tuple[float, float]]]]        # (layer, polylines of (lat, lon))
Place = tuple[str, str, float, float]                         # (kind, name, lat, lon)


def parse_osm(data: bytes, seen: set | None = None, marine: bool = False) -> tuple[list[Feature], list[Place]]:
    """Overpass JSON (``out geom``) or plain ``.osm`` XML. Raises ValueError for anything else (a ``.osm.pbf`` needs
    converting first, see docs/plugins/adsb.md). ``seen`` (JSON only): ids of elements already taken (a way that
    crosses two tiles comes twice)."""
    head = data[:64].lstrip()
    if head[:1] == b"{":
        return _parse_json(data, seen, marine)
    if head[:1] == b"<":
        return _parse_xml(data, marine)
    raise ValueError("not Overpass JSON or .osm XML (convert a .osm.pbf with osmium first)")


def _pt(d: dict) -> Any:
    """json object hook: geometry points become (lat, lon) tuples as they are parsed (a third of the memory)."""
    if len(d) == 2 and "lat" in d and "lon" in d:
        return (float(d["lat"]), float(d["lon"]))
    return d


def _parse_json(data: bytes, seen: set | None = None, marine: bool = False) -> tuple[list[Feature], list[Place]]:
    sort = classify_marine if marine else classify
    doc = json.loads(data, object_hook=_pt)
    feats: list[Feature] = []
    places: list[Place] = []
    for el in doc.get("elements", ()):
        if not isinstance(el, dict):
            continue
        tags = el.get("tags") or {}
        typ = el.get("type")
        if seen is not None and "id" in el:
            oid = (typ, el["id"])
            if oid in seen:
                continue
            seen.add(oid)
        if typ == "node":
            kind = place_of(tags, marine)
            name = place_name(tags)
            if kind and name and "lat" in el and "lon" in el:
                places.append((kind, name, float(el["lat"]), float(el["lon"])))
            continue
        layer = sort(tags)
        if layer is None:
            continue
        if typ == "way":
            geoms = [el.get("geometry")]
            inner = [False]
        elif typ == "relation":
            mem = [m for m in el.get("members", ()) if isinstance(m, dict) and m.get("type") == "way"]
            geoms = [m.get("geometry") for m in mem]
            inner = [m.get("role") == "inner" for m in mem]
        else:
            continue
        lines: list[list[tuple[float, float]]] = []
        holes: list[list[tuple[float, float]]] = []
        for g, inn in zip(geoms, inner):
            if not g:
                continue
            into = holes if inn and layer == "water" else lines     # the islands of a lake are not lake
            run: list[tuple[float, float]] = []
            for p in g:                       # a null (point outside a clipped geometry) breaks the line
                if isinstance(p, tuple):
                    run.append(p)
                elif isinstance(p, dict) and "lat" in p and "lon" in p:
                    run.append((float(p["lat"]), float(p["lon"])))
                else:
                    if len(run) >= 2:
                        into.append(run)
                    run = []
            if len(run) >= 2:
                into.append(run)
        if lines:
            feats.append((layer, lines))
        if holes:
            feats.append(("hole", holes))
    return feats, places


def _parse_xml(data: bytes, marine: bool = False) -> tuple[list[Feature], list[Place]]:
    sort = classify_marine if marine else classify
    import io
    import xml.etree.ElementTree as ET
    nodes: dict[str, tuple[float, float]] = {}
    ways: dict[str, tuple[list[str], dict[str, str]]] = {}
    rels: list[tuple[list[tuple[str, str]], dict[str, str]]] = []
    places: list[Place] = []
    for _, el in ET.iterparse(io.BytesIO(data), events=("end",)):
        tag = el.tag
        if tag == "node":
            lat, lon = el.get("lat"), el.get("lon")
            if lat is not None and lon is not None:
                nodes[el.get("id", "")] = (float(lat), float(lon))
                tags = {t.get("k", ""): t.get("v", "") for t in el.findall("tag")}
                kind = place_of(tags, marine)
                name = place_name(tags)
                if kind and name:
                    places.append((kind, name, float(lat), float(lon)))
            el.clear()
        elif tag == "way":
            ways[el.get("id", "")] = ([n.get("ref", "") for n in el.findall("nd")],
                                      {t.get("k", ""): t.get("v", "") for t in el.findall("tag")})
            el.clear()
        elif tag == "relation":
            rels.append(([(m.get("ref", ""), m.get("role", "")) for m in el.findall("member") if m.get("type") == "way"],
                         {t.get("k", ""): t.get("v", "") for t in el.findall("tag")}))
            el.clear()

    def geom(refs: list[str]) -> list[tuple[float, float]]:
        return [nodes[r] for r in refs if r in nodes]

    feats: list[Feature] = []
    for refs, tags in ways.values():
        layer = sort(tags)
        if layer and len(refs) >= 2:
            g = geom(refs)
            if len(g) >= 2:
                feats.append((layer, [g]))
    for members, tags in rels:
        layer = sort(tags)
        if layer:
            lines = [g for w, role in members if w in ways and not (role == "inner" and layer == "water")
                     for g in [geom(ways[w][0])] if len(g) >= 2]
            holes = [g for w, role in members if w in ways and role == "inner" and layer == "water"
                     for g in [geom(ways[w][0])] if len(g) >= 2]
            if lines:
                feats.append((layer, lines))
            if holes:
                feats.append(("hole", holes))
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


def join_chains(ends: list[tuple[Any, Any]]) -> list[list[tuple[int, bool]]]:
    """Which lines continue one another. ``ends`` holds (first point, last point) per line; two lines are joined where
    exactly two line ends meet in one point (a junction of three or more is left alone, so is a closed line). Returns
    chains of (line index, reversed): the lines of a chain are laid end to end, a ring closes when its ends meet."""
    at: dict[Any, list[int]] = {}
    for i, (p, q) in enumerate(ends):
        if p != q:
            at.setdefault(p, []).append(i)
            at.setdefault(q, []).append(i)
    used = bytearray(len(ends))

    def first(i: int, rev: bool) -> Any:
        return ends[i][1] if rev else ends[i][0]

    def last(i: int, rev: bool) -> Any:
        return ends[i][0] if rev else ends[i][1]

    def other(pt: Any, i: int) -> int | None:
        near = at.get(pt, ())
        if len(near) != 2:
            return None
        j = near[0] if near[1] == i else near[1]
        return None if used[j] else j

    out: list[list[tuple[int, bool]]] = []
    for i in range(len(ends)):
        if used[i]:
            continue
        used[i] = 1
        chain = [(i, False)]
        out.append(chain)
        if ends[i][0] == ends[i][1]:
            continue
        while True:                               # at the tail
            pt = last(*chain[-1])
            j = other(pt, chain[-1][0])
            if j is None:
                break
            used[j] = 1
            chain.append((j, ends[j][1] == pt))
            if last(*chain[-1]) == first(*chain[0]):
                break                             # the ring is closed
        while first(*chain[0]) != last(*chain[-1]):   # at the head
            pt = first(*chain[0])
            j = other(pt, chain[0][0])
            if j is None:
                break
            used[j] = 1
            chain.insert(0, (j, ends[j][0] == pt))
    return out


def join_points(lines: list[list[tuple[int, int]]]) -> list[list[tuple[int, int]]]:
    """``join_chains`` on point lists (first and last point decide); the joint point is kept once."""
    out = []
    for chain in join_chains([(ln[0], ln[-1]) for ln in lines]):
        pts: list[tuple[int, int]] = []
        for i, rev in chain:
            ln = lines[i][::-1] if rev else lines[i]
            pts.extend(ln if not pts else ln[1:])
        out.append(pts)
    return out


# ---- sea from the coastline --------------------------------------------------------------------------------------
# OpenStreetMap coastlines run with the land on the left and the water on the right. Chains of them that leave the
# box of the data are closed along the box (clockwise: the box is then on the right too), closed ones are islands
# (counter-clockwise) or enclosed water (clockwise). Anything that does not add up (a chain that ends inside the
# box, ends in the wrong order along the edge, a ring turning the wrong way) gives no sea at all: the coastline stays
# the line it was. Land is never flooded by guessing.
Pt = tuple[int, int]


def ring_area(pts: list[Pt]) -> float:
    """Signed area (m2), positive counter-clockwise (y up)."""
    return sum(pts[i][0] * pts[i + 1][1] - pts[i + 1][0] * pts[i][1] for i in range(len(pts) - 1)) / 2


def directed_chains(lines: list[list[Pt]]) -> list[list[Pt]]:
    """Lines laid end to end in their own direction only (the end of one is the start of exactly one other)."""
    n = len(lines)
    start: dict[Pt, list[int]] = {}
    end: dict[Pt, list[int]] = {}
    for i, ln in enumerate(lines):
        start.setdefault(ln[0], []).append(i)
        end.setdefault(ln[-1], []).append(i)
    nxt = [-1] * n
    has_prev = bytearray(n)
    for i, ln in enumerate(lines):
        s_, e_ = start.get(ln[-1], ()), end.get(ln[-1], ())
        if len(s_) == 1 and len(e_) == 1 and s_[0] != i and ln[0] != ln[-1]:
            nxt[i] = s_[0]
            has_prev[s_[0]] = 1
    done = bytearray(n)
    out: list[list[Pt]] = []

    def walk(i: int) -> None:
        pts: list[Pt] = []
        while i >= 0 and not done[i]:
            done[i] = 1
            pts.extend(lines[i] if not pts else lines[i][1:])
            i = nxt[i]
        out.append(pts)

    for i in range(n):
        if not has_prev[i] and not done[i]:
            walk(i)
    for i in range(n):                          # rings made only of joined lines
        if not done[i]:
            walk(i)
    return out


def clip_runs(pts: list[Pt], h: int) -> list[list[Pt]]:
    """The parts of a polyline inside the box |x|, |y| <= h (Liang-Barsky per segment); a part that enters or leaves
    ends exactly on the box edge."""
    runs: list[list[Pt]] = []
    cur: list[Pt] = []
    for k in range(len(pts) - 1):
        (x0, y0), (x1, y1) = pts[k], pts[k + 1]
        dx, dy = x1 - x0, y1 - y0
        t0, t1, e0, e1 = 0.0, 1.0, -1, -1
        ok = True
        for edge, (pp, qq) in enumerate(((-dx, x0 + h), (dx, h - x0), (-dy, y0 + h), (dy, h - y0))):
            if pp == 0:
                if qq < 0:
                    ok = False
                    break
                continue
            r = qq / pp
            if pp < 0:
                if r > t1:
                    ok = False
                    break
                if r > t0:
                    t0, e0 = r, edge
            else:
                if r < t0:
                    ok = False
                    break
                if r < t1:
                    t1, e1 = r, edge
        if not ok:
            if len(cur) >= 2:
                runs.append(cur)
            cur = []
            continue

        def at(t: float, edge: int, p: Pt) -> Pt:
            if edge < 0:
                return p                          # the segment's own end point lies inside
            x, y = round(x0 + dx * t), round(y0 + dy * t)
            return (-h if edge == 0 else h if edge == 1 else max(-h, min(h, x)),
                    -h if edge == 2 else h if edge == 3 else max(-h, min(h, y)))

        a = at(t0, e0, (x0, y0))
        b = at(t1, e1, (x1, y1))
        if cur and cur[-1] != a:
            if len(cur) >= 2:
                runs.append(cur)
            cur = []
        if not cur:
            cur = [a]
        if b != cur[-1]:
            cur.append(b)
        if e1 >= 0:                              # left the box here
            if len(cur) >= 2:
                runs.append(cur)
            cur = []
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def _edge_t(p: Pt, h: int) -> int | None:
    """Position of a point on the box edge, measured clockwise (y up) from the bottom-left corner; None when the point
    is not on the edge."""
    x, y = p
    if x == -h:
        return y + h
    if y == h:
        return 2 * h + x + h
    if x == h:
        return 4 * h + h - y
    if y == -h:
        return 6 * h + h - x
    return None


def sea_rings(lines: list[list[Pt]], h: int, max_points: int = MAX_SEA_POINTS) -> tuple[list[list[Pt]], list[list[Pt]]]:
    """(sea rings, island rings) from coastline ways (point lists in metres, the land on the left of each) inside the
    box |x|, |y| <= h. Empty when the coastline does not close properly."""
    if sum(len(ln) for ln in lines) > max_points:
        return [], []
    sea: list[list[Pt]] = []
    isle: list[list[Pt]] = []
    runs: list[list[Pt]] = []
    for ch in directed_chains(lines):
        if len(ch) < 2 or (ch[0] == ch[-1] and len(ch) < 4):
            continue                              # nothing, or a way that goes out and back: no area
        xs, ys = [p[0] for p in ch], [p[1] for p in ch]
        if min(xs) > h or max(xs) < -h or min(ys) > h or max(ys) < -h:
            continue                              # outside the box
        closed = ch[0] == ch[-1] and len(ch) >= 4
        inside = min(xs) >= -h and max(xs) <= h and min(ys) >= -h and max(ys) <= h
        if closed and inside:
            (isle if ring_area(ch) > 0 else sea).append(ch)
            continue
        rs = clip_runs(ch, h)
        if closed and len(rs) >= 2 and rs[0][0] == ch[0] and rs[-1][-1] == ch[-1] and _edge_t(ch[0], h) is None:
            rs = [rs[-1] + rs[0][1:]] + rs[1:-1]      # the ring's start lay inside the box: its two ends are one run
        runs.extend(rs)
    if runs:
        ev: list[tuple[int, int, int]] = []
        for i, r in enumerate(runs):
            a, b = _edge_t(r[0], h), _edge_t(r[-1], h)
            if a is None or b is None:
                return [], []                     # a coastline that stops inside the box: a gap in the data
            ev.append((a, 0, i))                  # the run starts here (the water comes in)
            ev.append((b, 1, i))                  # ... and ends here
        # along the edge the water alternates: a run ends, the edge is water until the next run starts
        ev.sort(key=lambda e: (e[0], -e[1]))
        kinds = [e[1] for e in ev]
        if len(set(e[0] for e in ev)) != len(ev) or any(kinds[i] == kinds[(i + 1) % len(kinds)] for i in range(len(kinds))):
            return [], []
        nxt = {}
        for j, (t, kind, i) in enumerate(ev):
            if kind == 1:
                nxt[i] = (ev[(j + 1) % len(ev)][2], t, ev[(j + 1) % len(ev)][0])
        corners = ((2 * h, (-h, h)), (4 * h, (h, h)), (6 * h, (h, -h)), (8 * h, (-h, -h)))
        seen: set[int] = set()
        for i0 in range(len(runs)):
            if i0 in seen:
                continue
            ring: list[Pt] = []
            i = i0
            while i not in seen:
                seen.add(i)
                j, t_end, t_start = nxt[i]
                ring.extend(runs[i])
                d = (t_start - t_end) % (8 * h)
                if d == 0 and len(runs) > 1:
                    d = 8 * h
                for ct, cp in corners:               # the corners between the run's end and the next start
                    if 0 < (ct - t_end) % (8 * h) < d:
                        ring.append(cp)
                i = j
            ring.append(ring[0])
            if ring_area(ring) >= 0 or -ring_area(ring) > 4.0 * h * h * 1.0001:
                return [], []                     # not clockwise, or larger than the box: not trusted
            sea.append(ring)
    return sea, isle


def _subdivide(pts: list[tuple[int, int]], step: int) -> list[tuple[int, int]]:
    """No segment longer than ``step`` (so a chunk filed under its first point's cell reaches at most half a cell
    beyond it)."""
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


def coast_half(frame: Proj, f: float, radius_km: float = 0.0) -> int:
    """Half width (m) of the square inside the box the coastline was downloaded for (``bbox`` is a latitude/longitude
    box, a little narrower in the north), SEA_FRAC of it."""
    s, w, n, e = bbox(frame.inv(0.0, 0.0), radius_km or reach("coast") * f)
    la, lo = frame.inv(0.0, 0.0)
    xs = [abs(frame.fwd(y, lon)[0]) for y in (s, la, n) for lon in (w, e)]
    ys = [abs(frame.fwd(y, lon)[1]) for lon in (w, lo, e) for y in (s, n)]
    return int(min(min(xs), min(ys)) * 1000 * SEA_FRAC)


class Builder:
    """Collects polylines (projected to metres around ``frame``'s centre, kept as flat int arrays: 8 bytes a point)
    and places, then writes the file."""

    def __init__(self, frame: Proj, sea_half: int | None = None) -> None:
        self.frame = frame
        self.sea_half = sea_half if sea_half is not None else coast_half(frame, 1.0)
        self.layers: dict[str, list[array.array]] = {k: [] for k in LAYERS}
        self.places: list[list[Any]] = []
        self.points = 0
        self._seen: set[tuple[str, int, int]] = set()
        self.ids: set = set()             # elements taken so far (tiles overlap at their edges)

    def add_features(self, feats: Iterable[Feature]) -> None:
        fwd = self.frame.fwd
        for layer, lines in feats:
            if layer not in self.layers:
                continue
            proj: list[list[tuple[int, int]]] = []
            for ln in lines:
                pts: list[tuple[int, int]] = []
                for la, lo in ln:
                    e, n = fwd(la, lo)
                    p = (round(e * 1000), round(n * 1000))
                    if not pts or pts[-1] != p:
                        pts.append(p)
                if len(pts) >= 2:
                    proj.append(pts)
            if layer in AREA_LAYERS and len(proj) > 1:
                # the rings of one area (a relation's member ways) are closed within the feature: two lakes that share a
                # way would leave four ends in one point and neither would close if joined across the whole layer
                proj = [r for r in join_points(proj) if len(r) >= 4 and r[0] == r[-1]]
            for pts in proj:
                pts = dp(pts, TOLS[0])
                if len(pts) >= 2:
                    self.layers[layer].append(array.array("i", itertools.chain.from_iterable(pts)))
                    self.points += len(pts)

    def dump(self, done: set[str]) -> bytes:
        """The collected parts and the finished tile ids, for a resumable build (``OsmArea`` writes it as ``.partial``)."""
        flat = [a for layer in LAYERS for a in self.layers[layer]]
        head = {"v": FORMAT, "frame": [self.sea_half], "done": sorted(done), "places": self.places, "points": self.points,
                "seen": [list(k) for k in self._seen], "ids": [list(k) for k in self.ids],
                "counts": {layer: [len(a) for a in self.layers[layer]] for layer in LAYERS}}
        hb = zlib.compress(json.dumps(head, separators=(",", ":")).encode(), 1)
        body = zlib.compress(b"".join(_tobytes(a) for a in flat), 1)
        return PARTIAL_MAGIC + struct.pack("<I", len(hb)) + hb + body

    @classmethod
    def load(cls, frame: Proj, raw: bytes) -> tuple["Builder", set[str]]:
        if raw[:len(PARTIAL_MAGIC)] != PARTIAL_MAGIC:
            raise ValueError("not a partial build")
        o = len(PARTIAL_MAGIC)
        (n,) = struct.unpack_from("<I", raw, o)
        head = json.loads(zlib.decompress(raw[o + 4:o + 4 + n]))
        if head.get("v") != FORMAT:
            raise ValueError("partial build of another format")
        body = zlib.decompress(raw[o + 4 + n:])
        b = cls(frame, int(head["frame"][0]))
        pos = 0
        for layer in LAYERS:
            for cnt in head["counts"].get(layer, ()):
                a = array.array("i")
                a.frombytes(body[pos:pos + cnt * 4])
                if sys.byteorder == "big":
                    a.byteswap()
                pos += cnt * 4
                if len(a) != cnt:
                    raise ValueError("partial build is cut short")
                b.layers[layer].append(a)
        b.places = head["places"]
        b.points = int(head["points"])
        b._seen = {tuple(k) for k in head["seen"]}
        b.ids = {tuple(k) for k in head["ids"]}
        return b, set(head["done"])

    def add_places(self, places: Iterable[Place]) -> None:
        for kind, name, la, lo in places:
            e, n = self.frame.fwd(la, lo)
            key = (name, round(e / 200), round(n / 200))
            if key not in self._seen:
                self._seen.add(key)
                self.places.append([kind, name, round(e * 1000), round(n * 1000)])

    def _sea(self) -> None:
        """Sea and island rings from the coastline (see ``sea_rings``), filed as the layers ``sea`` and ``isle``."""
        lines = [list(zip(f[0::2], f[1::2])) for f in self.layers["coast"]]
        sea, isle = sea_rings(lines, self.sea_half)
        for layer, rings in (("sea", sea), ("isle", isle)):
            for r in rings:
                self.layers[layer].append(array.array("i", itertools.chain.from_iterable(r)))

    def finish(self) -> bytes:
        blocks: dict[str, array.array] = {}
        self._sea()
        for layer, lines in self.layers.items():
            # ways are joined end to end first: the size cuts of the finer levels apply to the road, not to its fragments
            chains = join_chains([((f[0], f[1]), (f[-2], f[-1])) for f in lines])
            area = layer in AREA_LAYERS
            for chain in chains:
                cur: list[tuple[int, int]] = []
                for i, rev in chain:
                    flat = lines[i]
                    pts = list(zip(flat[0::2], flat[1::2]))
                    if rev:
                        pts.reverse()
                    cur.extend(pts if not cur else pts[1:])
                if area and (len(cur) < 4 or cur[0] != cur[-1]):
                    continue                      # an area is a closed ring; open pieces are never drawn as lines
                for lod, tol in enumerate(TOLS):
                    if lod:
                        cur = dp(cur, tol)
                        xs, ys = [p[0] for p in cur], [p[1] for p in cur]
                        if len(cur) < 2 or max(max(xs) - min(xs), max(ys) - min(ys)) < 2 * tol:
                            break                 # too small for this level (and the coarser ones)
                    if area:
                        if len(cur) < 4:
                            break
                        self._file_ring(blocks, layer, lod, cur)
                    else:
                        self._file(blocks, layer, lod, cur)
        body = bytearray()
        index: dict[str, list[int]] = {}
        for key in sorted(blocks):
            z = zlib.compress(_tobytes(blocks[key]), 6)
            index[key] = [len(body), len(z)]
            body += z
        meta = {"v": FORMAT, "built": time.time(), "tols": TOLS, "cells": CELLS, "index": index, "places": self.places,
                "sea": self.sea_half if self.layers["sea"] else 0}      # "sea": the half width of the box the sea is closed in
        head = zlib.compress(json.dumps(meta, separators=(",", ":")).encode())
        return MAGIC + struct.pack("<I", len(head)) + head + bytes(body)

    @staticmethod
    def _file_ring(blocks: dict[str, array.array], layer: str, lod: int, pts: list[tuple[int, int]]) -> None:
        """An area is filed whole (a ring cut at cell edges cannot be filled): in the cell of its first point when it is
        no larger than a cell, else in the ``<layer>+`` block that every view reads."""
        c = CELLS[lod]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if max(max(xs) - min(xs), max(ys) - min(ys)) <= c:
            key = f"{layer}:{lod}:{pts[0][0] // c}:{pts[0][1] // c}"
        else:
            key = f"{layer}+:{lod}:0:0"
        _put(blocks.setdefault(key, array.array("i")), pts)

    def _file(self, blocks: dict[str, array.array], layer: str, lod: int, pts: list[tuple[int, int]]) -> None:
        c = CELLS[lod]
        pts = _subdivide(pts, c // 2)
        chunk = [pts[0]]
        cell = (pts[0][0] // c, pts[0][1] // c)
        for p in pts[1:]:
            q = (p[0] // c, p[1] // c)
            chunk.append(p)
            if q != cell:
                self._emit(blocks, layer, lod, cell, chunk)
                chunk, cell = [p], q
        self._emit(blocks, layer, lod, cell, chunk)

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
        self.cells = tuple(int(c) for c in head["cells"])
        self.places: list[tuple[str, str, int, int]] = [tuple(p) for p in head["places"]]   # type: ignore[misc]
        self.sea_half = int(head.get("sea", 0))   # the sea is filled up to |x|, |y| <= this (m); 0: no sea in the file
        self.index: dict[tuple[str, int], dict[tuple[int, int], tuple[int, int]]] = {}
        for key, (off, ln) in head["index"].items():
            layer, lod, cx, cy = key.split(":")
            self.index.setdefault((layer, int(lod)), {})[(int(cx), int(cy))] = (off, ln)
        self._cache: dict[tuple, list[tuple[list[int], list[int]]]] = {}
        self._lock = threading.Lock()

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
        with self._lock:                  # displays render in a thread pool
            if len(self._cache) > 1500:
                self._cache.clear()
            self._cache[key] = out
        return out

    def lines(self, layer: str, lod: int, x0: float, y0: float, x1: float, y1: float):
        """Polylines (xs, ys in metres) of the cells whose chunks can reach into the box (a chunk lies in its cell
        plus at most half a cell around it)."""
        c = self.cells[lod]
        cells = self.index.get((layer, lod))
        if not cells:
            return
        h = c / 2
        for cx in range(int((x0 - h) // c), int((x1 + h) // c) + 1):
            for cy in range(int((y0 - h) // c), int((y1 + h) // c) + 1):
                if (cx, cy) in cells:
                    yield from self.block(layer, lod, cx, cy)


def _rings(store: "OsmStore", layer: str, lod: int, x0: float, y0: float, x1: float, y1: float):
    """Closed rings (xs, ys in metres) of an area layer that may reach into the box."""
    c = store.cells[lod]
    cells = store.index.get((layer, lod))
    if cells:
        for cx in range(int(x0 // c) - 1, int(x1 // c) + 2):
            for cy in range(int(y0 // c) - 1, int(y1 // c) + 2):
                if (cx, cy) in cells:
                    yield from store.block(layer, lod, cx, cy)
    if (layer + "+", lod) in store.index:
        yield from store.block(layer + "+", lod, 0, 0)


# ---- the area: download or read a file, build in a background thread, refresh -------------------------------------------
_NET = threading.Lock()                  # one Overpass request at a time in the whole process
_sleep = time.sleep


class _TooBig(Exception):
    """The server could not answer this tile in time or memory: ask for it in four parts."""


def _round_centre(home: tuple[float, float]) -> tuple[float, float]:
    return round(round(home[0] / 0.05) * 0.05, 2), round(round(home[1] / 0.05) * 0.05, 2)


def bbox(centre: tuple[float, float], radius_km: float) -> tuple[float, float, float, float]:
    r = min(radius_km, MAX_AREA_KM)
    dlat = r / KM_DEG
    dlon = min(180.0, r / (KM_DEG * max(0.05, math.cos(math.radians(centre[0])))))
    return (max(-90.0, centre[0] - dlat), max(-180.0, centre[1] - dlon),
            min(90.0, centre[0] + dlat), min(180.0, centre[1] + dlon))


Box = tuple[float, float, float, float]


def _inter(a: Box, b: Box) -> Box | None:
    s, w, n, e = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (s, w, n, e) if s < n and w < e else None


def _split(b: Box, n: int) -> list[Box]:
    s, w, no, e = b
    dl, dw = (no - s) / n, (e - w) / n
    return [(s + i * dl, w + j * dw, s + (i + 1) * dl, w + (j + 1) * dw) for i in range(n) for j in range(n)]


def _query(stmts: list[tuple[str, Box]], tile: Box) -> str | None:
    """One bounded query. Relations are asked for in a block of their own: ``out tags geom`` leaves a relation without
    its members (a multipolygon lake came back empty), they need ``out body geom``."""
    ways, rels = [], []
    for st, sb in stmts:
        x = _inter(sb, tile)
        if x:
            (rels if st.startswith("rel") else ways).append(f"  {st}({x[0]:.4f},{x[1]:.4f},{x[2]:.4f},{x[3]:.4f});")
    if not ways and not rels:
        return None
    head = f"[out:json][timeout:{QUERY_TIMEOUT_S}][maxsize:{READ_LIMIT}];\n"
    out = ""
    if ways:
        out += "(\n" + "\n".join(ways) + "\n);\nout tags geom qt;"
    if rels:
        out += ("\n" if out else "") + "(\n" + "\n".join(rels) + "\n);\nout body geom qt;"
    return head + out


def plan(centre: tuple[float, float], detail: str) -> list[tuple[str, list[tuple[str, Box]], Box]]:
    """The download: (tile id, statements with their own boxes, tile box) per bounded query. Each statement's radius
    is its layer's reach (times ``map_detail``, at most MAX_AREA_KM); a group's area is cut into n x n tiles."""
    f = DETAIL.get(detail, 1.0)
    out = []
    for name, grid, stmts in GROUPS:
        sts = [(st, bbox(centre, reach(layer) * f)) for st, layer in stmts]
        whole = (min(b[0] for _, b in sts), min(b[1] for _, b in sts), max(b[2] for _, b in sts),
                 max(b[3] for _, b in sts))
        for i, tile in enumerate(_split(whole, grid)):
            if _query(sts, tile):
                out.append((f"{name}.{i}", sts, tile))
    return out


def marine_plan(centre: tuple[float, float], radius_km: float) -> list[tuple[str, list[tuple[str, Box]], Box]]:
    """The download of the ships chart: coast and water to ``radius_km``, harbour structures and names near it."""
    near, mid = bbox(centre, min(radius_km, 20.0)), bbox(centre, min(radius_km, 40.0))
    all_ = bbox(centre, radius_km)
    water = [('way["natural"="coastline"]', all_), ('way["natural"="water"]', mid), ('way["waterway"="riverbank"]', mid),
             ('way["landuse"="reservoir"]', mid), ('way["waterway"~"^(river|canal)$"]', mid),
             ('rel["natural"="water"]', mid)]
    harbour = [('way["man_made"~"^(pier|breakwater|groyne|quay)$"]', near), ('way["waterway"="dock"]', near),
               ('way["leisure"="marina"]', near), ('way["route"="ferry"]', mid),
               ('node["place"~"^(city|town|village|suburb)$"]', all_), ('node["seamark:type"="harbour"]', near),
               ('node["harbour"="yes"]', near), ('node["leisure"="marina"]["name"]', near)]
    out = []
    for name, grid, sts in (("sea", 1 if radius_km <= 40 else 2, water), ("port", 1, harbour)):
        whole = (min(b[0] for _, b in sts), min(b[1] for _, b in sts), max(b[2] for _, b in sts),
                 max(b[3] for _, b in sts))
        out += [(f"{name}.{i}", sts, tile) for i, tile in enumerate(_split(whole, grid)) if _query(sts, tile)]
    return out


def queries(centre: tuple[float, float], detail: str) -> list[tuple[str, str]]:
    """The bounded Overpass queries of a download (tile id, query text)."""
    return [(tid, q) for tid, sts, tile in plan(centre, detail) if (q := _query(sts, tile))]


class OsmArea:
    def __init__(self, centre: tuple[float, float], *, url: str | None, detail: str, file: str | None,
                 cache_dir: str | None, refresh_days: float, marine: float = 0.0) -> None:
        self.marine = float(marine)       # > 0: the ships chart's layers to this radius (``marine_plan``)
        self.centre, self.url, self.detail, self.file = centre, url or DEFAULT_OVERPASS, detail, file
        self.urls: tuple[str, ...] = (url,) if url else OVERPASS_MIRRORS
        self._ui = 0                      # the instance that answered last: asked first next time
        self.cache_dir, self.refresh_s = cache_dir, max(1.0, float(refresh_days)) * 86400
        self.frame = Proj(*centre)
        self.store: OsmStore | None = None
        self.state = "idle"               # idle | building | ready | failed
        self.failed_at = 0.0
        self.fails = 0                    # builds failed in a row (the wait before the next one doubles)
        self.requests = 0                 # Overpass requests made (tests, metrics)
        self.thread: threading.Thread | None = None
        self._partial: tuple[Builder, set[str]] | None = None   # a failed build resumes at the tile it stopped at
        self.path = Path(cache_dir) / f"{self.key()}.bin" if cache_dir else None
        self.partial_path = self.path.with_suffix(".partial") if self.path else None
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
        raw = f"v{FORMAT}|{self.centre[0]:.2f},{self.centre[1]:.2f}|{src}|{self.detail}|{st}"
        if self.marine:
            raw += f"|marine{self.marine:g}"
        return hashlib.sha256(raw.encode()).hexdigest()[:20]

    @property
    def ready(self) -> bool:
        return self.store is not None

    def _load_cache(self) -> None:
        if self.path is not None and self.path.exists():
            try:
                self.store = OsmStore(self.path.read_bytes())
                self.state = "ready"
                os.utime(self.path)        # in use (old unused files are removed after a build)
            except (OSError, ValueError, KeyError, zlib.error):
                self.store = None

    def retry_wait(self) -> float:
        return min(RETRY_MAX_S, RETRY_S * 2 ** max(0, self.fails - 1))

    def poll(self, now: float | None = None) -> None:
        """Called whenever the map is wanted (cheap): starts the first build, a refresh after ``map_refresh_days``, or a
        retry after a failure (15 min, doubling up to 6 h). Zooming and panning never ask the server anything."""
        now = time.time() if now is None else now
        if self.state == "building":
            return
        if self.fails and now - self.failed_at <= self.retry_wait():
            return
        if self.store is None or (not self.file and now - self.store.built > self.refresh_s):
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
                    self._prune()
                except OSError:
                    pass
            self.store, self.state, self.fails, self._partial = store, "ready", 0, None
            self._drop_partial()
            log.info("detailed map ready (%d kB)", len(raw) // 1024)
        except Exception as e:      # noqa: BLE001
            self.failed_at = time.time()
            self.fails += 1
            self.state = "ready" if self.store is not None else "failed"
            log.warning("detailed map could not be built (%s: %s); %s; next try in %d min", type(e).__name__, str(e)[:120],
                        "the old extract stays" if self.store is not None else "the vector map is used",
                        self.retry_wait() // 60)

    def _prune(self) -> None:
        """Cache files no page has used for two refresh periods (an old area or detail) are removed."""
        if self.path is None:
            return
        limit = time.time() - 2 * self.refresh_s
        for p in itertools.chain(self.path.parent.glob("*.partial"), self.path.parent.glob("*.ptmp")):
            try:
                if p != self.partial_path and p.stat().st_mtime < time.time() - PARTIAL_MAX_AGE_S:
                    p.unlink()              # a build nobody resumed
            except OSError:
                pass
        for p in self.path.parent.glob("*.bin"):
            try:
                if p == self.path:
                    continue
                with open(p, "rb") as fh:
                    old_format = fh.read(len(MAGIC)) != MAGIC      # an older file format is never read again
                if old_format or p.stat().st_mtime < limit:
                    p.unlink()
            except OSError:
                pass

    def _drop_partial(self) -> None:
        if self.partial_path is not None:
            try:
                self.partial_path.unlink()
            except OSError:
                pass

    def _checkpoint(self, b: Builder, done: set[str]) -> None:
        """Written after each tile, so a restart resumes instead of starting at tile 0 (best effort)."""
        if self.partial_path is None:
            return
        try:
            self.partial_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.partial_path.with_suffix(".ptmp")
            tmp.write_bytes(b.dump(done))
            os.replace(tmp, self.partial_path)
        except OSError:
            pass

    def _resume(self) -> tuple[Builder, set[str]] | None:
        if self.partial_path is None:
            return None
        try:
            if time.time() - self.partial_path.stat().st_mtime > PARTIAL_MAX_AGE_S:
                self._drop_partial()
                return None
            return Builder.load(self.frame, self.partial_path.read_bytes())
        except (OSError, ValueError, KeyError, TypeError, zlib.error, struct.error):
            self._drop_partial()
            return None

    def build(self) -> bytes:
        half = coast_half(self.frame, DETAIL.get(self.detail, 1.0), self.marine)
        if self.file:
            b = Builder(self.frame, half)
            feats, places = parse_osm(Path(self.file).read_bytes(), marine=bool(self.marine))
            b.add_features(feats)
            b.add_places(places)
            return b.finish()
        tiles = marine_plan(self.centre, self.marine) if self.marine else plan(self.centre, self.detail)
        if self._partial is None:
            self._partial = self._resume() or (Builder(self.frame, half), set())
            if self._partial[1]:
                log.info("detailed map: resuming an interrupted build (%d/%d tiles done)",
                         sum(tid in self._partial[1] for tid, _, _ in tiles), len(tiles))
        b, done = self._partial
        first = True
        for n, (tid, sts, tile) in enumerate(tiles, 1):
            if tid in done:
                continue                    # done before (a resumed build): no progress line for it
            first = self._tile(b, done, tid, sts, tile, 0, first)
            if n % PROGRESS_EVERY == 0 and n < len(tiles):
                log.info("detailed map: tile %d/%d", n, len(tiles))
        return b.finish()

    def _tile(self, b: Builder, done: set[str], tid: str, sts, tile: Box, depth: int, first: bool) -> bool:
        if tid in done:
            return first
        q = _query(sts, tile)
        if q is None:
            done.add(tid)
            return first
        if not first:
            _sleep(REQUEST_GAP_S)
        try:
            data = self.fetch(q)
        except _TooBig:
            if depth >= MAX_SPLIT:
                raise
            for i, sub in enumerate(_split(tile, 2)):
                self._tile(b, done, f"{tid}.{i}", sts, sub, depth + 1, False)
            done.add(tid)
            self._checkpoint(b, done)
            return False
        feats, places = parse_osm(data, b.ids, bool(self.marine))
        del data
        b.add_features(feats)
        b.add_places(places)
        done.add(tid)
        self._checkpoint(b, done)
        return False

    def fetch(self, query: str) -> bytes:
        """POST one query. A busy or unreachable instance hands over to the next public mirror at once; when every
        instance failed, the round is retried after BACKOFF_S (or a server's Retry-After). Other HTTP errors (a 400:
        the query is wrong) are not retried."""
        import urllib.error
        import urllib.request
        body = urlencode({"data": query}).encode()
        last: Exception | None = None
        wait = 0.0
        n = len(self.urls)
        for attempt in range(len(BACKOFF_S) + 1):
            if attempt:
                _sleep(max(wait, BACKOFF_S[attempt - 1]))
            wait = 0.0
            for j in range(n):
                i = (self._ui + j) % n
                req = urllib.request.Request(self.urls[i], data=body, method="POST",
                                             headers={"User-Agent": user_agent(), "Accept": "application/json",
                                                      "Accept-Encoding": "gzip"})
                try:
                    with _NET:
                        self.requests += 1
                        with urllib.request.urlopen(req, timeout=QUERY_TIMEOUT_S + 30) as r:
                            data = r.read(READ_LIMIT)
                            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                                data = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data, READ_LIMIT)
                    if data[:64].lstrip()[:1] != b"{":
                        # [out:json] asked: an HTML/XML page with 200 is an instance's error page (a broken mirror
                        # answers "runtime error: open64 ... osm3s_osm_base"); taking it as "nothing here" left
                        # whole layers out of the map
                        raise OSError("overpass answered without JSON")
                    tail = data[-1000:]
                    if b'"remark"' in tail:
                        if any(w in tail for w in (b"timed out", b"out of memory", b"exceeded")):
                            raise _TooBig()
                        if b"error" in tail:
                            raise OSError("overpass remark")   # another runtime error answered with 200: next instance
                    self._ui = i
                    return data
                except urllib.error.HTTPError as e:
                    last = e
                    if e.code not in (429, 500, 502, 503, 504):
                        raise
                    ra = (e.headers.get("Retry-After") or "").strip() if e.headers else ""
                    if ra.isdigit():
                        wait = max(wait, min(RETRY_AFTER_MAX_S, float(ra)))
                except _TooBig:
                    raise
                except Exception as e:      # noqa: BLE001
                    last = e
        raise last or OSError("fetch failed")


_AREAS: dict[tuple, OsmArea] = {}
_LOCK = threading.Lock()


def area_for(home: tuple[float, float], *, url: str | None = None, detail: str = "normal", file: str | None = None,
             cache_dir: str | None = None, refresh_days: float = 30, marine: float = 0.0) -> OsmArea:
    """The (shared) area object for a receiver position; starts or refreshes its build in the background."""
    centre = _round_centre(home)
    k = (centre, url, detail, file, cache_dir) + ((marine,) if marine else ())
    with _LOCK:
        a = _AREAS.get(k)
        if a is None:
            if len(_AREAS) > 8:
                _AREAS.pop(next(iter(_AREAS)))
            a = _AREAS[k] = OsmArea(centre, url=url, detail=detail, file=file, cache_dir=cache_dir,
                                    refresh_days=refresh_days, marine=marine)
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


def assemble(chunks) -> list[tuple[list[int], list[int]]]:
    """Chunks of a layer (cut at cell edges) laid end to end again, so the size cuts see the whole road."""
    chunks = list(chunks)
    out: list[tuple[list[int], list[int]]] = []
    chains = join_chains([((xs[0], ys[0]), (xs[-1], ys[-1])) for xs, ys in chunks])
    for chain in chains:
        if len(chain) == 1:
            out.append(chunks[chain[0][0]])
            continue
        gx: list[int] = []
        gy: list[int] = []
        for i, rev in chain:
            xs, ys = chunks[i]
            if rev:
                xs, ys = xs[::-1], ys[::-1]
            gx.extend(xs if not gx else xs[1:])
            gy.extend(ys if not gy else ys[1:])
        out.append((gx, gy))
    return out


def keep_shape(layer: str, xs: list[int], ys: list[int], mpx: float, ends, q: float) -> bool:
    """The size cuts (pixels at the zoom drawn): what is too small to read is not drawn at all."""
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    ext = max(w, h) / mpx
    closed = xs[0] == xs[-1] and ys[0] == ys[-1] and len(xs) >= 4
    if layer in AREA_LAYERS:
        if not closed or ext < MIN_RING_PX:
            return False
        if layer == "water":
            if w * h < MIN_WATER_AREA_PX * mpx * mpx:
                return False                          # a ring never covers more than its box: no need to measure it
            area = abs(sum(xs[i] * ys[i + 1] - xs[i + 1] * ys[i] for i in range(len(xs) - 1))) / 2 / (mpx * mpx)
            per = sum(math.hypot(xs[i + 1] - xs[i], ys[i + 1] - ys[i]) for i in range(len(xs) - 1)) / mpx
            return area >= MIN_WATER_AREA_PX and 2 * area / max(per, 1e-9) >= MIN_WATER_THICK_PX
        return True
    if closed and ext < MIN_RING_PX:
        return False
    if layer == "runway":
        return ext >= MIN_RUNWAY_PX
    if ext < MIN_LINE_PX and not closed and layer not in ISOLATED_EXEMPT:
        a = ends[(round(xs[0] / q), round(ys[0] / q))]
        b = ends[(round(xs[-1] / q), round(ys[-1] / q))]
        if a == 1 and b == 1:
            return False                              # touches nothing: a speck
    return True


def render_detailed(area: OsmArea, S, cx: int, cy: int, R: int, proj: Proj, range_km: float, *,
                    brightness: float = 0.7, labels: bool = True, label_font=None, airports_on: bool = True,
                    k: float = 1.0, rect: bool = False):
    """The detailed map as an ``L`` picture (S x S or (w, h), ramp indices, 0 outside the range circle; with ``rect``
    the whole picture: a square scope).

    The lines and fills are drawn at ``SUPERSAMPLE`` times the size and averaged down (smooth lines, no stair steps;
    the levels in between are ramp levels, so the 256-colour palette is unchanged). This is the static layer: it is
    drawn once per view, never per frame. Text is drawn afterwards at the real size."""
    from PIL import Image, ImageChops, ImageDraw

    from ttywall.render.gfx.map import RANGE_LABELS, _clip_circle, _lv, reach_of, size_of, world
    store = area.store
    assert store is not None
    W, H = size_of(S)
    reach = reach_of(S, R, range_km, rect)
    ss = SUPERSAMPLE if W * H * SUPERSAMPLE ** 2 <= MAX_SS_PIXELS else 1
    lines_im = Image.new("L", (W * ss, H * ss), 0)          # lines, built-up areas
    fill_im = Image.new("L", (W * ss, H * ss), 0)           # sea and lakes (with their islands)
    d = ImageDraw.Draw(lines_im)
    df = ImageDraw.Draw(fill_im)
    s = R / (range_km * 1000.0)                     # pixels per metre
    oe, on = (v * 1000.0 for v in area.frame.fwd(proj.lat0, proj.lon0))    # the view's centre in the area frame
    half = reach * 1000.0 * 1.05
    box = (oe - half, on - half, oe + half, on + half)
    f = DETAIL.get(area.detail, 1.0)
    lod = lod_for(range_km, R)
    lv = lambda v: max(1, min(235, round(v * brightness)))          # noqa: E731
    wpx = lambda w: max(1, round(w * ss))                           # noqa: E731  (a width of w pixels, drawn big)

    def to_big(pts):
        return [(x * ss, y * ss) for x, y in pts]
    # borders of the bundled data (OpenStreetMap extracts here hold none), under everything
    for layer, lvl in (("admin1", 80), ("border", 130)):
        for pts in world().lines(layer, proj, reach):
            d.line(to_big([(cx + e / range_km * R, cy - n / range_km * R) for e, n in pts]), fill=lv(lvl), width=wpx(1))
    mpx = 1.0 / s                                   # metres per pixel
    q = max(1.0, 1.5 * mpx)
    shapes: dict[str, list[tuple[list[int], list[int]]]] = {}
    ends: collections.Counter = collections.Counter()
    sea_fits = 0 < store.sea_half and all(abs(v) <= store.sea_half for v in box)
    for layer in DRAW_ORDER:
        if range_km > LAYERS[layer][0] * f:
            continue
        if layer in ("sea", "isle") and not sea_fits:
            continue                                # the fill would end at the edge of its box inside the picture
        if layer in AREA_LAYERS:
            shapes[layer] = list(_rings(store, layer, lod, *box))
            continue
        shapes[layer] = assemble(store.lines(layer, lod, *box))
        if layer not in ISOLATED_EXEMPT:
            for xs, ys in shapes[layer]:
                ends[(round(xs[0] / q), round(ys[0] / q))] += 1
                ends[(round(xs[-1] / q), round(ys[-1] / q))] += 1

    def poly(draw, xs, ys, fill):
        draw.polygon(_flat(xs, ys, oe, on, cx * ss, cy * ss, s * ss), fill=fill)
    # fills: the sea and its islands, biggest first (an island in a lake in an island paints right), then the lakes
    # with their own islands (``hole`` paints the background back)
    seas = []
    for layer in ("sea", "isle"):
        for xs, ys in shapes.get(layer, ()):
            if len(xs) >= 4 and keep_shape(layer, xs, ys, mpx, ends, q):
                seas.append((abs(ring_area(list(zip(xs, ys)))), layer, xs, ys))
    seas.sort(key=lambda t: -t[0])
    for _, layer, xs, ys in seas:
        poly(df, xs, ys, lv(LAYERS["sea"][1]) if layer == "sea" else 0)
    for layer in ("water", "hole"):
        for xs, ys in shapes.get(layer, ()):
            if len(xs) >= 4 and keep_shape(layer, xs, ys, mpx, ends, q):
                poly(df, xs, ys, lv(LAYERS["water"][1]) if layer == "water" else 0)
    for layer in DRAW_ORDER:
        reach_l, level, width = LAYERS[layer]
        if layer in ("water", "sea", "isle", "hole"):
            continue
        if layer not in shapes:
            ne = NE_BEYOND.get(layer)     # beyond the downloaded area: the bundled line, same brightness
            if ne:
                for pts in world().lines(ne, proj, reach_l):
                    d.line(to_big([(cx + e / range_km * R, cy - n / range_km * R) for e, n in pts]),
                           fill=lv(NE_LEVEL.get(layer, level)), width=wpx(WIDTHS.get(layer, 1)))
            continue
        fill = lv(level)
        w = WIDTHS.get(layer, width)
        if layer == "runway" and range_km <= 30:
            w = 3
        for xs, ys in shapes[layer]:
            if len(xs) < 2:
                continue
            if not keep_shape(layer, xs, ys, mpx, ends, q):
                continue
            if layer in AREA_LAYERS:                        # built: a fill, never an outline
                poly(d, xs, ys, fill)
                continue
            big = _flat(xs, ys, oe, on, cx * ss, cy * ss, s * ss)
            if layer == "rail":
                for seg in _dashes(big, 7 * k * ss, 4 * k * ss):
                    d.line(seg, fill=fill, width=wpx(1))
            else:
                d.line(big, fill=fill, width=wpx(w), joint="curve")
    # the airports of the bundled data: runway strokes beyond the extract's own runways
    marks: list[tuple[float, float, str]] = []
    if airports_on:
        from ttywall.render.gfx.map import RANGE_AIRPORTS
        for code, e, n, size, segs in airports_near(proj, reach):
            if range_km > RANGE_AIRPORTS[size]:
                continue
            x, y = cx + e / range_km * R, cy - n / range_km * R
            osm_runways = range_km <= LAYERS["runway"][0] * f
            if not osm_runways:
                drawn = False
                for e1, n1, e2, n2 in segs:
                    a = (cx + e1 / range_km * R, cy - n1 / range_km * R)
                    b = (cx + e2 / range_km * R, cy - n2 / range_km * R)
                    if math.hypot(a[0] - b[0], a[1] - b[1]) >= 3:
                        d.line(to_big((a, b)), fill=_lv("runway", brightness), width=wpx(1))
                        drawn = True
                if not drawn:
                    d.line(to_big(((x - 3, y), (x + 3, y))), fill=_lv("airport", brightness), width=wpx(1))
                    d.line(to_big(((x, y - 3), (x, y + 3))), fill=_lv("airport", brightness), width=wpx(1))
            if label_font is not None and range_km <= RANGE_LABELS[size]:
                marks.append((x + 6 * k, y + 4 * k, code))
    im = ImageChops.lighter(lines_im, fill_im)
    del lines_im, fill_im, d, df
    if ss > 1:
        im = im.reduce(ss)
    d = ImageDraw.Draw(im)
    for x, y, code in marks:
        d.text((x, y), code, font=label_font, fill=_lv("label", brightness))
    if labels and label_font is not None:
        _place_labels(d, store, label_font, box, oe, on, cx, cy, R, s, range_km, f, lv, k, (W, H) if rect else None)
    return im if rect else _clip_circle(im, cx, cy, R)


def _place_labels(d, store: OsmStore, font, box, oe: float, on: float, cx: int, cy: int, R: int, s: float,
                  range_km: float, f: float, lv, k: float, fill_size: tuple[int, int] | None = None) -> None:
    cand = [p for p in store.places if range_km <= PLACE_REACH.get(p[0], 0) * f
            and box[0] <= p[2] <= box[2] and box[1] <= p[3] <= box[3]]
    cand.sort(key=lambda p: PLACE_RANK[p[0]])
    taken: list[tuple[float, float, float, float]] = []
    for kind, name, e, n in cand[:400]:
        if len(taken) >= MAX_LABELS:
            break
        x, y = cx + (e - oe) * s, cy - (n - on) * s
        if fill_size is not None:
            if not (6 <= x <= fill_size[0] - 6 and 6 <= y <= fill_size[1] - 6):
                continue
        elif (x - cx) ** 2 + (y - cy) ** 2 > (R - 6) ** 2:
            continue
        txt = name.upper() if kind == "city" else name
        bb = d.textbbox((x + 5 * k, y - 8 * k), txt, font=font)
        rect = (bb[0] - 12 * k, bb[1] - 6 * k, bb[2] + 12 * k, bb[3] + 6 * k)      # room round a name: ~22 a picture
        if any(rect[0] < t[2] and t[0] < rect[2] and rect[1] < t[3] and t[1] < rect[3] for t in taken):
            continue
        taken.append(rect)
        lvl = lv(PLACE_LEVEL[kind])
        d.rectangle((x - 1, y - 1, x + 1, y + 1), fill=lvl)
        d.text((x + 5 * k, y - 8 * k), txt, font=font, fill=lvl)
