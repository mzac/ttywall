"""Smooth map lines and the filled sea and lakes (step 5 of the radar overhaul, render/gfx/osmmap.py): rings assembled
from the coastline, never flooding land, lake islands, supersampled lines. Synthetic geometry only."""
from __future__ import annotations

import json
import time

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.test_osmmap import CENTRE, km_area, km_store, picture, square  # noqa: E402

from ttywall.render.gfx import osmmap as om  # noqa: E402
from ttywall.render.gfx.geo import Proj  # noqa: E402

H = 1000


def inside(poly, x, y):
    """Point in polygon (even-odd)."""
    c = False
    for i in range(len(poly) - 1):
        (x0, y0), (x1, y1) = poly[i], poly[i + 1]
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            c = not c
    return c


def total_area(rings):
    return sum(abs(om.ring_area(r)) for r in rings)


# ---- assembling rings ---------------------------------------------------------------------------------------------
def test_a_coast_across_the_box_fills_the_water_side_only():
    sea, isle = om.sea_rings([[(0, -3 * H), (0, 3 * H)]], H)           # going north: the water is on the right (east)
    assert len(sea) == 1 and not isle
    r = sea[0]
    assert r[0] == r[-1] and om.ring_area(r) < 0                          # clockwise
    assert abs(total_area(sea) - 2 * H * H) < 1                           # the east half of a 2H x 2H box
    assert inside(r, 500, 0) and inside(r, 900, 900) and not inside(r, -500, 0) and not inside(r, -900, -900)


def test_a_coast_from_the_west_to_the_south_edge_closes_round_the_corner():
    # east along y = 0, then south: the land is north and east of it, the water the south-west corner
    sea, _ = om.sea_rings([[(-2 * H, 0), (-H // 2, 0), (-H // 2, -2 * H)]], H)
    assert len(sea) == 1 and abs(total_area(sea) - 500 * 1000) < 1
    r = sea[0]
    assert inside(r, -750, -500) and not inside(r, 500, -500) and not inside(r, -750, 500)
    assert (-H, -H) in r                                                  # the corner on the water's side is in the ring
    # the same coast run the other way round (west edge to the north edge round the land): the water is the rest
    sea, _ = om.sea_rings([[(-H // 2, -2 * H), (-H // 2, 0), (-2 * H, 0)]], H)
    assert len(sea) == 1 and abs(total_area(sea) - (4 * H * H - 500 * 1000)) < 1
    assert inside(sea[0], 500, -500) and inside(sea[0], -750, 500) and not inside(sea[0], -750, -500)


def test_a_strait_between_two_coasts_is_the_strip():
    sea, _ = om.sea_rings([[(-500, -2 * H), (-500, 2 * H)], [(500, 2 * H), (500, -2 * H)]], H)
    assert len(sea) == 1 and abs(total_area(sea) - 2 * H * 1000) < 1
    assert inside(sea[0], 0, 0) and not inside(sea[0], 800, 0) and not inside(sea[0], -800, 0)


def test_islands_and_enclosed_water_are_rings_of_their_own():
    ccw = [(-100, -100), (100, -100), (100, 100), (-100, 100), (-100, -100)]
    sea, isle = om.sea_rings([ccw], H)
    assert not sea and len(isle) == 1                                     # an island: land inside, no sea implied
    sea, isle = om.sea_rings([ccw[::-1]], H)
    assert len(sea) == 1 and not isle                                     # clockwise: water inside (an enclosed bay)


def test_an_island_beside_a_coast_is_a_hole_of_the_sea():
    isle = [(100, 100), (300, 100), (300, 300), (100, 300), (100, 100)]
    sea, isl = om.sea_rings([[(0, -2 * H), (0, 2 * H)], isle], H)
    assert len(sea) == 1 and len(isl) == 1 and inside(isl[0], 200, 200)


def test_a_coast_that_stops_inside_the_box_gives_no_sea():
    """A gap in the data (a tile or a way missing): guessing the rest would flood land."""
    assert om.sea_rings([[(0, -3 * H), (0, 200)]], H) == ([], [])
    assert om.sea_rings([[(0, -3 * H), (0, 0)], [(0, 100), (0, 3 * H)]], H) == ([], [])


def test_coasts_in_the_wrong_order_give_no_sea():
    # both have the water on the east and the land between them on the right of the second: it cannot be
    assert om.sea_rings([[(-500, -2 * H), (-500, 2 * H)], [(500, -2 * H), (500, 2 * H)]], H) == ([], [])


def test_a_coast_wholly_outside_the_box_is_ignored():
    sea, isle = om.sea_rings([[(5 * H, -3 * H), (5 * H, 3 * H)]], H)
    assert (sea, isle) == ([], [])


def test_a_closed_ring_that_starts_inside_the_box_and_leaves_it_is_one_run():
    # a counter-clockwise land mass that covers the box's west part: start of its ring lies inside the box
    land = [(-500, 0), (-500, 600), (-2 * H, 600), (-2 * H, -600), (-500, -600), (-500, 0)]
    sea, isle = om.sea_rings([land], H)
    assert len(sea) == 1 and not isle
    assert inside(sea[0], 800, 0) and inside(sea[0], 0, 900) and not inside(sea[0], -800, 0)


def test_directed_chains_join_only_head_to_tail():
    a, b, c = (0, 0), (10, 0), (20, 0)
    assert om.directed_chains([[a, b], [b, c]]) == [[a, b, c]]
    assert sorted(len(ch) for ch in om.directed_chains([[a, b], [c, b]])) == [2, 2]    # the second runs the other way
    d = (10, 10)
    assert len(om.directed_chains([[a, b], [b, c], [b, d]])) == 3                       # a fork joins nothing


def test_a_very_large_coast_is_not_assembled():
    line = [(0, -3 * H), (0, 3 * H)]
    assert om.sea_rings([line], H, max_points=1) == ([], [])


def test_assembly_of_a_detailed_coast_is_fast_and_exact():
    pts = [(int(300 * ((i % 2) * 2 - 1)), i * 30 - 150_000) for i in range(10_001)]       # 10 000 zigzag points
    t = time.perf_counter()
    sea, _ = om.sea_rings([pts], 100_000)
    assert time.perf_counter() - t < 1.0
    assert len(sea) == 1 and sea[0][0] == sea[0][-1]


def test_the_box_is_inside_what_was_downloaded():
    frame = Proj(*CENTRE)
    h = om.coast_half(frame, 1.0)
    assert 0.9 * 150_000 < h < 150_000
    assert om.coast_half(frame, 1.5) > h


# ---- in the file and in the picture --------------------------------------------------------------------------------
def coast_km(pts):
    return ("coast", [pts])


def test_the_file_holds_the_sea_and_a_broken_coast_holds_none():
    ok = km_store([coast_km([(0, -200), (0, 200)])])
    has_sea = lambda st: any(layer.startswith("sea") for layer, _lod in st.index)      # noqa: E731
    assert has_sea(ok)
    assert not has_sea(km_store([coast_km([(0, -200), (0, 5)])]))                  # ends inside the box: lines only
    assert not has_sea(km_store([("street", [[(0, 0), (1, 0)]])]))


def test_sea_fills_the_water_side_of_a_coast_and_never_the_land():
    area = km_area([coast_km([(0, -200), (0, 200)])])        # the water is east of it
    R = 240
    im = picture(area, 20)
    px = lambda e, n: im.getpixel((R + round(e / 20 * R), R - round(n / 20 * R)))      # noqa: E731
    sea = om.LAYERS["sea"][1]
    assert px(10, 0) == sea and px(10, 15) == sea and px(10, -15) == sea
    assert px(-10, 0) == 0 and px(-10, 15) == 0 and px(-10, -15) == 0
    assert max(im.crop((0, 0, R - 3, 2 * R)).tobytes()) == 0                          # nothing at all west of the line
    assert max(im.tobytes()) == om.LAYERS["coast"][1]                                 # the coast line stays the brightest


def test_a_broken_coast_stays_a_line():
    area = km_area([coast_km([(0, -200), (0, 5)])])
    im = picture(area, 20)
    assert max(im.tobytes()) == om.LAYERS["coast"][1]
    assert set(im.tobytes()) - {0} <= set(range(1, om.LAYERS["coast"][1] + 1))
    R = 240
    assert im.getpixel((R + 150, R - 100)) == 0 and im.getpixel((R - 150, R + 100)) == 0   # no water on either side


def test_islands_of_the_sea_are_land():
    isle = [(-2, -2), (-2, 2), (2, 2), (2, -2), (-2, -2)]                              # counter-clockwise: land inside
    area = km_area([("coast", [[(-5, -200), (-5, 200)], isle[::-1]])])
    R = 240
    im = picture(area, 20)
    px = lambda e, n: im.getpixel((R + round(e / 20 * R), R - round(n / 20 * R)))      # noqa: E731
    assert px(8, 8) == om.LAYERS["sea"][1] and px(0, 0) == 0                        # the island is not water
    assert px(-8, 0) == 0                                                           # nor is the land beyond the coast


def test_lake_islands_are_not_lake():
    lake, isle = square(0, 0, 6), square(0, 0, 2)
    area = km_area([("water", [lake]), ("hole", [isle])])
    R = 240
    im = picture(area, 20)
    px = lambda e, n: im.getpixel((R + round(e / 20 * R), R - round(n / 20 * R)))      # noqa: E731
    assert px(4, 0) == om.LAYERS["water"][1] and px(0, 0) == 0 and px(-4, 4) == om.LAYERS["water"][1]


def test_inner_members_of_a_relation_become_holes():
    el = {"type": "relation", "id": 1, "tags": {"natural": "water"}, "members": [
        {"type": "way", "role": "outer", "geometry": [{"lat": 0.0, "lon": 0.0}, {"lat": 0.0, "lon": 1.0},
                                                       {"lat": 1.0, "lon": 1.0}, {"lat": 0.0, "lon": 0.0}]},
        {"type": "way", "role": "inner", "geometry": [{"lat": 0.2, "lon": 0.5}, {"lat": 0.2, "lon": 0.6},
                                                       {"lat": 0.3, "lon": 0.6}, {"lat": 0.2, "lon": 0.5}]}]}
    feats, _ = om.parse_osm(json.dumps({"elements": [el]}).encode())
    assert [(layer, len(lines)) for layer, lines in feats] == [("water", 1), ("hole", 1)]
    xml = (b'<osm><node id="1" lat="0" lon="0"/><node id="2" lat="0" lon="1"/><node id="3" lat="1" lon="1"/>'
           b'<node id="4" lat="0.2" lon="0.5"/><node id="5" lat="0.2" lon="0.6"/><node id="6" lat="0.3" lon="0.6"/>'
           b'<way id="10"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/></way>'
           b'<way id="11"><nd ref="4"/><nd ref="5"/><nd ref="6"/><nd ref="4"/></way>'
           b'<relation id="20"><tag k="natural" v="water"/><member type="way" ref="10" role="outer"/>'
           b'<member type="way" ref="11" role="inner"/></relation></osm>')
    feats, _ = om.parse_osm(xml)
    assert sorted(layer for layer, _ in feats) == ["hole", "water"]


# ---- smooth lines ---------------------------------------------------------------------------------------------------
def diagonal():
    return km_area([("motorway", [[(-9, -3), (9, 4)]])])


def test_lines_are_anti_aliased_within_the_ramp(monkeypatch):
    im = picture(diagonal(), 20)
    levels = set(im.tobytes())
    top = om.LAYERS["motorway"][1]
    assert len(levels - {0}) >= 3 and max(levels) <= top               # many in-between levels, none brighter than the line
    monkeypatch.setattr(om, "SUPERSAMPLE", 1)
    plain = set(picture(diagonal(), 20).tobytes())
    assert len(plain - {0}) <= 2                                       # without it: the line is all one level


def test_a_picture_too_large_is_drawn_at_one_size(monkeypatch):
    monkeypatch.setattr(om, "MAX_SS_PIXELS", 10)
    assert len(set(picture(diagonal(), 20).tobytes()) - {0}) <= 2


def test_supersampling_keeps_the_picture_size_and_the_lines_where_they_were():
    big = picture(diagonal(), 20)
    assert big.size == (480, 480)
    R = 240
    # the line passes the centre at about (0, 0.5 km): ink around it, none far from it
    assert max(big.crop((R - 6, R - 12, R + 6, R + 4)).tobytes()) > 0
    assert max(big.crop((R + 100, R + 100, R + 140, R + 140)).tobytes()) == 0


def test_a_way_that_goes_out_and_back_is_no_gap():
    spike = [(100, 100), (200, 100), (100, 100)]                        # a degenerate closed way inside the box
    sea, isle = om.sea_rings([[(0, -3 * H), (0, 3 * H)], spike], H)
    assert len(sea) == 1 and not isle


def test_the_sea_is_not_filled_where_the_picture_is_larger_than_its_box():
    """A fill that ends at the edge of its box inside the picture would show a hard edge: the coastline alone is drawn."""
    area = km_area([coast_km([(0, -400), (0, 400)])])
    assert area.store.sea_half > 100_000
    sea = om.LAYERS["sea"][1]
    assert sea in set(picture(area, 20).tobytes())
    assert sea not in set(picture(area, 150).tobytes())                    # 157 km: beyond the 143 km box


def test_relations_are_asked_for_with_their_members():
    """``out tags geom`` leaves a relation without members: the multipolygon lakes came back empty."""
    rel = [q for _, q in om.queries(CENTRE, "normal") if "rel[" in q]
    assert rel
    for q in rel:
        ways, _, rels = q.partition("rel[")
        assert "way[" not in rels and "node[" not in rels
        assert rels.rstrip().endswith("out body geom qt;")
        assert "out body" not in ways and (not ways.count("way[") or "out tags geom qt;" in ways)
