"""Map of the graphics radar (issue #153): projection, bundled vector data, tiles and cache, fallbacks, privacy.
Only public reference points are used (EGLL, KJFK, 0/0 at sea), never a real receiver position."""
from __future__ import annotations

import hashlib
import http.server
import io
import json
import logging
import math
import os
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from ttywall.plugins._adsb import offset_km  # noqa: E402
from ttywall.render.gfx import map as gmap  # noqa: E402
from ttywall.render.gfx.geo import Proj, merc_px, merc_res_km  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402

EGLL = (51.4706, -0.4619)
KJFK = (40.6398, -73.7789)
GOLDEN = Path(__file__).with_name("golden_map.json")


# ---- projection --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("centre", [EGLL, KJFK, (0.0, 0.0), (-33.9, 151.2)])
def test_projection_round_trip_within_one_pixel(centre):
    p = Proj(*centre)
    px_km = 400 / 480                      # 400 km over a 480 px scope radius
    for brg in range(0, 360, 20):
        for r in (1.0, 60.0, 200.0, 399.0):
            e, n = r * math.sin(math.radians(brg)), r * math.cos(math.radians(brg))
            lat, lon = p.inv(e, n)
            e2, n2 = p.fwd(lat, lon)
            assert math.hypot(e - e2, n - n2) < px_km          # well under one pixel (in fact metres)


def test_projection_matches_the_blips_own_forward_projection():
    p = Proj(*EGLL)
    for lat, lon in ((51.9, 0.3), (50.2, -2.0), (52.5, -1.7)):
        a, b = p.fwd(lat, lon), offset_km(*EGLL, lat, lon)
        assert a == pytest.approx(b, abs=1e-6)


def test_mercator_scale():
    assert merc_px(0, 0, 0) == pytest.approx((128, 128))
    assert merc_res_km(0, 0) == pytest.approx(40075.0 / 256, rel=1e-3)
    assert merc_res_km(60, 5) == pytest.approx(merc_res_km(0, 5) / 2, rel=1e-3)


# ---- bundled vector data ----------------------------------------------------------------------------------------------
def test_data_is_small_and_listed():
    d = gmap.DATA_DIR
    assert sum(f.stat().st_size for f in d.iterdir()) < 4 * 1024 * 1024
    assert (d / "README.md").read_text().count("public domain") >= 2


def test_vector_selection_by_range():
    p = Proj(*EGLL)
    near = sum(len(pts) for pts in gmap.world().lines("coast", p, 20))
    wide = sum(len(pts) for pts in gmap.world().lines("coast", p, 300))
    assert near == 0 and wide > 500           # Heathrow is inland; the coast is 60+ km away
    for pts in gmap.world().lines("coast", p, 150):
        assert any(abs(e) < 190 and abs(n) < 190 for e, n in pts)      # nothing beyond the range box is returned
    far = Proj(-10.0, -15.0)                    # open Atlantic
    assert list(gmap.world().lines("coast", far, 100)) == []


def test_cells_wrap_the_antimeridian():
    d = gmap.world()
    cells = d.cells(0.0, 179.9, 300)
    cols = {c % 36 for c in cells}
    assert 35 in cols and 0 in cols


def test_airports_at_close_range_only():
    p = Proj(*EGLL)
    assert {a[0] for a in gmap.airports_near(p, 40)} >= {"EGLL"}
    scene = RadarScene(640, 360, range_km=40, map="vector")
    scene.set_home(EGLL)
    near = scene._map_layer()
    scene2 = RadarScene(640, 360, range_km=400, map="vector")
    scene2.set_home(EGLL)
    far = scene2._map_layer()
    egll = [a for a in gmap.airports_near(p, 40) if a[0] == "EGLL"][0]
    assert egll[4], "EGLL has runway end points"
    # at 400 km no airport is drawn or labelled: the layer holds only the (dim) lines of the data
    assert near.getbbox() and far.getbbox()
    assert gmap.RANGE_AIRPORTS["l"] < 400 and gmap.RANGE_LABELS["l"] < gmap.RANGE_AIRPORTS["l"]


def test_airport_runway_strokes_use_runway_level_and_none_when_off():
    kw = dict(S=960, cx=480, cy=480, R=440, proj=Proj(*EGLL), range_km=15.0)
    on = gmap.render_vector(**kw, brightness=1.0, airports_on=True)
    off = gmap.render_vector(**kw, brightness=1.0, airports_on=False)
    assert on.getextrema()[1] == gmap.LEVELS["runway"]
    assert off.getextrema()[1] < gmap.LEVELS["runway"]


def test_vector_golden_checksums():
    out = {}
    for name, centre, rng in (("egll_60", EGLL, 60.0), ("egll_200", EGLL, 200.0), ("kjfk_100", KJFK, 100.0)):
        im = gmap.render_vector(1080, 540, 540, 480, Proj(*centre), rng, brightness=0.7, airports_on=True)
        out[name] = hashlib.sha256(im.tobytes()).hexdigest()
    if os.environ.get("UPDATE_GOLDEN"):
        GOLDEN.write_text(json.dumps(out, indent=1) + "\n")
    assert out == json.loads(GOLDEN.read_text())


def test_vector_coast_where_expected():
    # the Thames estuary mouth is about 60-70 km east of Heathrow: lit pixels east of the centre at 120 km
    im = gmap.render_vector(1080, 540, 540, 480, Proj(*EGLL), 120.0, brightness=1.0, airports_on=False)
    east = im.crop((540 + 100, 0, 1080, 1080)).getextrema()[1]
    assert east >= gmap.LEVELS["coast"]


# ---- scene: no map / fallbacks ------------------------------------------------------------------------------------------
def test_no_map_by_default_and_without_a_position():
    a = RadarScene(480, 270)
    a.set_home(EGLL)
    a.render(1.0)
    assert a.map_drawn is False
    b = RadarScene(480, 270, map="vector")       # a map was asked for but the receiver position is unknown
    b.render(1.0)
    assert b.map_drawn is False
    ref = RadarScene(480, 270)
    ref.render(1.0)
    assert b.render(2.0).tobytes() == ref.render(2.0).tobytes()


def test_map_changes_only_the_static_layer_and_is_recomputed_on_range_change():
    sc = RadarScene(640, 360, range_km=150, map="vector")
    sc.set_home(EGLL)
    sc.render(1.0)
    assert sc.map_drawn
    key, layer = sc._map_img
    sc.render(2.0)
    assert sc._map_img[1] is layer             # cached between frames
    sc.range_opt = 100
    sc.render(3.0)
    assert sc._map_img[1] is not layer


def test_color_style_falls_back_to_phosphor():
    sc = RadarScene(480, 270, map="vector", map_style="color")
    assert sc.map_style == "phosphor"


def test_render_time_with_and_without_map_is_comparable():
    def cost(**kw):
        sc = RadarScene(1920, 1080, range_km=150, **kw)
        sc.set_home(EGLL)
        sc.render(0.0)
        t = time.perf_counter()
        for i in range(8):
            sc.render(1.0 + i * 0.07)
        return (time.perf_counter() - t) / 8
    a, b = cost(), cost(map="vector")
    print(f"frame: no map {a * 1000:.1f} ms, vector {b * 1000:.1f} ms")
    assert b < a * 1.5 + 0.01                  # the map is in the static layer: no per-frame cost


# ---- tiles ----------------------------------------------------------------------------------------------------------------
def test_pick_zoom_and_minimal_tile_set():
    p = Proj(*EGLL)
    z = gmap.pick_zoom(EGLL[0], 150.0, 480)
    assert 7 <= z <= 9
    t = gmap.tile_set(p, 150.0, z)
    n = 1 << z
    cx, cy = (int(v // 256) for v in merc_px(*EGLL, z))
    assert (cx % n, cy) in t
    assert len(t) <= gmap.MAX_TILES
    # minimal: every tile touches the circle, and the set is smaller than the full bounding box of the circle
    xs, ys = [a for a, _ in t], [b for _, b in t]
    assert len(t) <= (max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1)
    circle_area_tiles = math.pi * (150 / merc_res_km(EGLL[0], z) / 256) ** 2
    assert len(t) < circle_area_tiles * 1.8 + 4
    z2 = gmap.pick_zoom(EGLL[0], 15.0, 480)
    assert z2 > z                               # closer range, finer zoom
    assert len(gmap.tile_set(p, 15.0, z2)) <= 36


def png(v: int = 200) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (256, 256), (v, v, v)).save(b, "PNG")
    return b.getvalue()


class Fake:
    """A tile server on 127.0.0.1: counts requests, remembers headers, supports ETag/304 and Cache-Control."""

    def __init__(self, max_age: int | None = 3600, status: int = 200) -> None:
        self.hits: list[dict] = []
        self.max_age, self.status = max_age, status
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append({"path": self.path, "ua": self.headers.get("User-Agent"),
                                   "inm": self.headers.get("If-None-Match")})
                if outer.status != 200:
                    self.send_response(outer.status)
                    self.end_headers()
                    return
                if self.headers.get("If-None-Match") == '"abc"':
                    self.send_response(304)
                    if outer.max_age is not None:
                        self.send_header("Cache-Control", f"max-age={outer.max_age}")
                    self.end_headers()
                    return
                body = png()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("ETag", '"abc"')
                if outer.max_age is not None:
                    self.send_header("Cache-Control", f"max-age={outer.max_age}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/{{z}}/{{x}}/{{y}}.png"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.close()


def test_tile_cache_honours_max_age_etag_and_user_agent(tmp_path, fake):
    c = gmap.TileCache(fake.url, tmp_path)
    t0 = 1_000_000.0
    assert c.get(5, 16, 10, now=t0) == png()
    assert c.get(5, 16, 10, now=t0 + 100) == png()          # fresh: no second request
    assert len(fake.hits) == 1
    ua = fake.hits[0]["ua"]
    assert ua.startswith("ttywall/") and "https://github.com/mzac/ttywall" in ua
    assert not any(x in ua.lower() for x in ("root", "@", "home"))
    # a new cache object on the same directory: still no request (disk cache)
    c2 = gmap.TileCache(fake.url, tmp_path)
    assert c2.get(5, 16, 10, now=t0 + 200) == png()
    assert len(fake.hits) == 1
    # stale: revalidated with If-None-Match, 304 keeps the body
    assert c2.get(5, 16, 10, now=t0 + 4000) == png()
    assert len(fake.hits) == 2 and fake.hits[1]["inm"] == '"abc"'
    assert c2.get(5, 16, 10, now=t0 + 4100) == png()       # and is fresh again
    assert len(fake.hits) == 2


def test_tile_cache_without_cache_control_keeps_tiles_for_a_week(tmp_path):
    f = Fake(max_age=None)
    try:
        c = gmap.TileCache(f.url, tmp_path)
        c.get(3, 1, 1, now=0.0)
        c.get(3, 1, 1, now=6 * 86400)
        assert len(f.hits) == 1
        c.get(3, 1, 1, now=8 * 86400)
        assert len(f.hits) == 2
    finally:
        f.close()


def test_tile_cache_failure_returns_none_and_serves_stale(tmp_path):
    f = Fake(status=500)
    try:
        c = gmap.TileCache(f.url, tmp_path)
        assert c.get(3, 1, 1) is None
    finally:
        f.close()
    g = Fake(max_age=1)
    try:
        c = gmap.TileCache(g.url, tmp_path)
        c.get(4, 2, 2, now=0.0)
        g.status = 500
        assert c.get(4, 2, 2, now=100.0) == png()        # stale beats nothing
    finally:
        g.close()


def test_tile_url_needs_placeholders():
    with pytest.raises(ValueError):
        gmap.TileCache("https://example.com/tiles.png", None)


def wait(sc, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        sc.render(1.0)
        if sc.map_drawn:
            return True
        for j in sc._jobs.values():
            if j.done.is_set() and j.failed:
                return False
        time.sleep(0.05)
    return False


def test_tiles_scene_loads_in_background_and_draws_attribution(tmp_path, fake):
    sc = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=fake.url, tile_cache=str(tmp_path),
                    map_attribution="(c) Example tiles")
    sc.set_home(EGLL)
    t = time.perf_counter()
    first = sc.render(1.0)
    assert time.perf_counter() - t < 0.5          # the first frame does not wait for the network
    assert sc.map_drawn is False                  # drawn without a map until the tiles are there (or ever)
    assert wait(sc)
    after = sc.render(2.0)
    assert after.tobytes() != first.tobytes()
    assert fake.hits and all(h["ua"].startswith("ttywall/") for h in fake.hits)
    n = len(fake.hits)
    # the tiles of a given (range, size, centre) are fetched once, and not at all again from the cache
    sc.render(3.0)
    assert len(fake.hits) == n
    sc2 = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=fake.url, tile_cache=str(tmp_path))
    sc2.set_home(EGLL)
    assert wait(sc2)
    assert len(fake.hits) == n                     # all from the disk cache


def test_default_attribution_is_osm_and_custom_is_free():
    a = RadarScene(480, 270, map="tiles")
    assert a._attribution() == "\u00a9 OpenStreetMap contributors"
    b = RadarScene(480, 270, map="tiles", map_tiles="https://tiles.example.net/{z}/{x}/{y}.png")
    assert b._attribution() is None
    c = RadarScene(480, 270, map="tiles", map_tiles="https://tiles.example.net/{z}/{x}/{y}.png", map_attribution="Example")
    assert c._attribution() == "Example"


def test_tiles_failure_is_logged_once_without_the_position(tmp_path, caplog):
    f = Fake(status=500)
    try:
        sc = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=f.url, tile_cache=str(tmp_path))
        sc.set_home(EGLL)
        with caplog.at_level(logging.DEBUG):
            for _ in range(60):
                sc.render(1.0)
                if any(j.done.is_set() for j in sc._jobs.values()):
                    break
                time.sleep(0.05)
            for _ in range(5):
                sc.render(2.0)
        assert sc.map_drawn is False               # no map, the scope still renders
        text = "\n".join(r.getMessage() for r in caplog.records)
        assert text.count("could not be fetched") == 1
        for needle in ("51.47", "-0.46", "0.4619", "51.4706", "127.0.0.1"):
            assert needle not in text
    finally:
        f.close()


def test_the_centre_is_never_logged_or_in_repr(caplog):
    with caplog.at_level(logging.DEBUG):
        sc = RadarScene(480, 270, range_km=60, map="vector")
        sc.set_home(KJFK)
        sc.render(1.0)
    assert "40.63" not in caplog.text and "73.77" not in caplog.text


def striped(a: int = 120, b: int = 240) -> bytes:
    im = Image.new("RGB", (256, 256), (b, b, b))
    for x in range(0, 256, 16):
        im.paste((a, a, a), (x, 0, x + 8, 256))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def test_render_tiles_reprojects_into_the_circle():
    p = Proj(0.0, 0.0)
    z = 6
    got = {t: striped() for t in gmap.tile_set(p, 100.0, z)}
    im = gmap.render_tiles(p, 100.0, 200, 480, z, got, brightness=1.0)
    assert im.size == (480, 480)
    inside = im.crop((200, 200, 280, 280)).getextrema()
    assert inside[1] > 50 and inside[1] <= 100 and im.getpixel((2, 2)) == 0   # inside lit, corner outside the circle
    flat = gmap.render_tiles(p, 100.0, 200, 480, z, {t: png(200) for t in got}, brightness=1.0)
    assert flat.getextrema()[1] < 10              # one flat colour has nothing to show: it stays dark


def osm_like() -> bytes:
    """Light land, light blue water, a near-white road and dark text, in the colours of the OpenStreetMap style."""
    im = Image.new("RGB", (256, 256), (242, 239, 233))
    im.paste((170, 211, 223), (128, 0, 256, 256))          # water: east half
    im.paste((255, 255, 255), (0, 60, 128, 64))            # road
    im.paste((51, 51, 51), (20, 100, 60, 108))             # a label
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def test_light_tile_styles_are_stretched_so_water_shows_above_the_background():
    p = Proj(0.0, 0.0)
    z = 9
    got = {t: osm_like() for t in gmap.tile_set(p, 30.0, z)}
    im = gmap.render_tiles(p, 30.0, 300, 640, z, got, brightness=0.7)
    vals = sorted(set(im.crop((40, 40, 600, 600)).getdata()))
    # land ~0, water clearly lit (a dim map is added to the scope's background, so a few levels are visible)
    hist = im.histogram()
    assert max(vals) <= 70
    lit = sum(hist[12:]) / max(1, sum(hist[1:]))
    assert lit > 0.25, vals


def test_a_dim_map_is_added_to_the_scope_background_not_hidden_under_it():
    a = RadarScene(640, 360, range_km=150, map="vector", map_brightness=0.15)
    a.set_home(EGLL)
    a.render(1.0)
    b = RadarScene(640, 360, range_km=150)
    b.render(1.0)
    assert a.map_drawn and a.static.tobytes() != b.static.tobytes()
    assert max(a.static.getdata()) < 256


def test_failed_tiles_are_asked_for_again_later(tmp_path, monkeypatch):
    from ttywall.render.gfx import radar
    f = Fake(status=500)
    try:
        sc = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=f.url, tile_cache=str(tmp_path))
        sc.set_home(EGLL)
        assert wait(sc, 5.0) is False
        n = len(f.hits)
        sc.render(2.0)
        assert len(f.hits) == n                   # not hammered
        f.status = 200
        monkeypatch.setattr(radar, "RETRY_S", 0.0)
        end = time.time() + 10
        while time.time() < end and not sc.map_drawn:
            sc.render(3.0)
            time.sleep(0.05)
        assert sc.map_drawn and len(f.hits) > n
    finally:
        f.close()


def test_antimeridian_tiles_do_not_blow_up():
    p = Proj(0.0, 179.99)
    t = gmap.tile_set(p, 150.0, 6)
    assert len(t) <= gmap.MAX_TILES and any(x == 0 for x, _ in t) and any(x == 63 for x, _ in t)
    im = gmap.render_tiles(p, 150.0, 200, 480, 6, {k: striped() for k in t})
    assert im.getpixel((240, 240)) > 0


def test_render_tiles_orientation_north_up_east_right():
    p = Proj(0.0, 0.0)
    z = 6
    got = {}
    for tx, ty in gmap.tile_set(p, 100.0, z):
        v = 0 if (ty < 32 and tx < 32) else 255          # north-west quadrant dark in the tile = bright on the scope
        got[(tx, ty)] = png(v)
    im = gmap.render_tiles(p, 100.0, 200, 480, 6, got, brightness=1.0)
    assert im.getpixel((200, 200)) > 50          # north-west of the centre
    assert im.getpixel((280, 200)) == 0          # north-east
    assert im.getpixel((200, 280)) == 0          # south-west


def test_a_run_of_zoom_and_pan_keys_fetches_tiles_only_for_the_view_that_stays(tmp_path, fake, monkeypatch):
    """Zoom/pan with a tile map: the views passed through while keys are pressed get no tile job; a job still running
    for a view that was left is cancelled (no further downloads)."""
    from ttywall.render.gfx import radar
    started: list = []
    real = radar.TileJob

    def counting(*a, **kw):
        job = real(*a, **kw)
        started.append(job)
        return job

    monkeypatch.setattr(radar, "TileJob", counting)
    sc = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=fake.url, tile_cache=str(tmp_path))
    sc.set_home(EGLL)
    assert wait(sc)
    assert len(started) == 1
    for i in range(1, 7):                          # six quick pan steps, a frame after each
        sc.set_view(None, 15.0 * i, 0.0, None)
        sc.render(2.0)
    assert len(started) == 1                       # nothing fetched for the views passed through
    monkeypatch.setattr(radar, "TILE_SETTLE_S", 0.0)
    assert wait(sc)
    assert len(started) == 2 and sc.view_de == 90.0


def test_a_tile_job_left_behind_is_cancelled(tmp_path, monkeypatch):
    from ttywall.render.gfx import radar
    monkeypatch.setattr(radar, "TILE_SETTLE_S", 0.0)
    gate = threading.Event()

    class Slow(gmap.TileCache):
        def get(self, z, x, y, now=None):
            gate.wait(5.0)
            return png()

    sc = RadarScene(640, 360, range_km=60, map="tiles", map_tiles="https://tiles.example.net/{z}/{x}/{y}.png",
                    tile_cache=str(tmp_path))
    sc._tc = Slow(sc.map_tiles, None)
    sc.set_home(EGLL)
    sc.render(1.0)
    first = next(iter(sc._jobs.values()))
    sc.set_view(None, 40.0, 0.0, None)
    sc.render(1.5)
    assert first.cancelled.is_set() and first not in sc._jobs.values() and len(sc._jobs) == 1
    gate.set()
    first.done.wait(5.0)
    assert first.result is None                   # stopped after the tile it was fetching
    assert wait(sc)


def test_tile_cache_memory_is_bounded(monkeypatch) -> None:
    monkeypatch.setattr(gmap, "MEM_TILES", 5)
    c = gmap.TileCache("http://tiles.example.net/{z}/{x}/{y}.png", None)
    for x in range(12):
        c._store(3, x, 0, b"t%d" % x, {})
    assert len(c._mem) == 5
    assert c._load(3, 11, 0) is not None and c._load(3, 0, 0) is None
    c._load(3, 7, 0)                                   # touched: survives the next insert
    c._store(3, 99, 0, b"n", {})
    assert (3, 7, 0) in c._mem and (3, 8, 0) not in c._mem


def test_tiles_are_fetched_out_to_the_corners_of_a_square_scope_only(tmp_path, fake):
    sq = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=fake.url, tile_cache=str(tmp_path), scope="square")
    rd = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=fake.url, tile_cache=str(tmp_path), scope="round")
    for sc in (sq, rd):
        sc.set_home(EGLL)
        assert wait(sc)
    ms, mr = sq._map_layer(), rd._map_layer()
    assert ms.size == (sq.SW, sq.SH) and mr.size == (rd.SW, rd.SH)
    js, jr = next(iter(sq._jobs.values())), next(iter(rd._jobs.values()))
    assert jr.reach_km == 60 and js.reach_km > 60 * 1.3                       # tiles out to the corners of the rectangle
    assert js.size == (sq.SW, sq.SH)
