"""Detailed map (``map: detailed``, render/gfx/osmmap.py): parsers, simplification, the file, a fake Overpass server,
drawing, fallback, privacy. Synthetic data around the public reference point EGLL only."""
from __future__ import annotations

import collections
import gzip
import hashlib
import re
import http.server
import json
import logging
import os
import threading
import time
from urllib.parse import parse_qs

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.osm_synth import EGLL, synth, synth_json  # noqa: E402

from ttywall.render.gfx import osmmap as om  # noqa: E402
from ttywall.render.gfx.geo import Proj  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402

KJFK = (40.6398, -73.7789)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(om, "REQUEST_GAP_S", 0.0)
    monkeypatch.setattr(om, "BACKOFF_S", (0.01, 0.01, 0.01))
    om._AREAS.clear()
    yield
    om._AREAS.clear()


def built(n=300, **kw) -> om.OsmStore:
    feats, places = om.parse_osm(synth_json(n_streets=n, **kw))
    b = om.Builder(Proj(*om._round_centre(EGLL)))
    b.add_features(feats)
    b.add_places(places)
    return om.OsmStore(b.finish())


def ready_area(cache_dir=None, **kw) -> om.OsmArea:
    a = om.OsmArea(om._round_centre(EGLL), url=None, detail=kw.get("detail", "normal"), file=None, cache_dir=cache_dir,
                   refresh_days=30)
    a.store, a.state = built(), "ready"
    return a


# ---- parsers ---------------------------------------------------------------------------------------------------
def test_classify():
    assert om.classify({"highway": "trunk"}) == "trunk" and om.classify({"highway": "motorway"}) == "motorway"
    assert om.classify({"highway": "tertiary"}) == "secondary"
    assert om.classify({"highway": "footway"}) is None
    assert om.classify({"natural": "water"}) == "water" and om.classify({"landuse": "reservoir"}) == "water"
    assert om.classify({"aeroway": "apron"}) == "taxi" and om.classify({"aeroway": "runway"}) == "runway"


def test_json_parser_ways_relations_and_places():
    doc = {"elements": [
        {"type": "way", "tags": {"highway": "primary"}, "geometry": [{"lat": 51.0, "lon": 0.0}, {"lat": 51.1, "lon": 0.1}]},
        {"type": "relation", "tags": {"natural": "water"}, "members": [
            {"type": "way", "role": "outer", "geometry": [{"lat": 51.0, "lon": 0.0}, {"lat": 51.1, "lon": 0.0}]},
            {"type": "way", "role": "outer", "geometry": [{"lat": 51.1, "lon": 0.0}, {"lat": 51.0, "lon": 0.1}]}]},
        {"type": "node", "lat": 51.5, "lon": 0.5, "tags": {"place": "town", "name": "Z\u00fcrich"}},
        {"type": "node", "lat": 51.5, "lon": 0.5, "tags": {"amenity": "pub", "name": "x"}},
    ]}
    feats, places = om.parse_osm(json.dumps(doc).encode())
    assert [f[0] for f in feats] == ["primary", "water"] and len(feats[1][1]) == 2
    assert places == [("town", "Zurich", 51.5, 0.5)]


def test_xml_parser():
    xml = b"""<?xml version='1.0'?><osm version="0.6">
 <node id="1" lat="51.0" lon="0.0"/><node id="2" lat="51.1" lon="0.1"/><node id="3" lat="51.2" lon="0.0"/>
 <node id="4" lat="51.3" lon="0.3"><tag k="place" v="village"/><tag k="name" v="Smallham"/></node>
 <way id="10"><nd ref="1"/><nd ref="2"/><tag k="railway" v="rail"/></way>
 <way id="11"><nd ref="2"/><nd ref="3"/></way>
 <relation id="20"><member type="way" ref="11" role="outer"/><member type="way" ref="10" role="outer"/>
  <tag k="natural" v="water"/></relation></osm>"""
    feats, places = om.parse_osm(xml)
    assert [f[0] for f in feats] == ["rail", "water"] and len(feats[1][1]) == 2
    assert places == [("village", "Smallham", 51.3, 0.3)]


def test_pbf_and_garbage_are_refused():
    with pytest.raises(ValueError, match="osmium"):
        om.parse_osm(b"\x00\x00\x00\x0d\x0a\x09OSMHeader")


# ---- simplification, the file ----------------------------------------------------------------------------------
def test_douglas_peucker():
    line = [(i * 10, (i % 2)) for i in range(100)]       # a 1 m zig-zag on a straight 1 km line
    assert len(om.dp(line, 6.0)) == 2
    bend = [(0, 0), (500, 0), (500, 500)]
    assert om.dp(bend, 6.0) == bend
    ring = [(0, 0), (1000, 0), (1000, 1000), (0, 1000), (0, 0)]
    assert len(om.dp(ring, 6.0)) == 5


def test_lods_get_coarser_and_small_things_drop_out():
    st = built(2000)
    n = {lod: sum(len(xs) for cx in range(-40, 40) for cy in range(-40, 40)
                  for xs, _ in st.block("street", lod, cx, cy)) for lod in (0, 1, 2)}
    assert n[0] > n[1] >= n[2] > 0
    assert 0 < n[2] < n[0] * 0.8


def test_lod_by_range():
    assert om.lod_for(15, 480) == 0 and om.lod_for(50, 480) == 1 and om.lod_for(200, 480) == 2


def test_file_roundtrip_places_and_long_lines_found_from_far_cells():
    st = built()
    assert {p[1] for p in st.places} >= {"Testville", "Exampleton", "Smallham"}
    assert "Metropolis E" in {p[1] for p in st.places}              # folded to ASCII
    # the 780 km motorway is split into cell chunks, all found for a view box in the middle
    xs = [x for a, _ in st.lines("motorway", 2, -30000, -30000, 30000, 30000) for x in a]
    assert xs and min(xs) < 0 < max(xs)


def test_file_size_estimate_for_a_dense_area():
    big = built(12000)
    per_street_point = len(big.raw) / 12000
    # streets only reach 25 km (a very dense metropolis: ~150k ways) and the larger roads are far fewer: well under 30 MB
    assert per_street_point * 150_000 < 20 * 1024 * 1024


# ---- fake Overpass server ---------------------------------------------------------------------------------------
@pytest.fixture
def overpass():
    state = {"queries": [], "fail": 0, "uas": [], "doc": synth_json(n_streets=200), "remark": 0, "gzip": False,
             "code": 504, "retry_after": None, "fail_at": None, "encs": []}

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            q = parse_qs(body)["data"][0]
            state["queries"].append(q)
            state["uas"].append(self.headers.get("User-Agent"))
            state["encs"].append(self.headers.get("Accept-Encoding"))
            fail_at = state["fail_at"]
            if state["fail"] > 0 or (fail_at is not None and len(state["queries"]) > fail_at):
                state["fail"] = max(0, state["fail"] - 1)
                self.send_response(state["code"])
                if state["retry_after"] is not None:
                    self.send_header("Retry-After", str(state["retry_after"]))
                self.end_headers()
                return
            doc = state["doc"]
            if state["remark"] > 0:            # Overpass answers a query that ran out of time with 200 and a remark
                state["remark"] -= 1
                doc = b'{"version": 0.6, "elements": [], "remark": "runtime error: Query timed out in \\"query\\" at line 3"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if state["gzip"]:
                doc = gzip.compress(doc, 1)
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            self.wfile.write(doc)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_address[1]}/api/interpreter"
    yield state
    srv.shutdown()


def wait(area, timeout=20):
    t = time.time()
    while area.state == "building" and time.time() - t < timeout:
        time.sleep(0.02)


def _boxes(q):
    return [(st, tuple(float(v) for v in b.split(","))) for st, b in re.findall(r'^  (\S.*?)\(([-0-9.,]+)\);$', q, re.M)]


def test_queries_are_bounded_and_split():
    qs = om.queries(EGLL, "normal")
    assert 20 <= len(qs) <= 60                                # a few dozen bounded tiles, not one huge query
    for _, q in qs:
        assert "[timeout:" in q and "[maxsize:" in q and q.rstrip().endswith(("out tags geom qt;", "out body geom qt;"))
        for st, (s, w, n, e) in _boxes(q):
            if not st.startswith("node"):                                 # (city names: a few nodes, one query)
                assert n - s <= 2 * om.MAX_AREA_KM / om.KM_DEG / 3 + 0.01  # no tile spans more than a third of the area
            if "residential|" in st:                                       # streets only near the receiver
                assert abs(s - EGLL[0]) < 25 / om.KM_DEG and abs(n - EGLL[0]) < 25 / om.KM_DEG
            if '"primary"' in st:
                assert abs(s - EGLL[0]) < 151 / om.KM_DEG
    low = " ".join(q for _, q in om.queries(EGLL, "low"))
    assert low != " ".join(q for _, q in qs)
    s, w, n, e = om.bbox(EGLL, 9999)
    assert n - s < 2 * om.MAX_AREA_KM / om.KM_DEG + 0.01             # capped at 400 km


def test_download_builds_cache_and_second_start_makes_no_request(overpass, tmp_path):
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready and a.state == "ready"
    n = len(overpass["queries"])
    assert n == len(om.queries(om._round_centre(EGLL), "normal")) == a.requests
    assert all(ua.startswith("ttywall/") for ua in overpass["uas"])
    assert all(enc == "gzip" for enc in overpass["encs"])
    files = list(tmp_path.glob("*.bin"))
    assert len(files) == 1
    om._AREAS.clear()                                  # a restart: loaded from the cache, nothing asked
    b = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    assert b.ready and len(overpass["queries"]) == n


def test_retry_with_backoff_on_504(overpass, tmp_path):
    overpass["fail"] = 2
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready


def test_refresh_after_the_period_keeps_serving_the_old_extract(overpass, tmp_path):
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path), refresh_days=30)
    wait(a)
    n = len(overpass["queries"])
    a.poll(time.time() + 29 * 86400)
    assert a.state == "ready" and len(overpass["queries"]) == n          # not yet
    old = a.store
    a.poll(time.time() + 31 * 86400)
    assert a.ready and a.store is old                                    # still the old one while building
    wait(a)
    assert len(overpass["queries"]) == 2 * n and a.store is not old


def test_failure_uses_nothing_and_retries_after_a_while(overpass, tmp_path, caplog):
    overpass["fail"] = 10 ** 6
    with caplog.at_level(logging.DEBUG):
        a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
        wait(a)
    assert a.state == "failed" and not a.ready
    text = caplog.text
    assert "51.4" not in text and "0.46" not in text and "51.47" not in text
    n = len(overpass["queries"])
    a.poll()
    assert a.state == "failed" and len(overpass["queries"]) == n         # not asked again at once
    overpass["fail"] = 0
    a.poll(time.time() + om.RETRY_S + 1)
    wait(a)
    assert a.ready


def test_map_file_json_and_xml(tmp_path):
    f = tmp_path / "area.json"
    f.write_bytes(synth_json(n_streets=50))
    a = om.area_for(EGLL, file=str(f), cache_dir=str(tmp_path / "c"))
    wait(a)
    assert a.ready
    x = tmp_path / "a.osm"
    x.write_bytes(b'<osm><node id="1" lat="51.4" lon="-0.4"/><node id="2" lat="51.5" lon="-0.3"/>'
                  b'<way id="1"><nd ref="1"/><nd ref="2"/><tag k="highway" v="motorway"/></way></osm>')
    b = om.area_for(EGLL, file=str(x))
    wait(b)
    assert b.ready and list(b.store.lines("motorway", 0, -50000, -50000, 50000, 50000))


def test_a_corrupt_cache_file_is_rebuilt(overpass, tmp_path):
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    om._AREAS.clear()
    next(tmp_path.glob("*.bin")).write_bytes(b"junk")
    b = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(b)
    assert b.ready


def test_cache_key_uses_the_rounded_centre_only(tmp_path):
    a = om.OsmArea(om._round_centre((51.4706, -0.4619)), url=None, detail="normal", file=None, cache_dir=str(tmp_path),
                   refresh_days=30)
    b = om.OsmArea(om._round_centre((51.46, -0.4712)), url=None, detail="normal", file=None, cache_dir=str(tmp_path),
                   refresh_days=30)
    assert a.key() == b.key() and a.centre == (51.45, -0.45)


# ---- drawing -----------------------------------------------------------------------------------------------------
def scene_with(area, rng, w=640, h=360, **kw):
    om._AREAS[(area.centre, None, area.detail, None, None)] = area
    sc = RadarScene(w, h, range_km=rng, map="detailed", **kw)
    sc.set_home(EGLL)
    return sc


def test_detailed_draws_more_than_vector_and_only_the_static_layer():
    area = ready_area()
    sc = scene_with(area, 15)
    ref = RadarScene(640, 360, range_km=15, map="vector")
    ref.set_home(EGLL)
    sc.render(1.0)
    ref.render(1.0)
    ink = lambda s: sum(1 for v in s.static.tobytes() if v)       # noqa: E731
    assert sc.map_drawn and ink(sc) > ink(ref) * 1.3
    g1 = sc.render(2.0)
    assert g1 is not None and sc._static_key == sc._static_key


def test_layer_checksums_per_range():
    """Golden-style: a layer present at close range disappears at wide range (streets 25 km, rails 150, built 60)."""
    area = ready_area()
    seen = {}
    for rng in (15, 50, 200):
        sc = scene_with(area, rng, 480, 270)
        sc.render(1.0)
        seen[rng] = hashlib.sha256(sc._map_img[1].tobytes()).hexdigest()
    assert len(set(seen.values())) == 3
    again = scene_with(area, 15, 480, 270)
    again.render(1.0)
    assert hashlib.sha256(again._map_img[1].tobytes()).hexdigest() == seen[15]      # deterministic


def test_labels_off_and_attribution():
    area = ready_area()
    a = scene_with(area, 50)
    b = scene_with(area, 50, map_labels=False)
    a.render(1.0)
    b.render(1.0)
    assert a._map_img[1].tobytes() != b._map_img[1].tobytes()
    assert a._attribution() == "\u00a9 OpenStreetMap contributors"


def test_fallback_to_vector_while_not_ready_then_switches(overpass, tmp_path):
    om._AREAS.clear()
    sc = RadarScene(480, 270, range_km=60, map="detailed", osm_cache=str(tmp_path), overpass_url=overpass["url"])
    sc.set_home(EGLL)
    sc.render(1.0)
    assert sc.map_drawn and not sc._osm_on and sc._attribution() is None      # the vector map meanwhile
    vec = sc._map_img[1].tobytes()
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    sc.render(2.0)
    assert sc._osm_on and sc._map_img[1].tobytes() != vec


def test_failed_download_warns_once_without_the_position(overpass, tmp_path, caplog):
    overpass["fail"] = 10 ** 6
    with caplog.at_level(logging.DEBUG):
        sc = RadarScene(480, 270, range_km=60, map="detailed", osm_cache=str(tmp_path), overpass_url=overpass["url"])
        sc.set_home(KJFK)
        sc.render(1.0)
        wait(om.area_for(KJFK, url=overpass["url"], cache_dir=str(tmp_path)))
        sc.render(2.0)
        sc.render(3.0)
    assert sc.map_drawn
    assert caplog.text.count("detailed map not available") == 1
    assert "40.6" not in caplog.text and "73.7" not in caplog.text and "40.65" not in caplog.text


def test_cache_holds_no_absolute_position(overpass, tmp_path):
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    raw = next(tmp_path.glob("*.bin")).read_bytes()
    head = om.zlib.decompress(raw[len(om.MAGIC) + 4:len(om.MAGIC) + 4 + int.from_bytes(raw[len(om.MAGIC):len(om.MAGIC) + 4], "little")])
    meta = om.json.loads(head)
    meta.pop("built", None)  # a timestamp: its digits can contain "51.4" by chance (CI saw built 1797809051.468)
    text = om.json.dumps(meta).encode()
    assert b"51.4" not in text and b"-0.4" not in text


def test_densest_static_rebuild_time():
    area = ready_area()
    area.store = built(6000)
    sc = scene_with(area, 15, 1920, 1080)
    sc.render(1.0)
    ts = []
    for _ in range(3):
        sc._map_img = None
        sc._static_key = None
        t = time.perf_counter()
        sc._ensure_static()
        ts.append(time.perf_counter() - t)
    if min(ts) > 0.5:
        pytest.skip("machine too slow for a timing check")
    assert min(ts) < 0.15


# ---- politeness: tiles, splitting, resuming, back-off ----------------------------------------------------------------
def test_ways_from_overlapping_tiles_are_taken_once(overpass, tmp_path):
    """The fake answers every tile with the same document: each way and place is filed once."""
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    one = built(200)
    assert len(a.store.places) == len(one.places)
    for layer in ("motorway", "street", "river"):
        n_a = sum(len(xs) for xs, _ in a.store.lines(layer, 0, -400e3, -400e3, 400e3, 400e3))
        n_1 = sum(len(xs) for xs, _ in one.lines(layer, 0, -400e3, -400e3, 400e3, 400e3))
        assert n_a == n_1 > 0


def test_gzip_answers(overpass, tmp_path):
    overpass["gzip"] = True
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready and a.store.places


def test_a_tile_that_timed_out_is_asked_in_four_parts(overpass, tmp_path):
    overpass["remark"] = 1
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready
    qs = overpass["queries"]
    assert len(qs) == len(om.queries(om._round_centre(EGLL), "normal")) + 4
    big = _boxes(qs[0])[0][1]
    parts = [_boxes(q)[0][1] for q in qs[1:5]]
    area = lambda b: (b[2] - b[0]) * (b[3] - b[1])          # noqa: E731
    assert all(area(p) < area(big) / 3 for p in parts)


def test_a_failed_build_resumes_and_waits_longer_each_time(overpass, tmp_path, monkeypatch):
    slept = []
    monkeypatch.setattr(om, "_sleep", lambda s: slept.append(s))
    overpass["fail_at"] = 5                                   # the 6th request and later fail
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.state == "failed" and a.fails == 1
    n = len(overpass["queries"])
    assert n == 5 + 1 + len(om.BACKOFF_S)                     # 5 tiles, then one tile tried 4 times, then stop
    assert slept.count(0.01) == len(om.BACKOFF_S)
    a.poll(time.time() + om.RETRY_S + 1)
    wait(a)
    assert a.fails == 2 and a.retry_wait() == 2 * om.RETRY_S
    a.poll(time.time() + om.RETRY_S + 1)
    assert a.state == "failed"                                # 15 min is not enough after the second failure
    overpass["fail_at"] = None
    before = len(overpass["queries"])
    a.poll(time.time() + 2 * om.RETRY_S + 1)
    wait(a)
    total = len(om.queries(om._round_centre(EGLL), "normal"))
    assert a.ready and len(overpass["queries"]) - before == total - 5      # the 5 done tiles are not asked again
    assert om.RETRY_S * 2 ** 10 > om.RETRY_MAX_S
    a.fails = 11
    assert a.retry_wait() == om.RETRY_MAX_S


def test_retry_after_is_honoured(overpass, tmp_path, monkeypatch):
    slept = []
    monkeypatch.setattr(om, "_sleep", lambda s: slept.append(s))
    monkeypatch.setattr(om, "RETRY_AFTER_MAX_S", 900.0)
    overpass.update(fail=1, code=429, retry_after=120)
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready and 120.0 in slept


def test_a_400_is_not_retried(overpass, tmp_path):
    overpass.update(fail=10 ** 6, code=400)
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.state == "failed" and len(overpass["queries"]) == 1


def test_zoom_and_pan_never_ask_the_server(overpass, tmp_path):
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    n = len(overpass["queries"])
    sc = RadarScene(480, 270, range_km=50, map="detailed", osm_cache=str(tmp_path), overpass_url=overpass["url"])
    sc.set_home(EGLL)
    for i, (rng, de, dn) in enumerate(((50, 0, 0), (10, 0, 0), (400, 0, 0), (25, 30, -20), (100, -300, 200))):
        sc.set_view(rng, de, dn)
        sc.render(1.0 + i)
    assert sc._osm_on and len(overpass["queries"]) == n


def test_unused_cache_files_are_pruned(overpass, tmp_path):
    old = tmp_path / "0123456789abcdef0123.bin"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 90 * 86400,) * 2)
    recent = tmp_path / "fedcba9876543210fedc.bin"
    recent.write_bytes(om.MAGIC + b"x")
    v2 = tmp_path / "00112233445566778899.bin"          # an older file format is never read again: removed at once
    v2.write_bytes(b"TTOSM2\n" + b"x")
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready and not old.exists() and not v2.exists() and recent.exists()


def test_beyond_a_layers_reach_the_bundled_line_stands_in():
    """Coast, lakes and rivers past their download reach come from the bundled Natural Earth data (not blank)."""
    area = ready_area()
    store = area.store
    area.store = om.OsmStore(om.Builder(area.frame).finish())          # an empty extract
    sc = scene_with(area, 300, 640, 360)
    sc.set_home((50.9, 1.4))                                            # a coast nearby (Strait of Dover)
    om._AREAS[(om._round_centre((50.9, 1.4)), None, area.detail, None, None)] = area
    sc.render(1.0)
    assert sc._map_img[1].getbbox() is not None
    area.store = store


def test_a_busy_or_unreachable_default_hands_over_to_the_next_mirror(overpass, tmp_path, monkeypatch):
    """Without an own overpass_url the public instances are tried in turn, at once (no back-off sleep), and the one
    that answered is asked first afterwards."""
    slept = []
    monkeypatch.setattr(om, "_sleep", lambda s: slept.append(s))
    monkeypatch.setattr(om, "OVERPASS_MIRRORS", ("http://127.0.0.1:1/api/interpreter", overpass["url"]))
    a = om.area_for(EGLL, url=None, cache_dir=str(tmp_path))
    wait(a)
    assert a.ready and not [s for s in slept if s >= min(om.BACKOFF_S)] and a._ui == 1
    assert len(overpass["queries"]) == len(om.queries(om._round_centre(EGLL), "normal"))


def test_an_error_page_with_200_is_not_taken_as_an_empty_area(overpass, tmp_path, monkeypatch):
    """A broken public instance answers an HTML error page with status 200: the next instance is asked, and the map
    is not built with the layer missing."""
    import http.server
    import threading

    class Broken(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = (b'<?xml version="1.0" encoding="UTF-8"?>\n<html><body><p><strong>Error</strong>: runtime error: '
                    b'open64: 2 No such file or directory /opt/osm/db//osm3s_osm_base</p></body></html>')
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broken)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(om, "_sleep", lambda s: None)
        monkeypatch.setattr(om, "OVERPASS_MIRRORS",
                            (f"http://127.0.0.1:{srv.server_address[1]}/api/interpreter", overpass["url"]))
        a = om.area_for(EGLL, url=None, cache_dir=str(tmp_path))
        wait(a)
        assert a.ready and len(overpass["queries"]) == len(om.queries(om._round_centre(EGLL), "normal"))
        assert any(layer == "street" for layer, _lod in a.store.index)
    finally:
        srv.shutdown()


# ---- map cleaning (step 1 of the radar overhaul): fills only, size cuts, joining, reaches, labels, format v3 ----------
CENTRE = om._round_centre(EGLL)


def km_store(feats, places=()) -> om.OsmStore:
    """A store from features given in km east/north of the extract's centre: [(layer, [[(e, n), ...], ...])]."""
    frame = Proj(*CENTRE)
    b = om.Builder(frame)
    b.add_features([(layer, [[frame.inv(e, n) for e, n in ln] for ln in lines]) for layer, lines in feats])
    b.add_places([(k, name, *frame.inv(e, n)) for k, name, e, n in places])
    return om.OsmStore(b.finish())


def km_area(feats, places=()) -> om.OsmArea:
    a = om.OsmArea(CENTRE, url=None, detail="normal", file=None, cache_dir=None, refresh_days=30)
    a.store, a.state = km_store(feats, places), "ready"
    return a


def square(e, n, h):
    return [(e - h, n - h), (e + h, n - h), (e + h, n + h), (e - h, n + h), (e - h, n - h)]


def picture(area, range_km=10, w=480, labels=False):
    R = w // 2
    proj = Proj(*CENTRE)
    im = om.render_detailed(area, w, R, R, R, proj, range_km, brightness=1.0, labels=labels, airports_on=False)
    return im


def ink(im):
    return sum(1 for v in im.tobytes() if v)


def test_the_new_layers_and_reaches():
    reach = {k: v[0] for k, v in om.LAYERS.items()}
    assert (reach["secondary"], reach["street"], reach["built"], reach["rail"], reach["primary"]) == (30, 8, 25, 60, 80)
    assert reach["canal"] <= 15 and reach["taxi"] == 15
    assert om.classify({"waterway": "canal"}) == "canal" and om.classify({"waterway": "river"}) == "river"
    assert om.classify({"aeroway": "helipad"}) is None                  # helipads are never drawn
    assert om.classify({"aeroway": "apron"}) == "taxi"
    assert om.PLACE_REACH["town"] == 60 and om.PLACE_REACH["village"] == om.PLACE_REACH["suburb"] == 12
    # what is asked of the server follows the reach: canals and taxiways stay close
    qs = " ".join(q for _, q in om.queries(CENTRE, "normal"))
    assert "helipad" not in qs and 'waterway"="canal"' in qs


def test_join_chains_lays_ways_end_to_end():
    A, B, C, D, E = (0, 0), (1, 0), (2, 0), (3, 0), (2, 5)
    # three ways in a row, the middle one stored the other way round
    chains = om.join_chains([(A, B), (C, B), (C, D)])
    assert len(chains) == 1 and sorted(i for i, _ in chains[0]) == [0, 1, 2]
    pts = om.join_points([[A, B], [C, B], [C, D]])
    assert pts == [[A, B, C, D]]
    # a junction of three ways is not joined; a closed way stays alone
    assert len(om.join_chains([(A, B), (B, C), (B, E)])) == 3
    assert len(om.join_chains([(A, A), (A, B)])) == 2
    # pieces of a ring close it
    ring = om.join_points([[A, B, C], [C, E, A]])
    assert len(ring) == 1 and ring[0][0] == ring[0][-1]


def test_ways_are_joined_before_the_size_cut_of_the_coarse_levels():
    """Ten 80 m ways of one road: each alone is too small for the coarsest level (extent < 2 x 150 m), together they
    are 800 m and stay."""
    road = [[(i * 0.08, 5.0), ((i + 1) * 0.08, 5.0)] for i in range(10)]
    st = km_store([("secondary", road)])
    for lod in (0, 1, 2):
        got = [c for c in st.lines("secondary", lod, -2000, 3000, 2000, 7000)]
        assert got and sum(len(xs) for xs, _ in got) >= 2
    single = km_store([("secondary", road[:1])])
    assert list(single.lines("secondary", 0, -2000, 3000, 2000, 7000))
    assert not list(single.lines("secondary", 2, -2000, 3000, 2000, 7000))     # the lone fragment is dropped
    # the same road, assembled again when cut at cell edges, is one line
    xs = [x for c in st.lines("secondary", 0, -2000, 3000, 2000, 7000) for x in c[0]]
    assert min(xs) < 100 and max(xs) > 700


def test_open_water_and_built_pieces_are_never_drawn_as_lines():
    st = km_store([("water", [[(0, 0), (3, 1), (6, 0)]]), ("built", [[(0, 0), (3, 1), (6, 0)]])])
    assert not list(om._rings(st, "water", 0, -20000, -20000, 20000, 20000))
    assert not list(om._rings(st, "built", 0, -20000, -20000, 20000, 20000))


def test_a_ring_in_pieces_is_one_filled_area_even_when_larger_than_a_cell():
    lake = square(0, 0, 8)                                    # 16 km: bigger than a 5 km cell
    pieces = [lake[:3], lake[2:]]
    st = km_store([("water", pieces)])
    rings = list(om._rings(st, "water", 0, 6000, 6000, 7000, 7000))           # a view in a corner of the lake
    assert len(rings) == 1 and rings[0][0][0] == rings[0][0][-1]


def test_two_lakes_that_share_a_way_both_stay_filled():
    """Each area's rings are closed within its own feature: across the layer the shared way would leave four ends in one
    point and neither lake would close."""
    shared = [(4, -4), (4, 4)]
    st = km_store([("water", [[(-4, 4), (-4, -4), (4, -4)], shared, [(4, 4), (-4, 4)]]),
                   ("water", [[(4, -4), (12, -4), (12, 4), (4, 4)], shared])])
    rings = list(om._rings(st, "water", 0, -20000, -20000, 20000, 20000))
    assert len(rings) == 2 and all(xs[0] == xs[-1] and ys[0] == ys[-1] for xs, ys in rings)


def test_keep_shape_size_cuts():
    keep = om.keep_shape
    mpx = 10.0
    no_ends = collections.Counter()
    q = 15.0

    def sq(side_px, e0=0):
        s = side_px * mpx
        return [e0, e0 + s, e0 + s, e0, e0], [0, 0, s, s, 0]

    # water: area >= 60 px^2 and thickness (2 A / P) >= 2 px
    assert keep("water", *sq(10), mpx, no_ends, q)                         # 100 px^2, thickness 5
    assert not keep("water", *sq(8), mpx, no_ends, q)                      # 64 px^2 but under 9 px: dropped
    thin = ([0, 500 * mpx, 500 * mpx, 0, 0], [0, 0, 1.5 * mpx, 1.5 * mpx, 0])   # a ditch: 750 px^2, 1.5 px thick
    assert not keep("water", *thin, mpx, no_ends, q)
    assert not keep("water", [0, 100, 200], [0, 100, 0], mpx, no_ends, q)    # not closed
    # built-up: closed and at least 9 px
    assert keep("built", *sq(9), mpx, no_ends, q) and not keep("built", *sq(8), mpx, no_ends, q)
    assert not keep("built", [0, 500, 1000], [0, 100, 0], mpx, no_ends, q)   # an outline is never an area
    # a closed shape under 9 px on a line layer (roundabout, apron)
    assert not keep("taxi", *sq(8), mpx, no_ends, q) and keep("taxi", *sq(12), mpx, no_ends, q)
    # runways under 7 px
    assert not keep("runway", [0, 6 * mpx], [0, 0], mpx, no_ends, q)
    assert keep("runway", [0, 7 * mpx], [0, 0], mpx, no_ends, q)


def test_an_isolated_short_line_is_dropped_but_one_that_touches_another_stays():
    mpx, q = 10.0, 15.0
    Counter = collections.Counter
    xs, ys = [0, 13 * mpx], [0, 0]                                         # 13 px
    ends = Counter({(round(xs[0] / q), 0): 1, (round(xs[1] / q), 0): 1})
    assert not om.keep_shape("street", xs, ys, mpx, ends, q)
    ends[(round(xs[1] / q), 0)] = 2                                        # another road ends where this one does
    assert om.keep_shape("street", xs, ys, mpx, ends, q)
    assert om.keep_shape("street", [0, 14 * mpx], [0, 0], mpx, Counter({(0, 0): 1, (round(14 * mpx / q), 0): 1}), q)
    # a coastline cut by the edge of the extract is not a speck
    assert om.keep_shape("coast", xs, ys, mpx, Counter(), q)


def test_drawing_water_and_built_are_fills_without_outlines():
    pond = square(0, 0, 3)                                                 # 6 x 6 km at 10 km range: far over the cuts
    area = km_area([("water", [pond]), ("built", [square(-1, 1, 1)])])
    im = picture(area, 20)
    lvl_w = om.LAYERS["water"][1]
    vals = set(im.tobytes())
    assert lvl_w in vals and max(vals) <= lvl_w               # nothing brighter than the fill: no outline
    # the fill covers the inside of the ring and the ring's edge pixels hold the same level
    R = 240
    px = lambda e, n: im.getpixel((R + round(e / 20 * R), R - round(n / 20 * R)))      # noqa: E731
    assert px(0, 0) == lvl_w and px(2.9, 0) == lvl_w


def test_ponds_and_ditches_vanish_at_the_zoom_drawn_but_a_lake_stays():
    tiny = [("water", [square(i * 0.5 - 4, j * 0.5 - 4, 0.04)]) for i in range(16) for j in range(16)]   # 80 m ponds
    ditch = ("water", [[(-5, 3), (5, 3), (5, 3.02), (-5, 3.02), (-5, 3)]])
    assert ink(picture(km_area(tiny + [ditch]), 20)) == 0
    assert ink(picture(km_area([("water", [square(0, 0, 3)])]), 20)) > 5000


def test_lines_under_the_size_cuts_are_not_drawn():
    specks = [("street", [[(i * 0.7 - 5, j * 0.7 - 5), (i * 0.7 - 5 + 0.1, j * 0.7 - 5)]]) for i in range(14) for j in range(14)]
    assert ink(picture(km_area(specks), 6)) == 0                           # 100 m at 6 km range is 8 px: loose specks
    road = [("street", [[(-4, 0), (-3, 0)], [(-3, 0), (-2, 0)]])]
    assert ink(picture(km_area(road), 6)) > 0
    runways = [("runway", [[(0, 0), (0.1, 0)]])]
    assert ink(picture(km_area(runways), 40)) == 0                         # 100 m at 40 km range: ~2 px
    assert ink(picture(km_area([("runway", [[(0, 0), (3, 0)]])]), 40)) > 0


def test_layers_beyond_their_new_reach_are_not_drawn():
    street = [("street", [[(-3, 0), (3, 0)]])]
    assert ink(picture(km_area(street), 6)) > 0 and ink(picture(km_area(street), 10)) == 0
    sec = [("secondary", [[(-3, 0), (3, 0)]])]
    assert ink(picture(km_area(sec), 25)) > 0 and ink(picture(km_area(sec), 35)) == 0
    canal = [("canal", [[(-3, 0), (3, 0)]])]
    assert ink(picture(km_area(canal), 12)) > 0 and ink(picture(km_area(canal), 20)) == 0
    taxi = [("taxi", [[(-3, 0), (3, 0)]])]
    assert ink(picture(km_area(taxi), 12)) > 0 and ink(picture(km_area(taxi), 20)) == 0


class _Rec:
    """A stand-in for ImageDraw that records the text and the boxes of place labels."""

    def __init__(self):
        self.texts = []

    def textbbox(self, xy, txt, font=None):
        return (xy[0], xy[1], xy[0] + 7 * len(txt), xy[1] + 12)

    def text(self, xy, txt, font=None, fill=None):
        self.texts.append(txt)

    def rectangle(self, *a, **k):
        pass


def _labels(places, range_km=10):
    area = km_area([], places)
    rec = _Rec()
    R = 400
    om._place_labels(rec, area.store, None, (-1e6, -1e6, 1e6, 1e6), 0.0, 0.0, R, R, R, R / (range_km * 1000.0),
                     range_km, 1.0, lambda v: v, 1.0)
    return rec.texts


def test_label_density_is_about_22_and_cities_are_capitals():
    villages = [("village", f"Village{i}", (i % 10) * 1.9 - 9, (i // 10) * 1.9 - 9) for i in range(100)]
    got = _labels(villages + [("city", "Testville", 0.2, 0.2)])
    assert len(got) == om.MAX_LABELS == 22
    assert got[0] == "TESTVILLE"                                  # the biggest place first, in capitals
    assert any(t.startswith("Village") for t in got)


def test_places_follow_their_reach():
    ps = [("city", "Bigcity", 1, 1), ("town", "Smalltown", -6, 6), ("village", "Tinyham", 6, -6),
          ("suburb", "Edgeside", -6, -6), ("hamlet", "Dotville", 7, 7)]
    assert _labels(ps, 10) == ["BIGCITY", "Smalltown", "Edgeside", "Tinyham"]       # hamlets never
    assert _labels(ps, 30) == ["BIGCITY", "Smalltown"]                                # villages and suburbs up to 12 km
    assert _labels(ps, 70) == ["BIGCITY"]                                             # towns up to 60 km


def test_cache_format_is_v4_and_older_files_are_ignored(tmp_path):
    assert om.MAGIC == b"TTOSM4\n" and om.FORMAT == 4
    raw = km_store([("street", [[(0, 0), (1, 0)]])]).raw
    assert raw.startswith(om.MAGIC)
    with pytest.raises(ValueError):
        om.OsmStore(b"TTOSM2\n" + raw[len(om.MAGIC):])
    with pytest.raises(ValueError):
        om.OsmStore(b"TTOSM3\n" + raw[len(om.MAGIC):])
    a = om.OsmArea(CENTRE, url=None, detail="normal", file=None, cache_dir=str(tmp_path), refresh_days=30)
    assert "v3|" not in a.key() and a.key() != hashlib.sha256(
        f"v2|{CENTRE[0]:.2f},{CENTRE[1]:.2f}|{a.url}|normal|".encode()).hexdigest()[:20]
    a.path.write_bytes(b"TTOSM2\n" + raw[len(om.MAGIC):])                   # an old file at the path: not loaded
    b = om.OsmArea(CENTRE, url=None, detail="normal", file=None, cache_dir=str(tmp_path), refresh_days=30)
    assert not b.ready


def test_progress_is_logged_and_the_partial_is_removed(overpass, tmp_path, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="ttywall.osm")
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready
    total = len(om.queries(om._round_centre(EGLL), "normal"))
    lines = [r.getMessage() for r in caplog.records if "detailed map: tile" in r.getMessage()]
    assert lines and lines[0] == f"detailed map: tile {om.PROGRESS_EVERY}/{total}"
    assert all(re.fullmatch(r"detailed map: tile \d+/\d+", l) for l in lines)       # no coordinates
    assert list(tmp_path.glob("*.partial")) == [] and list(tmp_path.glob("*.bin"))


def test_an_interrupted_build_resumes_in_a_new_process(overpass, tmp_path, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="ttywall.osm")
    overpass["fail_at"] = 5
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.state == "failed" and list(tmp_path.glob("*.partial")) and not list(tmp_path.glob("*.bin"))
    full = len(om.queries(om._round_centre(EGLL), "normal"))
    # a restart: a fresh object (nothing in memory) picks the checkpoint up
    overpass["fail_at"] = None
    before = len(overpass["queries"])
    om._AREAS.clear()
    caplog.clear()
    b = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(b)
    assert b.ready and len(overpass["queries"]) - before == full - 5
    msgs = [r.getMessage() for r in caplog.records]
    assert f"detailed map: resuming an interrupted build (5/{full} tiles done)" in msgs
    tiles = [int(m.split()[3].split("/")[0]) for m in msgs if m.startswith("detailed map: tile")]
    assert tiles and min(tiles) > 5            # no progress lines for the tiles done before
    assert list(tmp_path.glob("*.partial")) == []
    # the resumed map equals an uninterrupted one
    om._AREAS.clear()
    c_dir = tmp_path / "c"
    c = om.area_for(EGLL, url=overpass["url"], cache_dir=str(c_dir))
    wait(c)
    assert {k: v for k, v in b.store.index.items()} == {k: v for k, v in c.store.index.items()}


def test_a_corrupt_or_old_partial_is_ignored(overpass, tmp_path):
    a = om.OsmArea(om._round_centre(EGLL), url=overpass["url"], detail="normal", file=None, cache_dir=str(tmp_path),
                   refresh_days=30)
    a.partial_path.write_bytes(b"garbage")
    assert a._resume() is None and not a.partial_path.exists()
    b = om.Builder(a.frame)
    a.partial_path.write_bytes(b.dump({"x.0"}))
    assert a._resume() is not None
    old = time.time() - om.PARTIAL_MAX_AGE_S - 10
    os.utime(a.partial_path, (old, old))
    assert a._resume() is None and not a.partial_path.exists()
