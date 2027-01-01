"""ais plugin against the fake AIS-catcher (synthetic vessels only, observer at 0/0)."""

from __future__ import annotations

import asyncio
import json
import logging
import time

import jsonschema
import pytest

from tests.plugins.fakes.ais import KEY, NOW0, FakeAis, iso, vessel
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _ais as M
from ttywall.plugins import _aiscatcher as C
from ttywall.plugins.ais import AisPlugin
from ttywall.plugins.base import validate_options
from ttywall.render.term import LINUX


@pytest.fixture
async def fake():
    f = FakeAis()
    await f.start()
    yield f
    await f.stop()


class Run:
    def __init__(self, fake: FakeAis, secrets=None, **config) -> None:
        self.fake = fake
        self.t = [NOW0]
        self.plugin = AisPlugin(now=lambda: self.t[0])
        self.h = Harness(self.plugin, {"url": fake.url, **config}, secrets or {})

    async def poll(self):
        return await self.plugin.poll(self.h.ctx)

    async def tick(self, dt: float = 10.0):
        self.t[0] += dt
        self.fake.now += dt
        return await self.poll()


@pytest.fixture
async def run(fake):
    runs = []

    def make(secrets=None, **config) -> Run:
        r = Run(fake, secrets, **config)
        runs.append(r)
        return r

    yield make
    for r in runs:
        await r.h.sessions.close()


def keys(snap):
    return {i.key: i for i in snap.items}


def text_of(snap) -> str:
    return json.dumps(dict(snap.facts)) + repr(snap.items)


def listed(snap):
    return {v.label: v for v in M.vessels_of(snap.facts)}


def moves(snap):
    return [line.split("\t")[1:] for line in snap.facts["movements"].split("\n") if line]


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(AisPlugin.config_schema)
    ok = {"id": "a", "type": "ais", "url": "http://192.0.2.10:8100", "identity": "commercial", "hide": ["moored"],
          "watch": ["199000001", "class:passenger"], "api_key_env": "AIS_KEY", "interval": 10}
    validate_options(AisPlugin, ok)
    for bad in ({**ok, "identity": "some"}, {**ok, "hide": ["ships"]}, {**ok, "location": "0,0"},
                {**ok, "api_key": "x"}, {**ok, "interval": 2}, {**ok, "severity": {"watch": "loud"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AisPlugin, bad)
    assert AisPlugin.api == 1 and set(AisPlugin.secrets) == {"location", "api_key", "client_id", "client_secret"} and AisPlugin.default_interval == 10.0


async def test_healthy_vessels_are_facts_not_items(fake, run):
    snap = await run().poll()
    assert set(keys(snap)) == {"receiver/feed"}
    assert keys(snap)["receiver/feed"].severity == Severity.OK
    assert keys(snap)["receiver/feed"].detail == "6 vessels, 240 msg/min"
    f = snap.facts
    assert (f["count"], f["with_position"], f["under_way"], f["messages_per_min"], f["health"]) == (6, 6, 4, 240, "ok")
    assert f["nearest_name"] == "TEST FERRY 3" and f["nearest_nm"] == pytest.approx(0.58, abs=0.02)
    vs = listed(snap)
    assert list(vs)[0] == "TEST FERRY 3"  # nearest first
    cargo = vs["TEST CARGO 1"]
    assert (cargo.type, cargo.destination, cargo.eta, cargo.mmsi, cargo.length, cargo.flag) == \
        ("CGO", "TESTPORT", "24 Dec 06:00", "199000001", 130, "ZZ")
    assert not fake.violations


async def test_paging_and_poll_merge_and_full(fake, run):
    fake.page_size = 3
    r = run()
    assert (await r.poll()).facts["count"] == 6
    assert any("cursor=p_3" in q for _, q in fake.requests)
    fake.update(199000001, speed_kn=3.0)
    snap = await r.tick()
    assert snap.facts["count"] == 6 and listed(snap)["TEST CARGO 1"].speed == 3.0  # merged, nothing lost
    assert any("cursor=v_1_1" in q for _, q in fake.requests)
    del fake.vessels[199000002]
    fake.full_next = True
    assert (await r.tick()).facts["count"] == 5  # full replaces the table


async def test_gone_cursor_starts_again(fake, run):
    r = run()
    await r.poll()
    fake.gone_once = True
    fake.requests.clear()
    assert (await r.tick()).facts["count"] == 6
    vessels = [q for _, q in fake.requests if q.startswith("/api/v1/vessels")]
    assert "cursor=v_1_1" in vessels[0] and "cursor" not in vessels[1]


async def test_vessels_expire(fake, run):
    r = run(expire=60)
    await r.poll()
    assert (await r.tick(30)).facts["count"] == 6
    assert (await r.tick(60)).facts["count"] == 0
    fake.expire_s = 20  # the station's own, shorter limit wins
    r2 = run()
    await r2.poll()
    assert (await r2.tick(30)).facts["count"] == 0


async def test_positions_without_any_coordinate(fake, run, caplog):
    caplog.set_level(logging.DEBUG)
    # the observer 2 nm east of the station: distances are counted from the observer
    fake.events = [{"id": "evt_1_1", "time": iso(NOW0), "kind": "place_enter", "mmsi": 199000001, "name": "TEST CARGO 1",
                    "text": "TEST BASIN", "lat": 12.3456, "lon": 65.4321}]
    far = 2 * 1.852 / 111.195
    r = run(secrets={"location": f"0,{far:.6f}"}, watch=["199000001"], distress=True, safety_messages=True)
    snap = await r.poll()
    assert listed(snap)["TEST CARGO 1"].km == pytest.approx(1.65, abs=0.05)  # not the station's 1.3 nm
    blob = text_of(snap) + caplog.text
    for v in fake.vessels.values():
        for c in ("lat", "lon"):
            if v[c]:
                assert str(v[c])[:7] not in blob
    for word in ('"lat"', '"lon"', "12.345", "65.432", f"{far:.6f}"[:6]):
        assert word not in blob
    for t in snap.facts["tracks"][::M.STRIDE]:
        assert abs(t) < 100  # kilometres from the observer


async def test_without_distance_or_location_there_is_no_position(fake, run):
    for v in fake.vessels.values():
        v.pop("distance_nm"), v.pop("bearing_deg")
    snap = await run().poll()
    assert snap.facts["with_position"] == 0 and "nearest_nm" not in snap.facts
    assert all(v.km is None for v in M.vessels_of(snap.facts))


async def test_short_rows_of_a_limited_server(fake, run):
    fake.vessels = {199000009: {"mmsi": 199000009, "name": "TEST BRIEF", "class": "cargo", "transponder_type": "class_a",
                                "distance_nm": 1.0, "bearing_deg": 90, "length_m": 80, "beam_m": 12, "age_s": 3}}
    v = listed(await run().poll())["TEST BRIEF"]
    assert (v.length, v.beam, v.speed, v.status) == (80, 12, -1, -1)


async def test_text_from_the_air_is_cleaned(fake, run):
    fake.update(199000001, name="TEST\x1b[2J\nCARGO\t1 " + "X" * 60 + "\u2603@@", destination="A\r\x00B" * 20)
    snap = await run().poll()
    for v in M.vessels_of(snap.facts):
        assert len(v.label) <= 20 and len(v.destination) <= 20
        assert all(" " <= c <= "~" for c in v.label + v.destination)
    assert len(snap.facts["names"].split("\n")) == 6


async def test_identity_commercial(fake, run):
    snap = await run(identity="commercial", watch=["class:class_b"]).poll()
    blob = text_of(snap)
    for hidden in ("YACHT", "TSTY4", "SAIL 5", "FISHER", "199000004", "199000005", "199000006"):
        assert hidden not in blob
    labels = " | ".join(listed(snap))
    assert "pleasure craft #" in labels and "sailing vessel #" in labels and "fishing vessel #" in labels
    assert listed(snap)["TEST CARGO 1"].mmsi == "199000001"
    assert any(k.startswith("watch/n") for k in keys(snap))  # a class match of a nameless vessel
    fake.update(199000006, to_bow_m=12, to_stern_m=6)  # 18 m: a fishing vessel whose name is shown
    assert "TEST FISHER 6" in listed(await run(identity="commercial").poll())


async def test_identity_none_and_all_and_mmsi_column(fake, run):
    fake.events = [{"id": "evt_1_1", "time": iso(NOW0), "kind": "place_enter", "mmsi": 199000001, "name": "TEST CARGO 1",
                    "text": "TEST BASIN"}]
    snap = await run(identity="none").poll()
    blob = text_of(snap)
    for hidden in ("TEST CARGO", "TEST TANKER", "TEST FERRY", "TESTPORT", "NORTH PIER", "TST1", "199000"):
        assert hidden not in blob
    assert any(label.startswith("cargo ship #") for label in listed(snap))
    snap = await run(show_mmsi=False).poll()
    assert "TEST YACHT 4" in listed(snap) and "199000" not in text_of(snap)


async def test_per_run_number_stays(fake, run):
    r = run(identity="none")
    first = sorted(listed(await r.poll()))
    assert sorted(listed(await r.tick())) == first


async def test_hide_and_max_range(fake, run):
    assert (await run(hide=[]).poll()).facts["count"] == 8
    assert (await run(hide=["aton", "base_station", "moored", "class_b"]).poll()).facts["count"] == 4
    assert (await run(max_range=2).poll()).facts["count"] == 4
    assert (await run(max_range=2 * 1.852, units="metric").poll()).facts["count"] == 4


async def test_watch_appears_and_resolves_when_the_vessel_expires(fake, run):
    r = run(watch=["TEST CAR*", "class:passenger", "imo:1234567"], expire=60)
    k = keys(await r.poll())
    assert set(k) == {"receiver/feed", "watch/199000001", "watch/199000003"}
    assert k["watch/199000001"].severity == Severity.INFO and "1.3 nm away" in k["watch/199000001"].detail
    del fake.vessels[199000001]
    assert "watch/199000001" not in keys(await r.tick(90))
    # arrive_within: only inside the distance
    k = keys(await run(watch=["199000002", "199000003"], arrive_within=1, severity={"watch": "warn"}).poll())
    assert "watch/199000002" not in k and k["watch/199000003"].severity == Severity.WARN


async def test_distress_only_when_on(fake, run):
    fake.add(vessel(970000001, "SART TEST", 9.0, 9.0, **{"class": "sart_epirb"}, ship_type=None,
                    transponder_type="sart_epirb", nav_status="ais_sart_active"))
    assert not any(k.startswith("distress/") for k in keys(await run().poll()))
    snap = await run(distress=True, max_range=2).poll()  # never filtered away
    item = keys(snap)["distress/970000001"]
    assert item.severity == Severity.WARN and "may be a test" in item.detail
    assert M.vessels_of(snap.facts)[0].flags & M.F_DISTRESS


async def test_safety_messages_only_when_on_and_expire(fake, run):
    fake.events = [{"id": "evt_1_1", "time": iso(NOW0), "kind": "safety", "mmsi": 199000001,
                    "text": "TEST SECURITE\x1b[31m DRIFTING LOG", "lat": 1.0, "lon": 2.0}]
    assert not any(k.startswith("safety/") for k in keys(await run().poll()))
    r = run(safety_messages=True, safety_ttl=60)
    item = keys(await r.poll())["safety/evt_1_1"]
    assert item.severity == Severity.INFO and item.detail == "TEST CARGO 1: TEST SECURITE[31m DRIFTING LOG"
    assert "safety/evt_1_1" in keys(await r.tick(30))
    assert "safety/evt_1_1" not in keys(await r.tick(60))


async def test_movements(fake, run):
    r = run(expire=7200)
    assert moves(await r.poll()) == []  # what is there at the start is no arrival
    await r.tick(700)
    fake.update(199000003, speed_kn=6.0, nav_status="under_way_engine", age_s=0)
    assert moves(await r.tick()) == [["DEP", "TEST FERRY 3", "to NORTH PIER"]]
    # a cargo ship comes to anchor: an arrival, once
    fake.update(199000001, speed_kn=0.1, nav_status="at_anchor", age_s=0)
    await r.tick()
    got = moves(await r.tick(130))
    assert [m[:2] for m in got] == [["ARR", "TEST CARGO 1"], ["DEP", "TEST FERRY 3"]]
    fake.add(vessel(199000010, "TEST NEW 10", 1.0, 1.0, speed_kn=8.0))
    assert moves(await r.tick())[0][:2] == ["IN", "TEST NEW 10"]


async def test_mooring_is_an_arrival_even_when_moored_ships_are_hidden(fake, run):
    r = run(hide=["moored"], expire=7200)
    await r.poll()
    fake.update(199000001, speed_kn=0.0, nav_status="moored", age_s=0)
    snap = await r.tick()
    assert "TEST CARGO 1" not in listed(snap)
    assert moves(snap) == [["ARR", "TEST CARGO 1", "to TESTPORT"]]  # and no OUT


async def test_one_odd_speed_of_a_moored_ship_is_no_departure(fake, run):
    r = run(expire=7200)
    await r.poll()
    await r.tick(700)
    fake.update(199000003, speed_kn=1.4, age_s=0)
    for _ in range(17):
        snap = await r.tick()
    assert moves(snap) == []
    fake.update(199000003, speed_kn=0.0)
    assert moves(await r.tick()) == []


async def test_passing_ships_do_not_push_out_arrivals_and_names_follow(fake, run):
    r = run(expire=60, max_range=0)
    await r.poll()
    fake.update(199000001, speed_kn=0.0, nav_status="moored", age_s=0)
    await r.tick()
    for i in range(60):
        fake.add(vessel(199200000 + i, None, 1.0, 1.0, speed_kn=8.0, age_s=0))
    snap = await r.tick()
    assert ["ARR", "TEST CARGO 1", "to TESTPORT"] in moves(snap) and len(moves(snap)) == 51
    fake.update(199200000, name="TEST LATE NAME")  # the name comes minutes after the first position
    assert ["IN", "TEST LATE NAME", ""] in moves(await r.tick())


async def test_events_survive_a_failed_request(fake, run):
    r = run()
    await r.poll()
    fake.events = [{"id": "evt_1_1", "time": iso(NOW0), "kind": "place_enter", "mmsi": 199000001, "text": "TEST BASIN"}]
    fake.status["/api/v1/statistics"] = 500
    with pytest.raises(ConnectionError):
        await r.tick()
    fake.status.clear()
    assert moves(await r.tick()) == [["ARR", "TEST CARGO 1", "to TEST BASIN"]]


async def test_keys_hold_no_mmsi_that_is_not_shown(fake, run):
    fake.update(199000001, nav_status="ais_sart_active")
    snap = await run(show_mmsi=False, watch=["class:passenger"], distress=True).poll()
    assert "199000" not in text_of(snap)
    assert any(k.startswith("watch/n") for k in keys(snap)) and any(k.startswith("distress/n") for k in keys(snap))


def test_speed_must_hold_and_rest_must_be_long():
    r = {"speed": 0.0, "status": -1}
    m = M.Motion(False, 0.0, -1)
    assert m.step({**r, "speed": 4.0}, 700) == ""  # one fast report is not enough
    assert m.step(r, 750) == ""
    assert m.step({**r, "speed": 4.0}, 800) == "" and m.step({**r, "speed": 4.0}, 930) == "DEP"
    assert m.step(r, 1000) == "" and m.step(r, 1130) == "ARR"
    assert m.step({**r, "speed": 4.0}, 1200) == "" and m.step({**r, "speed": 4.0}, 1330) == ""  # rested too briefly


async def test_places_become_movements(fake, run):
    fake.events = [{"id": "evt_1_1", "time": iso(NOW0 - 60), "kind": "place_exit", "mmsi": 199000001,
                    "text": "TEST BASIN"},
                   {"id": "evt_1_2", "time": iso(NOW0 - 90000), "kind": "place_enter", "mmsi": 199000002, "text": "OLD"}]
    r = run()
    assert moves(await r.poll()) == [["DEP", "TEST CARGO 1", "from TEST BASIN"]]
    assert moves(await r.tick()) == [["DEP", "TEST CARGO 1", "from TEST BASIN"]]  # once, the cursor moved on


async def test_events_not_offered_is_no_failure(fake, run):
    fake.status["/api/v1/events"] = 404
    r = run()
    await r.poll()
    fake.requests.clear()
    assert (await r.tick()).facts["count"] == 6
    assert not any(q.startswith("/api/v1/events") for _, q in fake.requests)


async def test_receiver_thresholds(fake, run):
    fake.health, fake.messages = "down", 2
    assert keys(await run().poll())["receiver/feed"].severity == Severity.OK  # off by default
    item = keys(await run(min_message_rate=10).poll())["receiver/feed"]
    assert item.severity == Severity.WARN and "down" in item.detail
    fake.health = "ok"
    r = run(min_message_rate=10)
    assert "below 10" in keys(await r.poll())["receiver/feed"].detail
    fake.messages = 50
    assert keys(await r.tick())["receiver/feed"].severity == Severity.OK
    r = run(quiet_after=60, expire=3600)
    fake.vessels.clear()
    assert keys(await r.poll())["receiver/feed"].severity == Severity.OK
    assert keys(await r.tick(120))["receiver/feed"].severity == Severity.WARN
    fake.add(vessel(199000001, "TEST CARGO 1", 1.0, 1.0, age_s=0))
    assert keys(await r.tick())["receiver/feed"].severity == Severity.OK


async def test_bearer_key(fake, run, caplog):
    caplog.set_level(logging.DEBUG)
    fake.key = KEY
    snap = await run(secrets={"api_key": KEY}).poll()
    assert snap.facts["count"] == 6 and set(fake.auth_seen) == {f"Bearer {KEY}"}
    assert KEY not in text_of(snap) + caplog.text
    with pytest.raises(AuthError, match="set the api_key"):
        await run().poll()
    with pytest.raises(AuthError, match="rejected"):
        await run(secrets={"api_key": "wrong-marker-key"}).poll()
    assert "wrong-marker-key" not in caplog.text


def test_where_a_key_may_go():
    for yes in ("https://ais.example.com", "http://192.168.1.5:8100", "http://127.0.0.1:8100", "http://ais-catcher:8100",
                "http://ais.local", "http://[::1]:8100"):
        assert C.key_may_go(C.base_url(yes)), yes
    public = ".".join(["9"] * 4)  # a routable address: the documentation ranges count as private
    for no in ("http://ais.example.com:8100", f"http://{public}"):
        assert not C.key_may_go(C.base_url(no)), no


async def test_only_allowed_paths_and_cursors(fake, run):
    r = run()
    for what in ("system", "mcp", "vessels/199000001", "aircraft"):
        with pytest.raises(KeyError):
            await C.get(r.h.ctx, what)
    with pytest.raises(ValueError):
        await C.get(r.h.ctx, "vessels", {"mmsi": "1"})
    assert not fake.requests
    base = "http://192.0.2.10:8100/ais"
    assert C.cursor_of(base, "/api/v1/vessels?cursor=v_1_2&limit=5", "vessels") == "v_1_2"
    assert C.cursor_of(base, "http://192.0.2.10:8100/x/api/v1/vessels?cursor=v_1", "vessels") == "v_1"
    assert C.cursor_of(base, None, "vessels") is None
    assert C.cursor_of("http://ais.local", "http://ais.local:80/api/v1/vessels?cursor=v_1", "vessels") == "v_1"
    for bad in ("http://example.com/api/v1/vessels?cursor=v_1", "//example.com/api/v1/vessels?cursor=v_1",
                "http://192.0.2.10:9000/api/v1/vessels?cursor=v_1", "/api/v1/system?cursor=v_1",
                "/api/v1/vessels/../system?cursor=v_1", "/api/v1/vessels", "/api/v1/vessels?cursor=a%20b", 5):
        with pytest.raises(ValueError):
            C.cursor_of(base, bad, "vessels")
    fake.next_override = "http://example.com/api/v1/vessels?cursor=v_1"
    with pytest.raises(ValueError, match="same list"):
        await r.poll()


async def test_redirect_is_not_followed(fake, run):
    fake.status["/api/v1/vessels"] = 302
    with pytest.raises(ConnectionError, match="HTTP 302"):
        await run().poll()


async def test_errors(fake, run):
    fake.raw = b"<html>"
    with pytest.raises(ValueError, match="not JSON"):
        await run().poll()
    fake.raw = b'{"data": {}}'
    with pytest.raises(ValueError, match="unexpected layout"):
        await run().poll()
    fake.raw = None
    fake.status["/api/v1/vessels"] = 429
    with pytest.raises(C.Limited) as e:
        await run().poll()
    assert e.value.after == 30
    fake.status["/api/v1/vessels"] = 404
    with pytest.raises(C.NotOffered, match="api on"):
        await run().poll()
    with pytest.raises(ValueError, match="url"):
        await run(url="192.0.2.10").poll()


async def test_429_waits_as_asked(fake):
    fake.status["/api/v1/vessels"] = 429
    h = Harness(AisPlugin(), {"url": fake.url}, interval=0.01)
    h.plugin.min_interval = 0.01
    h.start()
    try:
        await h.until(lambda: h.statuses)
        await asyncio.sleep(0.3)
        assert len(fake.requests) == 1 and h.statuses[-1][0] == SourceState.FAILED  # 30 s asked, not retried
    finally:
        await h.stop()


async def test_scheduler_fresh_auth_failed_and_unreachable(fake):
    async with scheduled(time.monotonic, {"id": "a", "type": "ais", "url": fake.url}) as store:
        await wait_state(store, "a", SourceState.FRESH)
    assert not fake.violations
    fake.key = KEY
    async with scheduled(time.monotonic, {"id": "a", "type": "ais", "url": fake.url}) as store:
        await wait_state(store, "a", SourceState.AUTH_FAILED)
    url = fake.url
    await fake.stop()
    async with scheduled(time.monotonic, {"id": "a", "type": "ais", "url": url}) as store:
        await wait_state(store, "a", SourceState.FAILED)


async def test_test_button(fake, run):
    assert await run().plugin.test(run().h.ctx) == "AIS-catcher API v1: 1 station, reception ok, 8 vessels"
    fake.status["/api/v1/health"] = 404
    with pytest.raises(ConnectionError, match="-N 8100 api on"):
        await run().plugin.test(run().h.ctx)


async def test_three_hundred_vessels(fake, run):
    fake.vessels = {}
    for i in range(300):
        fake.add(vessel(199100000 + i, f"TEST SHIP {i}", (i % 30) / 3, (i // 30) / 3, speed_kn=float(i % 12)))
    r = run()
    snap = await r.poll()
    assert snap.facts["count"] == 300 and len(snap.items) == 1
    assert sum(1 for _, q in fake.requests if q.startswith("/api/v1/vessels")) == 1
    view = view_of(snap)
    loop = asyncio.get_running_loop()
    start = loop.time()
    for cls in AisPlugin.widgets.values():
        render(cls(), view, 120, 40, LINUX)
    assert loop.time() - start < 1.0


async def test_golden_widgets(fake, run):
    fake.events = [{"id": "evt_1_1", "time": iso(NOW0 - 600), "kind": "place_enter", "mmsi": 199000002,
                    "text": "TEST ROADS"}]
    r = run(watch=["199000003"], expire=7200)
    await r.poll()
    await r.tick(700)
    fake.update(199000003, speed_kn=6.0, nav_status="under_way_engine", age_s=0)
    fake.update(199000004, age_s=400)
    snap = await r.tick()
    view = view_of(snap, now=r.t[0])
    for name, cls in AisPlugin.widgets.items():
        check_golden(f"ais_{name}", cls(), view)


def test_widgets_say_when_there_is_nothing():
    from ttywall.core.state import Snapshot

    empty = view_of(Snapshot(items=(), facts={}))
    for cls in AisPlugin.widgets.values():
        assert "no data" in render(cls(), empty, 40, 8, LINUX)
