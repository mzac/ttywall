#!/usr/bin/env python3
"""Build the bundled vector map data of the graphics radar (issue #153) from public-domain sources:

* Natural Earth 1:10m (coastline, lakes, rivers, admin-0 land boundaries, admin-1 lines): https://www.naturalearthdata.com/
* OurAirports (airports of type large_airport/medium_airport, their runways): https://ourairports.com/data/

Both are public domain. Output (default ``src/ttywall/render/gfx/mapdata/``): ``world.bin`` (polylines, simplified and
quantised, in 10 degree cells, one zlib block per layer and cell) and ``airports.json.gz``. Run it by hand when the
data should be refreshed; the files are committed. Pure Python 3 (zipfile, struct, csv), no third-party packages.

    scripts/build-mapdata.py [--out DIR] [--cache DIR]        # --cache keeps the downloads (default: a temp dir)
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import math
import struct
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

NE = "https://naciscdn.org/naturalearth/10m/"
OA = "https://davidmegginson.github.io/ourairports-data/"
UA = "ttywall-build-mapdata/1 (+https://github.com/mzac/ttywall)"
QUANT = 10000          # stored coordinates are integer units of 1/QUANT degree (about 11 m)
CELL = 10              # degrees per index cell
CHUNK = 24             # vertices per stored piece (a piece is only drawn when its cell is wanted)
MAGIC = b"TTMAP1\n"

# layer: (zip name, tolerance in degrees (Douglas-Peucker), attribute filter)
LAYERS = {
    "coast": ("physical/ne_10m_coastline", 0.0025, None),
    "lakes": ("physical/ne_10m_lakes", 0.004, None),
    "rivers": ("physical/ne_10m_rivers_lake_centerlines", 0.005, None),
    "border": ("cultural/ne_10m_admin_0_boundary_lines_land", 0.003, None),
    "admin1": ("cultural/ne_10m_admin_1_states_provinces_lines", 0.006, "admin1"),
}
# admin-1 lines are kept for large countries only (ISO 3166-1 alpha-3 of the line's country) to keep the file small
ADMIN1_COUNTRIES = {"USA", "CAN", "MEX", "BRA", "ARG", "AUS", "CHN", "IND", "RUS", "DEU", "FRA", "ESP", "ITA", "POL", "JPN", "ZAF", "IDN", "CHL", "COL", "PER", "KAZ", "NZL", "SWE", "NOR",
                    "FIN"}


def fetch(url: str, dest: Path) -> Path:
    if not dest.exists():
        print("download", url, file=sys.stderr)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=120) as r:
            dest.write_bytes(r.read())
    return dest


# ---- shapefile reader (polyline = 3, polygon = 5, with Z/M variants) -----------------------------------------------
def read_shapes(zf: zipfile.ZipFile):
    """Yield (parts, record) with parts = list of [(lon, lat), ...] and record = dict of the dbf attributes."""
    base = next(n for n in zf.namelist() if n.endswith(".shp"))[:-4]
    shp, dbf = zf.read(base + ".shp"), zf.read(base + ".dbf")
    recs = list(read_dbf(dbf))
    pos, i = 100, 0
    while pos + 8 <= len(shp):
        _, clen = struct.unpack(">ii", shp[pos:pos + 8])
        body = shp[pos + 8:pos + 8 + clen * 2]
        pos += 8 + clen * 2
        st = struct.unpack("<i", body[:4])[0]
        parts: list[list[tuple[float, float]]] = []
        if st in (3, 5, 13, 15, 23, 25):
            nparts, npts = struct.unpack("<ii", body[36:44])
            idx = list(struct.unpack(f"<{nparts}i", body[44:44 + 4 * nparts])) + [npts]
            off = 44 + 4 * nparts
            pts = struct.unpack(f"<{2 * npts}d", body[off:off + 16 * npts])
            for a, b in zip(idx, idx[1:]):
                parts.append([(pts[2 * k], pts[2 * k + 1]) for k in range(a, b)])
        yield parts, (recs[i] if i < len(recs) else {})
        i += 1


def read_dbf(data: bytes):
    n, hlen, rlen = struct.unpack("<IHH", data[4:12])
    fields, pos = [], 32
    while data[pos] != 0x0D:
        name = data[pos:pos + 11].split(b"\0")[0].decode("ascii", "replace").lower()
        fields.append((name, data[pos + 16]))
        pos += 32
    for r in range(n):
        row = data[hlen + r * rlen:hlen + (r + 1) * rlen]
        out, off = {}, 1
        for name, ln in fields:
            out[name] = row[off:off + ln].decode("utf-8", "replace").strip()
            off += ln
        yield out


# ---- simplification and encoding -----------------------------------------------------------------------------------
def dp(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    """Douglas-Peucker (iterative); end points are kept."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        ln = math.hypot(dx, dy)
        best, bi = -1.0, a
        for k in range(a + 1, b):
            x, y = pts[k]
            d = (math.hypot(x - x1, y - y1) if ln == 0 else abs(dy * (x - x1) - dx * (y - y1)) / ln)
            if d > best:
                best, bi = d, k
        if best > tol:
            keep[bi] = True
            stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(pts, keep) if k]


def varint(n: int) -> bytes:
    n = (n << 1) ^ (n >> 63)       # zigzag
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def uvarint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def encode_chunk(pts: list[tuple[int, int]]) -> bytes:
    out = bytearray(uvarint(len(pts)))
    out += varint(pts[0][0]) + varint(pts[0][1])
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        out += varint(x1 - x0) + varint(y1 - y0)
    return bytes(out)


def cell_of(lon: float, lat: float) -> tuple[int, int]:
    return (min(35, max(0, int((lon + 180) // CELL))), min(17, max(0, int((lat + 90) // CELL))))


def chunks_of(parts, tol: float):
    for part in parts:
        pts = dp([p for i, p in enumerate(part) if i == 0 or p != part[i - 1]], tol)
        if len(pts) < 2:
            continue
        for a in range(0, len(pts) - 1, CHUNK - 1):
            piece = pts[a:a + CHUNK]
            if len(piece) >= 2:
                yield piece


def build_world(cache: Path, out: Path) -> dict[str, int]:
    blocks: dict[str, bytearray] = {}
    counts: dict[str, int] = {}
    for layer, (name, tol, flt) in LAYERS.items():
        zf = zipfile.ZipFile(fetch(NE + name + ".zip", cache / (Path(name).name + ".zip")))
        n = 0
        for parts, rec in read_shapes(zf):
            if flt == "admin1" and rec.get("adm0_a3", "") not in ADMIN1_COUNTRIES:
                continue
            for piece in chunks_of(parts, tol):
                q = [(round(x * QUANT), round(y * QUANT)) for x, y in piece]
                data = encode_chunk(q)
                xs, ys = [p[0] / QUANT for p in q], [p[1] / QUANT for p in q]
                c0, r0 = cell_of(min(xs), min(ys))
                c1, r1 = cell_of(max(xs), max(ys))
                for c in range(c0, c1 + 1):
                    for r in range(r0, r1 + 1):
                        blocks.setdefault(f"{layer}:{r * 36 + c}", bytearray()).extend(data)
                n += 1
        counts[layer] = n
    index, blobs, off = {}, [], 0
    for k in sorted(blocks):
        z = zlib_compress(bytes(blocks[k]))
        index[k] = [off, len(z)]
        blobs.append(z)
        off += len(z)
    head = json.dumps({"quant": QUANT, "cell": CELL, "index": index}, separators=(",", ":")).encode()
    out.write_bytes(MAGIC + struct.pack("<I", len(head)) + head + b"".join(blobs))
    return counts


def zlib_compress(b: bytes) -> bytes:
    import zlib
    return zlib.compress(b, 9)


def build_airports(cache: Path, out: Path) -> int:
    ap = fetch(OA + "airports.csv", cache / "airports.csv").read_text(encoding="utf-8")
    rw = fetch(OA + "runways.csv", cache / "runways.csv").read_text(encoding="utf-8")
    keep = {}
    for r in csv.DictReader(io.StringIO(ap)):
        if r["type"] not in ("large_airport", "medium_airport"):
            continue
        try:
            lat, lon = float(r["latitude_deg"]), float(r["longitude_deg"])
        except ValueError:
            continue
        code = r["icao_code"] or r["gps_code"] or r["ident"]
        keep[r["ident"]] = [code[:4], round(lat, 4), round(lon, 4), "l" if r["type"] == "large_airport" else "m", []]
    for r in csv.DictReader(io.StringIO(rw)):
        a = keep.get(r["airport_ident"])
        if not a or r["closed"] == "1":
            continue
        try:
            v = [round(float(r[k]), 4) for k in ("le_latitude_deg", "le_longitude_deg", "he_latitude_deg", "he_longitude_deg")]
        except ValueError:
            continue
        a[4].append(v)
    rows = sorted(keep.values(), key=lambda a: a[0])
    out.write_bytes(gzip.compress(json.dumps(rows, separators=(",", ":")).encode(), 9, mtime=0))
    return len(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "src/ttywall/render/gfx/mapdata"))
    ap.add_argument("--cache", help="directory for the downloads (default: temporary)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(a.cache or tmp)
        cache.mkdir(parents=True, exist_ok=True)
        counts = build_world(cache, out / "world.bin")
        n = build_airports(cache, out / "airports.json.gz")
    print("polylines per layer:", counts, "airports:", n)
    for f in sorted(out.iterdir()):
        print(f"{f.name}: {f.stat().st_size} bytes")


if __name__ == "__main__":
    main()
