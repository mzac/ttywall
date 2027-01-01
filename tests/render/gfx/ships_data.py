"""Synthetic data of the ships page (#789), after the approved design mockup: an invented harbour ("Greyholm") round
latitude 0, longitude 0, invented vessels with MMSIs no ship has (1000000nn, and 970000001 for the distress device).
The facts and items are made by the ``ais`` plugin itself; the map is a hand-drawn Overpass answer for ``map_file``.
Harbour coordinates are units of half a nautical mile east and north of the chart centre."""
from __future__ import annotations

import json
import math
import random
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins._ais import normalise
from ttywall.plugins.ais import AisPlugin

UTC = timezone.utc
NOW = datetime(2026, 6, 18, 14, 6, 20, tzinfo=UTC).timestamp()
NIGHT = datetime(2026, 6, 19, 4, 18, 20, tzinfo=UTC).timestamp()
DOWN = datetime(2026, 6, 19, 3, 18, 20, tzinfo=UTC).timestamp()
UNIT_NM = 0.5
OBSERVER = (-0.30, 1.10)                       # harbour units; latitude and longitude 0 in the data
CENTRE_OFFSET = "164.74 0.5701"                # from the observer to the chart centre (bearing, nm)
OPTIONS = {"scene": "ships", "source": "ais", "title": "Greyholm Harbour", "offset": CENTRE_OFFSET, "tz": "UTC",
           "watch": None}


def _deg(x: float, y: float) -> tuple[float, float]:
    """(lat, lon) of a harbour point (the observer is at 0, 0; one minute of arc is about a nautical mile)."""
    k = UNIT_NM * 1.852 / 111.195
    return round((y - OBSERVER[1]) * k, 7), round((x - OBSERVER[0]) * k, 7)


# ---------------------------------------------------------------- the invented coast
def _rough(a, b, amp, rnd, step=0.05):
    n = max(2, int(math.hypot(b[0] - a[0], b[1] - a[1]) / step))
    ph = [rnd.uniform(0, 6.28) for _ in range(3)]
    fr = [rnd.uniform(1.5, 2.5), rnd.uniform(3.5, 5.5), rnd.uniform(8, 12)]
    dx, dy = b[0] - a[0], b[1] - a[1]
    ln = math.hypot(dx, dy)
    nx, ny = -dy / ln, dx / ln
    out = []
    for i in range(n):
        t = i / n
        o = sum(math.sin(ph[k] + fr[k] * t * 6.28) / (k + 1) for k in range(3)) * amp * math.sin(math.pi * t)
        out.append((a[0] + dx * t + nx * o, a[1] + dy * t + ny * o))
    return out


def map_json() -> bytes:
    rnd = random.Random(7)
    seq = [((7.0, 2.6), 0), ((7.0, 0.1), .03), ((3.6, 0.15), .035), ((2.75, 0.2), .02), ((2.45, 0.32), .03),
           ((2.25, 0.75), .03), ((1.95, 1.15), .025), ((1.55, 1.05), .012), ((1.2, 0.96), 0), ((-1.05, 0.96), .02),
           ((-1.3, 0.72), .02), ((-1.5, 0.45), .03), ((-1.68, 0.05), .03), ((-1.75, -0.35), .04), ((-2.2, -0.75), .05),
           ((-2.8, -1.0), .05), ((-3.6, -1.25), .05), ((-7.0, -1.5), 0), ((-7.0, 2.6), 0)]
    main = []
    for (a, amp), (b, _) in zip(seq, seq[1:] + seq[:1]):
        main += _rough(a, b, amp, rnd) if amp else [a]
    main.reverse()                              # the land on the left of the way, as OpenStreetMap draws coasts
    isle = []
    for i in range(40):
        an = i / 40 * 6.283
        r = 0.27 + 0.06 * math.sin(3 * an + 1) + 0.035 * math.sin(7 * an) + 0.02 * math.sin(11 * an + 2)
        isle.append((2.25 + r * 1.25 * math.cos(an), -1.32 + r * 0.8 * math.sin(an)))
    rock = [(1.62 + 0.05 * math.cos(i / 10 * 6.283) * (1 + .3 * math.sin(i * 2)),
             -1.02 + 0.035 * math.sin(i / 10 * 6.283)) for i in range(10)]
    river = [(-1.24, 0.80), (-1.6, 0.98), (-2.1, 1.3), (-2.7, 1.5), (-3.6, 1.62), (-7.0, 1.9), (-7.0, 1.78),
             (-3.6, 1.5), (-2.7, 1.4), (-2.1, 1.19), (-1.62, 0.85), (-1.33, 0.67)]
    piers = [(-0.20, 0.70, 0.92, 0.97), (-0.96, 0.56, -0.88, 0.97), (-0.70, 0.56, -0.62, 0.97),
             (1.04, 0.58, 1.12, 0.97), (-1.22, -0.02, -1.17, 0.22)]
    breakwaters = [[(-1.75, -0.35), (-0.9, -0.62), (-0.15, -0.6)], [(2.45, 0.3), (1.4, -0.35), (0.35, -0.5)]]
    jetties = [[(-1.66, 0.1), (-1.2, 0.1)], [(1.5, 1.03), (1.5, 0.78), (1.62, 0.78)], [(1.74, 0.78), (2.22, 0.78)],
               [(1.65, 1.04), (1.65, 0.86)], [(1.8, 1.1), (1.8, 0.86)], [(1.95, 1.12), (1.95, 0.86)]]
    elements: list[dict] = []

    def way(tags, pts, closed=False):
        pts = list(pts) + ([pts[0]] if closed else [])
        elements.append({"type": "way", "id": len(elements) + 1, "tags": tags,
                         "geometry": [dict(zip(("lat", "lon"), _deg(*p))) for p in pts]})

    for ring in (main, isle, rock):
        way({"natural": "coastline"}, ring, True)
    way({"natural": "water"}, river, True)
    for x0, y0, x1, y1 in piers:
        way({"man_made": "pier"}, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], True)
    for pts in breakwaters:
        way({"man_made": "breakwater"}, pts)
    for pts in jetties:
        way({"man_made": "pier"}, pts)
    for x, y, name, tags in (
            (0.36, 0.84, "North Quay", {"harbour": "yes"}), (-2.35, 0.55, "Greyholm", {"place": "town"}),
            (-0.79, 1.08, "Fish Dock", {"harbour": "yes"}), (1.08, 1.08, "Ferry Terminal", {"harbour": "yes"}),
            (-2.05, 0.18, "Oil Jetty", {"harbour": "yes"}), (1.86, 1.36, "Marina", {"leisure": "marina"}),
            (2.25, -1.32, "Gull Island", {"place": "village"}), (-1.55, -1.02, "Anchorage", {"harbour": "yes"}),
            (1.3, -1.72, "Outer Roads", {"harbour": "yes"}), (0.75, 0.3, "Inner Harbour", {"harbour": "yes"}),
            (-2.55, 1.68, "Saltmarsh River", {"place": "village"})):
        lat, lon = _deg(x, y)
        elements.append({"type": "node", "id": len(elements) + 1, "tags": {**tags, "name": name}, "lat": lat,
                         "lon": lon})
    return json.dumps({"elements": elements}).encode()


# ---------------------------------------------------------------- vessels
def _v(name, mmsi, cls, ship_type, x, y, hdg=None, sog=0.0, length=0, beam=0, status="under_way_engine", dest=None,
       eta=None, turn=0.0, age=8, draught=None, call=None):
    lat, lon = _deg(x, y)
    return {"x": x, "y": y, "turn": turn, "raw": {
        "mmsi": mmsi, "name": name, "callsign": call, "class": cls, "ship_type": ship_type,
        "transponder_type": "class_b" if ship_type in (36, 37) else "class_a", "country": None, "lat": lat, "lon": lon,
        "speed_kn": sog, "course_deg": hdg, "heading_deg": hdg, "nav_status": status, "destination": dest, "eta": eta,
        "to_bow_m": length // 2, "to_stern_m": length - length // 2, "to_port_m": beam // 2,
        "to_starboard_m": beam - beam // 2, "draught_m": draught, "age_s": age}}


def _eta(day, h, m):
    return {"month": 6, "day": day, "hour": h, "minute": m}


BUSY = [
    _v("KESTREL BAY", 100000011, "cargo", 70, 0.16, 0.682, 90, 0, 190, 30, "moored", draught=8.4),
    _v("NORDIC LARCH", 100000012, "cargo", 70, 0.63, 0.686, 270, 0, 140, 22, "moored", draught=6.9),
    _v("PETREL TIDE", 100000013, "tanker", 80, -1.145, 0.10, 0, 0, 120, 19, "moored", draught=7.2),
    _v("ISLE OF MERROW", 100000014, "passenger", 60, 1.142, 0.76, 0, 0, 110, 20, "moored"),
    _v("BRAMBLE", 100000015, "special", 52, -0.42, 0.945, None, 0, 28, 9, "moored"),
    _v("SILVER TERN", 100000016, "fishing", 30, -0.79, 0.84, None, 0, 18, 6, "moored"),
    _v("GANNET II", 100000017, "fishing", 30, -0.79, 0.66, None, 0, 15, 5, "moored"),
    _v("WINDFALL", 100000018, "special", 36, 1.575, 0.93, None, 0, 11, 4, "moored"),
    _v("LITTLE AUK", 100000019, "special", 37, 1.725, 0.96, None, 0, 9, 3, "moored"),
    _v("SEA THRIFT", 100000020, "special", 36, 1.875, 0.93, None, 0, 12, 4, "moored"),
    _v("MOONRAKER", 100000021, "special", 37, 2.03, 0.90, None, 0, 10, 3, "moored"),
    _v("BALTIC HERON", 100000022, "cargo", 70, -1.78, -1.30, 236, 0, 180, 28, "at_anchor", draught=9.8),
    _v("CORMORANT TRADER", 100000023, "tanker", 80, -1.28, -1.62, 232, 0, 150, 24, "at_anchor", draught=8.8),
    _v("ALBA SPIRIT", 100000024, "cargo", 70, 0.13, -0.86, 352, 6.1, 210, 32, dest="GREYHOLM N QUAY",
       eta=_eta(18, 14, 25), turn=-0.6, draught=9.1, call="TEST4"),
    _v("HAZEL", 100000025, "special", 52, 0.02, -0.33, 168, 2.4, 30, 10, dest="GREYHOLM", turn=2.5),
    _v("PILOT 2", 100000026, "special", 50, 0.72, -1.28, 322, 17.5, 14, 5, dest="GREYHOLM", turn=1.2),
    _v("GREYHOLM FLYER", 100000027, "high_speed", 40, 0.5, -0.05, 215, 6.0, 42, 11, dest="GULL ISLAND",
       eta=_eta(18, 14, 31), turn=0.8),
    _v("LADY SORREL", 100000028, "passenger", 60, 1.05, -1.52, 128, 13.2, 86, 16, dest="PORT ASHBY",
       eta=_eta(18, 17, 40), turn=-2.6),
    _v("HONEST TOIL", 100000029, "fishing", 30, 2.62, -0.52, 262, 7.0, 22, 7, dest="GREYHOLM FISH DOCK", turn=0.5,
       age=250),
    _v("WHIMBREL", 100000030, "special", 36, 1.52, -0.72, 64, 4.8, 11, 4, "under_way_sailing", turn=1.0),
    _v("KITTIWAKE", 100000031, "special", 36, -0.72, -1.22, 98, 5.2, 12, 4, "under_way_sailing", turn=-0.8),
    _v("SAND MARTIN", 100000032, "special", 33, -0.52, 0.22, 78, 1.2, 70, 14, "restricted_manoeuvrability",
       dest="DREDGING"),
    _v("ORIEL", 100000033, "tanker", 80, -0.86, -0.20, 112, 4.5, 130, 20, dest="PORT ASHBY", eta=_eta(19, 6, 0),
       draught=5.2, turn=-2.2),
    _v("LIFEBOAT 17-04", 100000034, "special", 51, 1.3, 0.3, 205, 4.5, 17, 5, turn=0.4),
]
QUIET = [BUSY[0], BUSY[3], BUSY[4], BUSY[6], BUSY[8], BUSY[11],
         _v("HONEST TOIL", 100000029, "fishing", 30, 1.02, -1.02, 304, 6.5, 22, 7, dest="GREYHOLM FISH DOCK",
            turn=0.6),
         _v("PILOT 2", 100000026, "special", 50, -0.3, 0.42, 135, 4.0, 14, 5, dest="PILOT STATION")]
_GONE = ("LADY SORREL", "PILOT 2", "ALBA SPIRIT", "HAZEL")
ALERT = [v for v in BUSY if v["raw"]["name"] not in _GONE] + [
    _v("AURORA STAR", 100000040, "passenger", 60, 0.50, -1.12, 338, 7.4, 240, 32,
       dest="GREYHOLM FERRY TERMINAL", eta=_eta(18, 14, 30), turn=-0.7, draught=6.8, call="TEST9"),
    _v("HAZEL", 100000025, "special", 52, 0.20, -0.56, 150, 5.0, 30, 10, dest="GREYHOLM", turn=1.5),
    _v(None, 970000001, "sart_epirb", None, 2.55, -0.82, None, 0.6, status="ais_sart_active", age=20),
]
MOVES = {"busy": [("14:02", "ARR", "HAZEL", ""), ("13:48", "DEP", "ORIEL", "from Oil Jetty"),
                  ("13:41", "DEP", "GREYHOLM FLYER", "from Ferry Terminal"),
                  ("13:20", "ARR", "NORDIC LARCH", "to North Quay"),
                  ("12:57", "ARR", "CORMORANT TRADER", "to Anchorage")],
         "quiet": [("04:10", "DEP", "PILOT 2", "from Fish Dock"), ("01:32", "ARR", "KESTREL BAY", "to North Quay"),
                   ("23:05", "ARR", "BALTIC HERON", "to Anchorage")],
         "alert": [("14:04", "ARR", "AURORA STAR", ""), ("13:48", "DEP", "ORIEL", "from Oil Jetty"),
                   ("13:41", "DEP", "GREYHOLM FLYER", "from Ferry Terminal")]}
SETS = {"busy": (BUSY, NOW, 312), "quiet": (QUIET, NIGHT, 41), "alert": (ALERT, NOW, 312)}


def view(which: str = "busy", *, state: SourceState = SourceState.FRESH, **config) -> SourceView:
    """The source view of one of the pictures: ``busy``, ``quiet``, ``alert`` or ``down``."""
    if which == "down":
        status = SourceStatus(state=SourceState.FAILED, last_ok=DOWN - 370,
                              last_error="cannot connect: Connection refused")
        return SourceView("ais", (), {}, status, DOWN, "UTC")
    vessels, now, rate = SETS[which]
    cfg = {"watch": ["AURORA STAR"], "distress": True, "safety_messages": True, "trail_step": 25,
           "trail_points": 12, **config}
    plugin = AisPlugin(now=lambda: now)
    for v in vessels:
        r = normalise(v["raw"], (0.0, 0.0), now)
        plugin._table[r["mmsi"]] = r
        sog, hdg = v["raw"]["speed_kn"] or 0, v["raw"]["heading_deg"]
        if sog >= 0.5 and hdg is not None:
            e, n = r["pos"]
            points = []
            for k in range(1, 13):
                back = math.radians(hdg - v["turn"] * k)
                d = sog * 1.852 * 25 / 3600
                e, n = e - d * math.sin(back), n - d * math.cos(back)
                points.append((now - 25 * k, e, n))
            plugin._trails[r["mmsi"]] = deque(reversed(points), maxlen=cfg["trail_points"])
    day = datetime.fromtimestamp(now, UTC)
    for when, kind, label, place in MOVES[which]:
        t = day.replace(hour=int(when[:2]), minute=int(when[3:]), second=0).timestamp()
        plugin._movements.append({"t": t if t <= now else t - 86400, "kind": kind, "mmsi": 0, "label": label,
                                  "place": place})
    if which == "alert":
        plugin._safety["sart"] = (now - 60, 970000001, "SART TEST")
        plugin._distress[970000001] = now - 260
    snap = plugin._snapshot(cfg, {"ais": "ok"}, {"last_minute": {"messages": rate}}, now)
    status = SourceStatus(state=state, last_ok=now - 4)
    return SourceView("ais", snap.items, {**snap.facts, "interval": 10.0}, status, now, "UTC")


def options(**over) -> dict:
    from ttywall.core import shipsopts

    g = {k: v for k, v in OPTIONS.items() if v is not None}
    o = shipsopts.normalise({**g, **over}, "UTC")
    if o["hour_format"] == "inherit":
        o["hour_format"] = "24h"
    o.pop("source")
    return o


def write_map(folder: Path) -> str:
    path = Path(folder) / "greyholm.osm.json"
    path.write_bytes(map_json())
    return str(path)


def settle(scene, t: float) -> None:
    """Let the scene's map extract finish building (it builds in a thread)."""
    scene.model(scene._view, t)
    if scene.area is not None and scene.area.thread is not None:
        scene.area.thread.join(30)
    scene._model_key = None


def picture(which: str, folder: Path, w: int = 1920, h: int = 1080, **over):
    """One of the page's pictures, with the harbour map."""
    from ttywall.render.gfx import make_scene

    now = {"quiet": NIGHT, "down": DOWN}.get(which, NOW)
    scene = make_scene("ships", w, h, fmt="xrgb8888", **options(**{"map_file": write_map(folder), **over}))
    scene.set_home((0.0, 0.0))
    scene.set_data(view(which))
    settle(scene, now)
    return scene.render(now)
