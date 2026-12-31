"""adsb public feeds (opt-in) against a fake provider. Synthetic data only, the location is 0,0 or next to it; no
test ever talks to a live provider."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import math

import jsonschema
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from tests.plugins.harness import Harness, render, view_of
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError
from ttywall.plugins import _adsb as A
from ttywall.plugins import _adsb_public as P
from ttywall.plugins.adsb import AdsbPlugin
from ttywall.plugins.base import validate_options
from ttywall.render.term import LINUX_BLOCKS

PLANES = [
    {"hex": "a00001", "flight": "TST100 ", "lat": 0.2, "lon": 0.1, "alt_baro": 12000, "gs": 300, "track": 90,
     "seen": 1, "seen_pos": 1, "t": "B738", "r": "N0TEST", "rssi": -3.0, "dst": 999, "dir": 1, "r_dst": 999,
     "r_dir": 1},
    {"hex": "a00002", "flight": "TST200", "lat": 3.0, "lon": 3.0, "alt_baro": 30000},  # beyond the radius asked for
    {"hex": "a00003", "flight": "TST300", "lat": -0.1, "lon": -0.1, "alt_baro": "ground", "squawk": "7700"},
    {"hex": "a00004", "flight": "NOPOS"},
]


class Fake:
    def __init__(self) -> None:
        self.log: list[tuple[str, str, dict]] = []  # method, path, headers
        self.status = 200
        self.headers: dict[str, str] = {}
        self.body: object = {"ac": PLANES, "now": 1_800_000_000_000}
        self.raw: bytes | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.log.append((request.method, request.path, dict(request.headers)))
        if self.raw is not None:
            return web.Response(body=self.raw, status=self.status, headers=self.headers)
        return web.json_response(self.body, status=self.status, headers=self.headers)


@pytest.fixture
async def fake(monkeypatch):
    f = Fake()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", f.handle)
    srv = TestServer(app)
    await srv.start_server()
    base = str(srv.make_url("")).rstrip("/")
    monkeypatch.setattr(P, "PUBLIC", {k: dataclasses.replace(v, base=base) for k, v in P.PUBLIC.items()})
    monkeypatch.setattr(P, "_last", {})
    monkeypatch.setattr(P, "_blocked", {})
    yield f
    await srv.close()


@pytest.fixture
async def make(fake):
    made = []

    def build(secrets=None, interval=2.0, **config) -> Harness:
        config.setdefault("input", "adsb_fi")
        config.setdefault("aircraft_db", "off")
        h = Harness(AdsbPlugin(now=lambda: 1_800_000_000.0), config,
                    {"location": "0.0,0.0"} if secrets is None else secrets, interval=interval)
        made.append(h)
        return h

    yield build
    for h in made:
        await h.stop()


def test_never_the_default():
    assert AdsbPlugin.config_schema["properties"]["input"]["default"] == "aircraft_json"
    text = AdsbPlugin.config_schema["properties"]["input"]["description"]
    assert "third party" in text and "rounded" in text


def test_schema():
    validate_options(AdsbPlugin, {"id": "a", "type": "adsb", "input": "adsb_lol", "public_centre_rounding": 0.5})
    with pytest.raises(jsonschema.ValidationError):  # never finer than 0.1 degree
        validate_options(AdsbPlugin, {"id": "a", "type": "adsb", "input": "adsb_fi", "public_centre_rounding": 0.01})


def test_period_floors():
    assert P.period("adsb_fi", None, False) == 30
    assert P.period("adsb_fi", 2, False) == 10
    assert P.period("adsb_fi", 60, False) == 60
    assert P.period("adsb_lol", None, False) == 180  # 500 requests a day without a key
    assert P.period("adsb_lol", 2, True) == 10
    assert P.period("adsb_lol", None, True) == 30


def test_rounded_query():
    lat, lon, nm = P.rounded_query((0.04321, -0.04321), 50, 0.1)
    assert (lat, lon) == ("0.0000", "0.0000") and nm == 55  # enlarged by half the grid's diagonal (4.25 nm)
    assert P.rounded_query((0.0, 0.0), 50, 0.001) == ("0.0000", "0.0000", 55)
    assert P.rounded_query((0.04321, 0.0), 400, 0.1)[2] == 250


@pytest.mark.parametrize("lat0", [0.0, 60.0, -85.0])
def test_the_radius_does_not_tell_where_in_the_grid_cell_home_is(lat0):
    asked = set()
    for dlat in (-0.049, 0.0, 0.03, 0.049):
        for dlon in (-0.049, 0.0, 0.02, 0.049):
            home = (lat0 + dlat, dlon)
            lat, lon, nm = P.rounded_query(home, 50, 0.1)
            asked.add((lat, lon, nm))
            moved = math.hypot(*A.offset_km(*home, float(lat), float(lon))) / A.NM_KM
            assert nm >= 50 + moved  # and still covers what was asked for
    assert len(asked) == 1


@pytest.mark.parametrize("key,path", [("adsb_fi", "/api/v3/lat/0.0000/lon/0.0000/dist/55"),
                                      ("adsb_lol", "/v2/point/0.0000/0.0000/55")])
async def test_get_of_the_rounded_position_only(fake, make, key, path):
    h = make({"location": "0.04321,-0.04321"}, input=key)
    snap = await h.plugin.poll(h.ctx)
    assert [(m, p) for m, p, _ in fake.log] == [("GET", path)]
    acs = A.decode(snap.facts)
    assert [a.hex for a in acs] == ["a00003", "a00001"]  # far and position-less ones are dropped
    a = acs[1]
    assert 20 < a.dist_km < 30 and a.rssi == 0  # from lat/lon and the true home; not the provider's r_dst or rssi
    assert snap.facts["via"] == P.PUBLIC[key].via and snap.facts["period_s"] >= 30
    keys = {i.key: i for i in snap.items}
    assert keys["receiver/feed"].title.endswith("feed") and "emergency/a00003" in keys


async def test_adsb_lol_key_goes_in_a_header_and_only_there(fake, make):
    h = make({"location": "0,0", "token": "test-key"}, input="adsb_lol")
    await h.plugin.poll(h.ctx)
    assert fake.log[-1][2]["x-api-key"] == "test-key" and "test-key" not in fake.log[-1][1]
    P._last.clear()
    h2 = make({"location": "0,0", "token": "test-key"})
    await h2.plugin.poll(h2.ctx)
    assert "x-api-key" not in fake.log[-1][2]


async def test_location_is_required(fake, make):
    h = make({})
    with pytest.raises(ValueError, match="location"):
        await h.plugin.run(h.ctx)
    assert not fake.log


@pytest.mark.parametrize("status,body,headers", [
    (500, None, {}), (429, None, {"Retry-After": "7"}), (404, None, {}), (302, None, {"Location": "/elsewhere"}),
    (200, b"not json", {}), (200, b"[1]", {})])
async def test_errors_name_no_url_or_position(fake, make, caplog, status, body, headers):
    caplog.set_level(logging.DEBUG, logger="ttywall")
    fake.status, fake.raw, fake.headers = status, body, headers
    h = make({"location": "0.04321,-0.04321"})
    h.start()
    await h.until(lambda: any(s is SourceState.FAILED for s, _ in h.statuses))
    errors = " ".join(str(e) for _, e in h.statuses)
    for secret in ("0.04321", "0.0000", "/api/", "/lat/", "http:", "elsewhere"):
        assert secret not in errors
    ours = "".join(r.getMessage() for r in caplog.records if r.name.startswith("ttywall"))
    assert "0.04321" not in ours and "/lat/" not in ours
    assert "adsb.fi" in str(h.statuses[-1][1])
    assert len(fake.log) == 1 and not h.snaps  # backs off: no quick second request, no redirect followed


async def test_unreachable(fake, make, monkeypatch):
    monkeypatch.setattr(P, "PUBLIC", {k: dataclasses.replace(v, base="http://127.0.0.1:1") for k, v in P.PUBLIC.items()})
    h = make({"location": "0.04321,0"})
    with pytest.raises(ConnectionError) as e:
        await h.plugin.poll(h.ctx)
    assert str(e.value) == "cannot read the aircraft from adsb.fi" and e.value.__cause__ is None


async def test_429_honours_retry_after_and_blocks_test(fake, make):
    fake.status, fake.headers = 429, {"Retry-After": "600"}
    h = make()
    h.start()
    await h.until(lambda: bool(h.statuses))
    assert 590 < P.blocked_for("adsb_fi") <= 600
    h2 = make()
    with pytest.raises(ConnectionError, match="asked to wait"):
        await h2.plugin.test(h2.ctx)
    h2.start()  # a restarted or second instance waits too
    await h2.until(lambda: bool(h2.statuses))
    assert h2.statuses[-1][0] is SourceState.FAILED and len(fake.log) == 1


async def test_rejected_key_is_an_auth_error(fake, make):
    fake.status = 401
    h = make({"location": "0,0", "token": "test-key"}, input="adsb_lol")
    with pytest.raises(AuthError) as e:
        await h.plugin.poll(h.ctx)
    assert "test-key" not in str(e.value)
    assert P.blocked_for("adsb_lol") == 0  # a corrected key can be tried at once


async def test_a_slow_answer_keeps_the_source_fresh(fake, make, monkeypatch):
    monkeypatch.setattr(P, "MIN_PERIOD", 0.05)
    monkeypatch.setattr(P, "DEFAULT_PERIOD", 0.05)
    h = make(interval=0.02)
    h.start()
    await h.until(lambda: len(h.snaps) >= 1)
    gate = asyncio.Event()

    async def slow(*a):
        await gate.wait()
        raise ConnectionError("no answer")

    monkeypatch.setattr("ttywall.plugins.adsb.public_fetch", slow)
    await asyncio.sleep(0.2)
    n = len(h.statuses)
    await h.until(lambda: len(h.statuses) >= n + 3)
    assert h.statuses[-1][0] is SourceState.FRESH
    gate.set()
    await h.until(lambda: h.statuses[-1][0] is SourceState.FAILED)
    await asyncio.sleep(0.06)
    assert h.statuses[-1][0] is SourceState.FAILED  # the keep-alive ended with the request


async def test_run_keeps_fresh_between_requests_and_keeps_the_floor(fake, make, monkeypatch):
    h = make(interval=0.02)
    h.start()
    await h.until(lambda: len(h.statuses) >= 3)
    assert {s for s, _ in h.statuses} == {SourceState.FRESH} and len(h.snaps) == 1 and len(fake.log) == 1
    await h.stop()
    monkeypatch.setattr(P, "MIN_PERIOD", 0.05)
    monkeypatch.setattr(P, "DEFAULT_PERIOD", 0.05)
    monkeypatch.setattr(P, "_last", {})
    h = make(interval=0.02)
    h.start()
    await h.until(lambda: len(h.snaps) >= 3)


async def test_test_button(fake, make):
    h = make()
    msg = await h.plugin.test(h.ctx)
    assert msg.startswith("adsb.fi: 2 aircraft") and "rounded" in msg


async def test_widgets_show_the_attribution(fake, make):
    h = make(input="adsb_lol")
    snap = await h.plugin.poll(h.ctx)
    view = view_of(snap)
    assert snap.facts["licence"] == "ODbL" and snap.facts["credit_required"] is True     # #805
    for name, w, height in (("list", 80, 24), ("stats", 80, 12), ("radar", 80, 24), ("radar", 160, 45),
                            ("list", 40, 8)):
        out = render(AdsbPlugin.widgets[name]({}), view, w, height, LINUX_BLOCKS)
        assert "via adsb.lol (ODbL)" in out, (name, w, height)


def test_radar_picture_marks_the_watch_list_and_keeps_slow_fixes():
    pytest.importorskip("PIL")
    from ttywall.render.gfx.radar import RadarScene

    def facts(flags: int, **more) -> dict:
        return {"kind": "adsb", "units": "aviation", "range_auto_km": 100.0, "names": "a00001 TST100 B738 N0TEST",
                "tracks": [20.0, 20.0, 12000, 300, 90, 0, -1, 1.0, flags, 0], **more}

    for look in ("atc", "tracker", "phosphor"):
        pics = []
        for flags in (0, A.F_WATCH):
            sc = RadarScene(960, 540, look=look)
            sc.update(facts(flags), 1000.0)
            pics.append(sc.render(1001.0).tobytes())
        assert pics[0] != pics[1], look
    sc = RadarScene(960, 540)
    sc.update(facts(0, period_s=180.0, via="via adsb.lol (ODbL)"), 1000.0)
    assert not sc.tracks[0].coasting(1200.0) and sc._coast_s(10.0) > 180 and sc.via
    sc.render(1100.0)
    sc.update(facts(0), 1000.0)
    assert sc.tracks[0].coasting(1020.0) and sc._coast_s(10.0) == 30 and not sc.via
