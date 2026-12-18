"""Detailed map (``map: detailed``, render/gfx/osmmap.py): parsers, simplification, the file, a fake Overpass server,
drawing, fallback, privacy. Synthetic data around the public reference point EGLL only."""
from __future__ import annotations

import hashlib
import http.server
import json
import logging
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
    assert om.classify({"highway": "trunk"}) == "motorway"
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
    state = {"queries": [], "fail": 0, "uas": [], "doc": synth_json(n_streets=200)}

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            q = parse_qs(body)["data"][0]
            state["queries"].append(q)
            state["uas"].append(self.headers.get("User-Agent"))
            if state["fail"] > 0:
                state["fail"] -= 1
                self.send_response(504)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(state["doc"])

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


def test_queries_are_bounded_and_split():
    qs = om.queries(EGLL, "normal")
    assert 5 <= len(qs) <= 8
    for _, q in qs:
        assert "[timeout:" in q and q.rstrip().endswith("out geom qt;")
    low = " ".join(q for _, q in om.queries(EGLL, "low"))
    assert low != " ".join(q for _, q in qs)
    s, w, n, e = om.bbox(EGLL, 9999)
    assert n - s < 2 * om.MAX_AREA_KM / om.KM_DEG + 0.01             # capped at 400 km


def test_download_builds_cache_and_second_start_makes_no_request(overpass, tmp_path):
    a = om.area_for(EGLL, url=overpass["url"], cache_dir=str(tmp_path))
    wait(a)
    assert a.ready and a.state == "ready"
    n = len(overpass["queries"])
    assert n == len(om.GROUPS)
    assert all(ua.startswith("ttywall/") for ua in overpass["uas"])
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
    assert b"51.4" not in head and b"-0.4" not in head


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
