"""adsb plugin against the fake decoder (synthetic data only, receiver at 0/0)."""

from __future__ import annotations

import json
import logging
import math

import jsonschema
import pytest

from tests.plugins.fakes.adsb import NOW0, FakeAdsb, Plane
from tests.plugins.harness import Harness
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _adsb as A
from ttywall.plugins.adsb import AdsbPlugin, parse_location
from ttywall.plugins.base import validate_options


@pytest.fixture
async def fake():
    f = FakeAdsb()
    await f.start()
    yield f
    await f.stop()


class Run:
    """A plugin instance with its own clock, polling the fake; ``tick`` advances decoder and wall time together."""

    def __init__(self, fake: FakeAdsb, secrets=None, **config) -> None:
        self.fake = fake
        self.t = [NOW0]
        self.h = Harness(AdsbPlugin(now=lambda: self.t[0]), {"url": fake.url + fake.prefix, **config}, secrets or {})

    async def poll(self):
        return await self.h.plugin.poll(self.h.ctx)

    async def tick(self, dt: float = 2.0):
        self.fake.advance(dt)
        self.t[0] += dt
        return await self.poll()

    async def close(self):
        await self.h.sessions.close()


@pytest.fixture
async def run(fake):
    runs = []

    def make(secrets=None, **config) -> Run:
        r = Run(fake, secrets, **config)
        runs.append(r)
        return r

    yield make
    for r in runs:
        await r.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(AdsbPlugin.config_schema)
    validate_options(AdsbPlugin, {"id": "a", "type": "adsb", "url": "http://192.0.2.10/tar1090", "units": "metric",
                                  "location_env": "ADSB_LOC", "interval": 2, "severity": {"emergency": "crit"}})
    for bad in ({"id": "a", "type": "adsb", "url": "http://x", "location": "0,0"},
                {"id": "a", "type": "adsb", "url": "http://x", "units": "furlongs"},
                {"id": "a", "type": "adsb", "url": "http://x", "severity": {"emergency": "boom"}},
                {"id": "a", "type": "adsb", "url": "http://x", "trail_points": 99}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AdsbPlugin, bad)
    assert AdsbPlugin.api == 1 and set(AdsbPlugin.secrets) == {"location", "password", "token"} and AdsbPlugin.default_interval == 2.0


def test_parse_location():
    assert parse_location(" 1.5, -2.25 ") == (1.5, -2.25)
    for bad in ("", "1", "a,b", "91,0", "0,181", "nan,0", "1,2,3"):
        with pytest.raises(ValueError) as e:
            parse_location(bad)
        assert bad not in str(e.value) or bad in ("", "1")


# ---- healthy, geometry ---------------------------------------------------------------------------------------


async def test_healthy_facts_and_geometry(fake, run):
    snap = await run().poll()
    f = snap.facts
    assert by_key(snap)["receiver/feed"].severity is Severity.OK and set(by_key(snap)) == {"receiver/feed"}
    assert (f["kind"], f["units"], f["count"], f["with_position"]) == ("adsb", "aviation", 8, 8)
    acs = A.decode(f)
    assert [a.hex for a in acs] == sorted((a.hex for a in acs), key=lambda h: next(a.dist_km for a in acs if a.hex == h))
    one = next(a for a in acs if a.hex == "a00001")
    assert (one.e, one.n) == pytest.approx((20, 30), abs=0.1)  # converted from lat/lon relative to the receiver
    assert one.flight == "TST101" and one.type == "A320" and one.reg == "N101TS"
    assert (one.alt, one.gs, one.track, one.squawk) == (36000, 450, 225, 1200)
    assert next(a for a in acs if a.hex == "a00007").ground
    assert f["max_range_km"] == pytest.approx(max(a.dist_km for a in acs), abs=0.1)
    assert fake.violations == [] and {m for m, _ in fake.requests} == {"GET"}


async def test_decoder_distance_and_bearing_need_no_coordinates(fake, run):
    fake.r_dst, fake.serve_receiver = True, False
    snap = await run().poll()
    a = next(a for a in A.decode(snap.facts) if a.hex == "a00001")
    assert (a.e, a.n) == pytest.approx((20, 30), abs=0.5)
    assert not any("receiver.json" in p for _, p in fake.requests)


async def test_receiver_json_is_read_once_and_held_in_memory(fake, run):
    r = run()
    await r.poll()
    await r.tick()
    await r.tick()
    assert sum("receiver.json" in p for _, p in fake.requests) == 1


async def test_location_secret_used_when_the_decoder_gives_none(fake, run):
    fake.serve_receiver = False
    snap = await run().poll()  # no distances, no receiver.json, no secret: aircraft without positions
    assert snap.facts["count"] == 8 and snap.facts["with_position"] == 0
    assert all(not a.has_pos for a in A.decode(snap.facts)) and "max_range_km" not in snap.facts
    snap = await run({"location": "0.0,0.0"}).poll()
    assert snap.facts["with_position"] == 8
    with pytest.raises(ValueError, match="lat,lon"):
        await run({"location": "somewhere"}).poll()


async def test_units_metric_is_a_fact(fake, run):
    assert (await run(units="metric").poll()).facts["units"] == "metric"


async def test_odd_data_is_dropped_not_invented(fake, run):
    fake.planes = [
        Plane("~abcdef", "TILDE", 10, 10, 0, 100),
        Plane("a00010", "NOALT", 12, 12, 0, 100, alt=None),
        Plane("a00011", "STR", 14, 14, 0, 100, alt="high", t="B738"),
        Plane("zzzzzz", "BADHEX", 3, 3, 0, 100),
        Plane("a00012", "NAN", 16, 16, 400, float("nan"), vs=1e99),
        Plane("a00013", "OLD", 18, 18, 0, 100, seen=61.0),
        Plane("a00014", "STALEPOS", 8, 8, 90, 100, seen_pos=40.0),
        Plane("a00015", "OLDPOS", 7, 7, 90, 100, seen_pos=500.0),
    ]
    snap = await run().poll()
    acs = {a.hex: a for a in A.decode(snap.facts)}
    assert set(acs) == {"~abcdef", "a00010", "a00011", "a00012", "a00014", "a00015"}  # bad hex and seen>60 are gone
    assert acs["a00010"].alt == A.ALT_UNKNOWN
    assert acs["a00011"].alt == A.ALT_UNKNOWN
    assert acs["a00012"].gs == -1 and acs["a00012"].track == -1 and acs["a00012"].vs == 0
    assert acs["a00014"].stale and not acs["a00014"].emergency
    assert not acs["a00015"].has_pos  # a position older than 2 minutes is not shown
    assert acs["~abcdef"].hex == "~abcdef"


async def test_untrusted_text_is_printable_ascii_and_capped(fake, run):
    fake.planes = [Plane("a00020", "\x1b[31mEVIL\x07\nflight with spaces and a very long name", 10, 10, 0, 100,
                         t="\x1b]0;x\x07B7\u202e8", reg="N\u0000\u200b123" + "9" * 50)]
    snap = await run().poll()
    a = A.decode(snap.facts)[0]
    for s in (a.flight, a.type, a.reg, a.hex):
        assert all("!" <= c <= "~" for c in s)
    assert len(a.flight) <= 8 and len(a.type) <= 4 and len(a.reg) <= 10
    assert "\x1b" not in json.dumps(dict(snap.facts)) and snap.facts["names"].count("\n") == 0


async def test_hide_ground_and_max_range(fake, run):
    assert (await run(hide_ground=True).poll()).facts["count"] == 7
    snap = await run(max_range=50).poll()  # nautical miles: 92.6 km
    assert {a.hex for a in A.decode(snap.facts)} == {f"a0000{i}" for i in (1, 2, 3, 4, 5, 7, 8)}  # a00006 is 117 km out
    assert all(a.dist_km <= 92.7 for a in A.decode(snap.facts))


# ---- time-dependent: rates, staleness, trails, range ---------------------------------------------------------


async def test_message_rate_and_series(fake, run):
    r = run()
    snap = await r.poll()
    assert "messages_per_s" not in snap.facts  # one sample is no rate
    snap = await r.tick()
    assert snap.facts["messages_per_s"] == 150.0
    snap = await r.tick()
    assert snap.facts["rate_series"] == [150.0, 150.0] and len(snap.facts["count_series"]) == 3


async def test_a_decoder_whose_clock_stands_still_fails_the_source(fake, run):
    r = run(stale_after=30)
    await r.poll()
    fake.freeze = True
    for _ in range(3):
        await r.tick(10)  # 30 s: still within the allowance
    with pytest.raises(ConnectionError, match="stopped updating"):
        await r.tick(10)
    fake.freeze = False
    assert (await r.tick(2)).facts["count"] == 8  # and recovers when it moves again


async def test_message_rate_below_minimum_warns_and_clears(fake, run):
    r = run(min_message_rate=100)
    await r.poll()
    assert by_key(await r.tick())["receiver/feed"].severity is Severity.OK
    fake.msg_rate = 20
    s = by_key(await r.tick())["receiver/feed"]
    assert s.severity is Severity.WARN and "below" in s.detail
    fake.msg_rate = 300
    assert by_key(await r.tick())["receiver/feed"].severity is Severity.OK


async def test_quiet_sky_warns_only_when_asked(fake, run):
    fake.planes = []
    r = run(quiet_after=60)
    r2 = run()
    await r.poll()
    await r2.poll()
    for _ in range(40):
        s, s2 = await r.tick(2), await r2.tick(2)
    assert by_key(s)["receiver/feed"].severity is Severity.WARN and "no aircraft" in by_key(s)["receiver/feed"].detail
    assert by_key(s2)["receiver/feed"].severity is Severity.OK  # off by default: an empty sky at night is normal
    fake.planes = [Plane("a00001", "TST101", 5, 5, 0, 100)]
    assert by_key(await r.tick(2))["receiver/feed"].severity is Severity.OK


async def test_trails_grow_are_capped_and_forgotten(fake, run):
    r = run(trail_points=3, trail_step=4)
    for _ in range(12):
        snap = await r.tick(2)
    tr = A.trails_of(snap.facts)
    assert set(tr) == set(range(8)) and all(len(p) == 3 for p in tr.values())
    # the trail lags behind the aircraft along its track (a00004 flies west)
    i = next(a.index for a in A.decode(snap.facts) if a.hex == "a00004")
    cur = next(a for a in A.decode(snap.facts) if a.index == i)
    assert tr[i][-1][0] > cur.e - 12 and tr[i][0][0] > tr[i][-1][0]
    fake.planes = fake.planes[:2]
    for _ in range(20):
        snap = await r.tick(2)
    assert len(A.trails_of(snap.facts)) == 2 and len(r.h.plugin._trails) == 2
    snap = await run(trail_points=0).tick()
    assert snap.facts["trails"] == []


async def test_auto_range_fact_follows_traffic_with_hold(fake, run):
    r = run(range_hold=10)
    first = (await r.poll()).facts["range_auto_km"]
    assert first == pytest.approx(75 * 1.852, abs=0.1)  # farthest plane 117 km = 63 nm: the 75 nm step
    fake.planes = [Plane("a00001", "TST101", 5, 5, 0, 100)]
    assert (await r.tick(2)).facts["range_auto_km"] == first  # wanted, not yet held for 10 s
    for _ in range(6):
        snap = await r.tick(2)
    assert snap.facts["range_auto_km"] == pytest.approx(10 * 1.852, abs=0.1)


# ---- problems ------------------------------------------------------------------------------------------------


async def test_emergency_squawk_appears_clears_and_maps_severity(fake, run):
    r = run()
    assert not [k for k in by_key(await r.poll()) if k.startswith("emergency/")]
    fake.planes[1].squawk = "7700"
    it = by_key(await r.tick())["emergency/a00002"]
    assert it.severity is Severity.WARN and "7700" in it.detail and it.title.endswith("TST202")
    assert "km" not in it.detail and "nm away" in it.detail
    fake.planes[1].squawk = "4521"
    assert "emergency/a00002" not in by_key(await r.tick())  # gone: resolved
    fake.planes[2].squawk = "7500"
    fake.planes[3].extra["emergency"] = "nordo"
    snap = await run(severity={"emergency": "crit"}).poll()
    assert by_key(snap)["emergency/a00003"].severity is Severity.CRIT and "emergency/a00004" in by_key(snap)


async def test_alert_range_limits_emergencies(fake, run):
    fake.planes[0].squawk = "7600"  # 36 km away
    assert "emergency/a00001" in by_key(await run(alert_range=30).poll())  # nm: 55 km
    assert "emergency/a00001" not in by_key(await run(alert_range=10).poll())


async def test_watch_list_matches_and_resolves(fake, run):
    assert not [k for k in by_key(await run().poll()) if k.startswith("watch/")]
    snap = await run(watch=["a00001", "tst2*", "type:zzzz"]).poll()
    k = by_key(snap)
    assert k["watch/a00001"].severity is Severity.INFO and "a00001" in k["watch/a00001"].detail
    assert "watch/a00002" in k and "watch/a00003" not in k
    k = by_key(await run(watch=["tst2*"], severity={"watch": "warn"}).poll())
    assert k["watch/a00002"].severity is Severity.WARN
    assert not [x for x in by_key(await run(watch=["hex:nothere"]).poll()) if x.startswith("watch/")]


async def test_fr24_feeder_health(fake, run):
    cfg = {"fr24feed_url": fake.url}
    s = by_key(await run(**cfg).poll())["feeder/fr24"]
    assert s.severity is Severity.OK and "7 aircraft" in s.detail
    fake.fr24["feed_status"] = "disconnected"
    s = by_key(await run(**cfg).poll())["feeder/fr24"]
    assert s.severity is Severity.WARN and "disconnected" in s.detail
    fake.fr24 = None  # monitor.json answers 404: the feeder item warns, the aircraft still show
    snap = await run(**cfg).poll()
    assert by_key(snap)["feeder/fr24"].severity is Severity.WARN and snap.facts["count"] == 8
    assert "feeder/fr24" not in by_key(await run().poll())
    fake.fr24 = {"feed_status": "connected"}
    s = by_key(await run(fr24feed_url=fake.url, severity={"feeder_down": "crit"}).poll())["feeder/fr24"]
    assert s.severity is Severity.OK
    fake.fr24 = {"feed_status": "connecting"}
    assert by_key(await run(fr24feed_url=fake.url, severity={"feeder_down": "crit"}).poll())["feeder/fr24"].severity is Severity.CRIT
    assert fake.violations == []


async def test_stats_json_is_optional(fake, run):
    assert "peak_signal" not in (await run().poll()).facts
    assert (await run(use_stats=True).poll()).facts["peak_signal"] == -3.5


# ---- failures ------------------------------------------------------------------------------------------------


async def test_wrong_credentials_is_an_auth_error(fake, run):
    fake.status_override = 401
    with pytest.raises(AuthError, match="401"):
        await run().poll()


async def test_http_error_is_a_connection_failure(fake, run):
    fake.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await run().poll()


async def test_malformed_answers_raise_and_invent_nothing(fake, run):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"now": 1}', '{"now": "x", "aircraft": []}',
                '{"aircraft": []}', '{"now": 1, "aircraft": {"a": 1}}'):
        fake.raw = raw
        with pytest.raises(ValueError):
            await run().poll()
    fake.raw = json.dumps({"now": NOW0, "aircraft": ["x", 1, None, {"hex": 5}, {"lat": 1}]})
    assert (await run().poll()).facts["count"] == 0  # junk entries are skipped
    fake.raw = '{"now": NaN, "aircraft": []}'
    with pytest.raises(ValueError):
        await run().poll()


async def test_body_cap(fake, run):
    fake.raw = json.dumps({"now": NOW0, "aircraft": [], "pad": "x" * (2 * 1024 * 1024 + 10)})
    with pytest.raises(ValueError, match="too large"):
        await run().poll()


async def test_unreachable_is_failed(fake):
    url = fake.url
    await fake.stop()
    cfg = {"id": "ad", "type": "adsb", "url": url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "ad", SourceState.FAILED)
        assert store.view("ad").status.last_error and not store.view("ad").items


async def test_scheduler_shows_a_healthy_source(fake):
    cfg = {"id": "ad", "type": "adsb", "url": fake.url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "ad", SourceState.FRESH)
        assert store.view("ad").facts["count"] == 8


async def test_test_method_finds_the_path(fake):
    for prefix, hint in (("", ""), ("/tar1090", "/tar1090")):
        f = FakeAdsb(prefix=prefix)
        await f.start()
        h = Harness(AdsbPlugin(), {"url": f.url}, {})
        try:
            r = await h.plugin.test(h.ctx)
            assert r.startswith("connected; 8 aircraft in view") and (hint in r if hint else "found at" not in r)
        finally:
            await h.sessions.close()
            await f.stop()
    f = FakeAdsb(prefix="/nowhere/else")
    await f.start()
    h = Harness(AdsbPlugin(), {"url": f.url}, {})
    try:
        with pytest.raises(ConnectionError, match="no aircraft.json"):
            await h.plugin.test(h.ctx)
        assert not f.violations
    finally:
        await h.sessions.close()
        await f.stop()


# ---- privacy -------------------------------------------------------------------------------------------------


async def test_no_coordinate_leaves_the_plugin(caplog):
    """A receiver at a recognisable fake position: neither it nor any aircraft's latitude/longitude may appear in
    facts, items, logs or errors; and a bad location secret does not echo its value."""
    caplog.set_level(logging.DEBUG)
    f = FakeAdsb(lat=1.2345, lon=2.3456)
    await f.start()
    h = Harness(AdsbPlugin(), {"url": f.url, "fr24feed_url": f.url, "use_stats": True}, {})
    try:
        snap = await h.plugin.poll(h.ctx)
        doc = f.aircraft_doc()
        needles = {"1.2345", "2.3456"} | {f"{a[k]:.3f}" for a in doc["aircraft"] for k in ("lat", "lon")}
        f.planes[0].squawk = "7700"
        snap2 = await h.plugin.poll(h.ctx)
        blob = json.dumps([[i.__dict__ for i in s.items] + [dict(s.facts)] for s in (snap, snap2)], default=str)
        blob += caplog.text
        assert snap.facts["with_position"] == 8
        for n in needles:
            assert n not in blob, n
        for loc in ("9.8765,4.3210",):
            f.serve_receiver = False
            hb = Harness(AdsbPlugin(), {"url": f.url}, {"location": loc.replace(",", ";")})
            try:
                with pytest.raises(ValueError) as e:
                    await hb.plugin.poll(hb.ctx)
                assert "9.8765" not in str(e.value) + caplog.text
            finally:
                await hb.sessions.close()
        hs = Harness(AdsbPlugin(), {"url": f.url}, {"location": "1.2345,2.3456"})  # via the secret
        try:
            s3 = await hs.plugin.poll(hs.ctx)
            assert s3.facts["with_position"] == 8
            assert "1.2345" not in json.dumps(dict(s3.facts), default=str) + caplog.text
        finally:
            await hs.sessions.close()
    finally:
        await h.sessions.close()
        await f.stop()


async def test_secret_marker_never_leaks(fake, run, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "77.7777,88.8888"
    fake.serve_receiver = False
    snap = await run({"location": marker}).poll()
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert "77.7777" not in blob and "88.8888" not in blob
    assert fake.violations == [] and {m for m, _ in fake.requests} == {"GET"}


def test_watch_rules_fields_and_flags():
    from ttywall.plugins.adsb import SEVERITY_DEFAULTS, AdsbPlugin

    def rec(hx, flight="", reg="", typ="", mil=False, intr=False):
        return {"hex": hx, "flight": flight, "reg": reg, "type": typ, "mil": mil, "int": intr, "pos": (3.0, 4.0)}

    recs = [rec("a00001", "TST1", "N1TS", "B738"), rec("a00002", mil=True), rec("a00003", intr=True),
            rec("~a00004", "B738")]

    def keys(*watch):
        return sorted(i.key for i in AdsbPlugin._watch({"watch": list(watch)}, SEVERITY_DEFAULTS, recs, "nm"))

    assert keys() == [] and keys("", "  ") == []
    assert keys("military") == ["watch/a00002"] and keys("interesting") == ["watch/a00003"]
    assert keys("b738") == ["watch/a00001", "watch/~a00004"]            # no prefix: any field
    assert keys("type:B738") == ["watch/a00001"]                         # type only, case-insensitive
    assert keys("flight:b738") == ["watch/~a00004"]
    assert keys("reg:n1*") == ["watch/a00001"] and keys("reg:") == []   # empty pattern: matches nothing
    assert keys("hex:a0000?") == ["watch/a00001", "watch/a00002", "watch/a00003"]
    item = AdsbPlugin._watch({"watch": ["TST1"]}, SEVERITY_DEFAULTS, recs, "nm")[0]
    assert item.title == "watch TST1" and "(tst1)" in item.detail and "B738" in item.detail


async def test_location_secret_grid_square(fake, run):
    fake.serve_receiver = False
    snap = await run({"location": "JJ00aa"}).poll()
    assert snap.facts["with_position"] == 8
    with pytest.raises(ValueError, match="6 or more") as e:
        await run({"location": "JJ00"}).poll()
    assert "JJ00" not in str(e.value)
