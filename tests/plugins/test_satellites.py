"""satellites plugin: orbit maths against known values, passes from synthetic orbits, a fake CelesTrak, widgets."""

from __future__ import annotations

import json
import logging
import math

import jsonschema
import pytest

pytest.importorskip("sgp4")

from tests.plugins.fakes.celestrak import HOME, T0, FakeCelestrak, omm  # noqa: E402
from tests.plugins.harness import Harness, check_golden, render, view_of  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugin_api import Severity  # noqa: E402
from ttywall.plugins import _orbit as orb  # noqa: E402
from ttywall.plugins.base import validate_options  # noqa: E402
from ttywall.plugins.satellites import LocationError, SatellitesPlugin, parse_observer  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

TLE5 = """VANGUARD 1
1 00005U 58002B   00179.78495062  .00000023  00000-0  28098-4 0  4753
2 00005  34.2682 348.7242 1859667 331.7664  19.3264 10.82419157413667
"""


@pytest.fixture
async def cs():
    f = FakeCelestrak()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(cs, clock=None, secrets=None, state=None, **config):
    h = Harness(SatellitesPlugin(now=clock or Clock()), {"celestrak_url": cs.url, **config},
                secrets={"location": HOME} if secrets is None else secrets)
    if state is not None:
        h.ctx.save_state(state)
    return h


async def poll(cs, **kw):
    h = make(cs, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


# ---- the maths -------------------------------------------------------------------------------------------------


def test_sgp4_reference_vector_and_frames():
    (s,) = orb.sats_from_tle_text(TLE5)
    assert s.norad == 5 and s.name == "VANGUARD 1"
    r, _ = s.teme(s.epoch)
    # the published SGP4 test case at epoch
    assert abs(r[0] - 7022.46529266) < 0.05 and abs(r[1] + 1400.08296755) < 0.05 and abs(r[2] - 0.03995155) < 0.05


def test_observer_under_the_satellite_sees_it_at_90_degrees():
    s = orb.sat_from_omm(omm("X", 1, 51.6, 30.0, 10.0))
    f = orb.fix(s, T0, None)
    assert 380 < f.alt_km < 460 and abs(f.lat) <= 51.7 and 7.4 < f.speed_kms < 7.8
    obs = orb.Observer(f.lat, f.lon, 0.0)
    az, el, rng = obs.look(orb.teme_to_ecef(s.teme(T0)[0], T0))
    assert el > 89.5 and abs(rng - f.alt_km) < 5
    far = orb.Observer(-f.lat, f.lon + 180, 0.0)
    assert far.look(orb.teme_to_ecef(s.teme(T0)[0], T0))[1] < -60


def test_look_angles_compass():
    o = orb.Observer(0.0, 0.0, 0.0)
    # a point 1000 km up and 500 km east is due east
    p = (orb.WGS84_A + 1000.0, 500.0, 0.0)
    az, el, _ = o.look(p)
    assert abs(az - 90) < 1 and 60 < el < 70
    assert abs(o.look((orb.WGS84_A + 1000.0, 0.0, 500.0))[0] - 0) < 1


def test_sun_and_shadow():
    # at the March equinox 2027 (about 20 March 02:24 UTC) the Sun is on the equator
    t = 1_805_000_000.0 - 6_000_000
    s = orb.sun_teme(t)
    assert abs(math.degrees(math.asin(s[2] / math.sqrt(sum(c * c for c in s))))) < 25
    d = orb.sun_teme(T0)
    n = math.sqrt(sum(c * c for c in d))
    assert abs(n / orb.AU_KM - 0.983) < 0.01  # January: near perihelion
    sun_dir = tuple(c / n for c in d)
    assert orb.sunlit(tuple(7000 * c for c in sun_dir), T0)
    assert not orb.sunlit(tuple(-7000 * c for c in sun_dir), T0)


def test_passes_are_consistent():
    s = orb.sat_from_omm(omm("ISS", 25544, 51.64, 30.0, 10.0))
    obs = orb.Observer(0.0, 0.0, 0.0)
    ps = orb.find_passes(s, obs, T0, 24, 10.0, 50)
    assert 3 <= len(ps) <= 9
    for p in ps:
        assert p.rise < p.peak < p.set and 60 < p.set - p.rise < 1200 and p.max_el >= 10
        assert abs(orb.elevation(s, p.rise, obs)) < 0.6 and abs(orb.elevation(s, p.set, obs)) < 0.6
        # the peak really is the highest point
        for dt in (-20, 20):
            assert orb.elevation(s, p.peak + dt, obs) <= p.max_el + 0.05
        assert len(p.arc) >= 3 and all(0 <= a < 360 for a, _ in p.arc)
    assert [p.rise for p in ps] == sorted(p.rise for p in ps)
    # a pass in progress is reported from its real rise
    mid = (ps[0].rise + ps[0].set) / 2
    again = orb.find_passes(s, obs, mid, 1, 0.0, 1)[0]
    assert abs(again.rise - ps[0].rise) < 2 and abs(again.set - ps[0].set) < 2


def test_long_and_endless_passes():
    obs = orb.Observer(45.0, 10.0, 0.0)
    # a MEO satellite (GPS-like, two orbits a day) is above for hours: a pass in progress keeps its real rise
    gps = orb.sat_from_omm(omm("MEO", 4000, 55.0, 10.0, 10.0, 2.0056))
    ps = orb.find_passes(gps, obs, T0, 24, 10.0, 5)
    assert ps and max(p.set - p.rise for p in ps) > 3 * 3600
    assert all(len(p.arc) <= orb.ARC_MAX + 2 for p in ps)
    p = max(ps, key=lambda q: q.rise)
    again = orb.find_passes(gps, obs, (p.rise + p.set) / 2, 12, 0.0, 1)[0]
    assert abs(again.rise - p.rise) < 2 and abs(again.set - p.set) < 2
    # a geostationary one never rises or sets: no pass, no made-up rise
    geo = orb.sat_from_omm(omm("GEO", 3000, 0.05, 0.0, 0.0, 1.0027))
    under = orb.Observer(45.0, orb.fix(geo, T0, None).lon, 0.0)
    assert orb.fix(geo, T0, under).el > 30
    assert orb.find_passes(geo, under, T0, 24, 0.0, 3) == []


def test_tle_text_errors_and_two_line_form():
    assert orb.sats_from_tle_text(TLE5.split("\n", 1)[1])[0].name == "SAT 5"
    with pytest.raises(orb.OrbitError):
        orb.sats_from_tle_text("hello\nworld\n")


# ---- plugin -----------------------------------------------------------------------------------------------------


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(SatellitesPlugin.config_schema)
    validate_options(SatellitesPlugin, {"id": "s", "type": "satellites", "groups": ["stations", "weather"], "catnr": ["25544"],
                                        "track": ["ISS"], "alert_minutes": 10, "refresh_hours": 12})
    for bad in ({"groups": ["Bad Group"]}, {"refresh_hours": 1}, {"alert_severity": "crit"}, {"token": "x"}, {"hours": 100}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SatellitesPlugin, {"id": "s", "type": "satellites", **bad})
    assert "location" in SatellitesPlugin.secrets


def test_parse_observer():
    o = parse_observer(" 10.5 , -20 , 250 ")
    assert (o.lat, o.lon, o.alt_km) == (10.5, -20.0, 0.25)
    for bad in ("x", "1", "1,2,3,4", "91,0", "0,181", "nan,0", "0,0,99999"):
        with pytest.raises(LocationError) as e:
            parse_observer(bad)
        assert bad not in str(e.value) or bad in ("x", "1")


async def test_poll_positions_passes_and_nothing_is_a_problem(cs):
    snap = await poll(cs)
    keys = {i.key for i in snap.items}
    assert keys == {"sat/25544", "sat/48274"}
    assert all(i.severity is Severity.OK for i in snap.items)
    f = snap.facts
    assert f["tracked"] == 2 and len(f["sats"]) == 2 and f["no_location"] is False
    assert f["passes"] and all(p["rise"] < p["peak"] < p["set"] for p in f["passes"])
    assert [p["rise"] for p in f["passes"]] == sorted(p["rise"] for p in f["passes"])
    assert cs.violations == [] and cs.count() == 1


async def test_without_location_there_are_positions_but_no_passes(cs):
    snap = await poll(cs, secrets={})
    assert snap.facts["no_location"] is True and "passes" not in snap.facts
    assert "az" not in snap.facts["sats"][0] and "az" not in snap.items[0].labels


async def test_track_filter_catnr_and_groups(cs):
    assert {i.key for i in (await poll(cs, track=["iss"])).items} == {"sat/25544"}
    snap = await poll(cs, groups=["weather"], catnr=["25544"])
    assert {i.key for i in snap.items} == {"sat/33591", "sat/43013", "sat/25544"}
    snap = await poll(cs, groups=[], catnr=["25544"])
    assert {i.key for i in snap.items} == {"sat/25544"}


async def test_big_group_is_refused_not_cut(cs):
    with pytest.raises(ValueError) as e:
        await poll(cs, groups=["huge"])
    assert "narrow" in str(e.value)
    snap = await poll(cs, groups=["huge"], track=["BIG 1"], max_objects=100)
    assert len(snap.items) >= 1


async def test_pasted_tle_works_offline(cs):
    await cs.stop()
    snap = await poll(cs, groups=[], tle=TLE5.splitlines())
    assert {i.key for i in snap.items} == {"sat/5", "elements/stale"}  # the 2000 epoch is long stale
    assert cs.requests == []


async def test_alert_for_visible_pass_appears_and_clears(cs):
    clock = Clock()
    h = make(cs, clock, alert_minutes=240, alert_visible_only=False, alert_severity="warn")
    try:
        snap = await h.plugin.poll(h.ctx)
        passes = [i for i in snap.items if i.labels["kind"] == "pass"]
        assert passes and all(i.severity is Severity.WARN for i in passes)
        assert all(i.since is None or i.since <= clock.t for i in passes)  # never a start in the future
        soon = min(p["rise"] for p in snap.facts["passes"])
        assert all(i.detail.startswith("rises in ") for i in passes)
        first = min(snap.facts["passes"], key=lambda p: p["rise"])
        clock.t = (first["rise"] + first["set"]) / 2
        during = await h.plugin.poll(h.ctx)
        assert [i.detail for i in during.items if i.key == f"pass/{first['norad']}"][0].startswith("in progress")
        clock.t = soon + 30 * 3600  # long after: only later passes count, none in the window means none announced
        h.plugin._passes = []
        snap2 = await h.plugin.poll(h.ctx)
        assert all(i.labels.get("rise", "0") and int(i.labels["rise"]) > clock.t for i in snap2.items if i.labels["kind"] == "pass")
    finally:
        await h.sessions.close()
    quiet = await poll(cs)  # no alert_minutes: passes are facts only
    assert not [i for i in quiet.items if i.labels["kind"] == "pass"]


async def test_sets_are_cached_in_state_and_refreshed_when_due(cs):
    clock = Clock()
    h = make(cs, clock)
    try:
        await h.plugin.poll(h.ctx)
        await h.plugin.poll(h.ctx)
        assert cs.count() == 1  # the second poll does not fetch
        # a new instance (a restart) reads the saved sets
        h2 = Harness(SatellitesPlugin(now=clock), {"celestrak_url": cs.url}, {"location": HOME})
        h2.ctx.save_state(h.ctx.load_state())
        await h2.plugin.poll(h2.ctx)
        assert cs.count() == 1
        await h2.sessions.close()
        clock.t += 13 * 3600
        await h.plugin.poll(h.ctx)
        assert cs.count() == 2
    finally:
        await h.sessions.close()


async def test_failed_refresh_keeps_working_then_warns_when_stale(cs):
    clock = Clock()
    h = make(cs, clock, stale_days=1)
    try:
        await h.plugin.poll(h.ctx)
        cs.status = 503
        clock.t += 13 * 3600
        snap = await h.plugin.poll(h.ctx)
        assert "refresh_error" in snap.facts and snap.facts["tracked"] == 2
        assert not [i for i in snap.items if i.key == "elements/stale"]
        n = cs.count()
        snap = await h.plugin.poll(h.ctx)
        assert cs.count() == n  # retried only after an hour
        assert "refresh_error" in snap.facts  # and still reported in between
        clock.t += 24 * 3600
        snap = await h.plugin.poll(h.ctx)
        stale = [i for i in snap.items if i.key == "elements/stale"]
        assert stale and stale[0].severity is Severity.WARN
    finally:
        await h.sessions.close()


async def test_unreachable_and_bad_answers_fail_the_source(cs):
    cs.status = 500
    with pytest.raises(ConnectionError):
        await poll(cs)
    cs.status = None
    for raw in ("not json", "{}", "No GP data found"):
        cs.raw = raw
        with pytest.raises(ValueError):
            await poll(cs)
    cs.raw = None
    with pytest.raises(ValueError):
        await poll(cs, groups=["nonexistent"])
    await cs.stop()
    with pytest.raises(Exception):
        await poll(cs)


async def test_first_fetch_failing_keeps_its_message_and_retries_sooner(cs):
    """Nothing on hand: the next polls repeat the real error (not "no element sets") and fetch again after 10 min."""
    clock = Clock()
    h = make(cs, clock)
    try:
        cs.status = 503
        with pytest.raises(ConnectionError):
            await h.plugin.poll(h.ctx)
        n = cs.count()
        clock.t += 60
        with pytest.raises(ConnectionError, match="HTTP 503"):
            await h.plugin.poll(h.ctx)
        assert cs.count() == n
        cs.status = None
        clock.t += 600
        snap = await h.plugin.poll(h.ctx)
        assert snap.facts["tracked"] == 2 and "refresh_error" not in snap.facts and cs.count() > n
    finally:
        await h.sessions.close()


async def test_no_login_so_no_auth_failed(cs):
    """Public data: a 401/403 is an ordinary failure (never AuthError, so never auth_failed), retried with back-off."""
    from ttywall.plugin_api import AuthError

    cs.status = 403
    with pytest.raises(ConnectionError) as e:
        await poll(cs)
    assert not isinstance(e.value, AuthError)


async def test_bad_record_is_skipped_not_fatal(cs):
    cs.groups["stations"].append({"OBJECT_NAME": "BROKEN", "NORAD_CAT_ID": 1})
    snap = await poll(cs)
    assert {i.key for i in snap.items} == {"sat/25544", "sat/48274"}


async def test_location_never_leaks_and_malformed_fails_loud(cs, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(cs, secrets={"location": "12.123456,34.654321,777"})
    blob = (json.dumps([i.__dict__ for i in snap.items], default=str) + json.dumps(dict(snap.facts), default=str)
            + caplog.text)
    assert "123456" not in blob and "654321" not in blob and "777" not in blob
    with pytest.raises(LocationError) as e:
        await poll(cs, secrets={"location": "ZZSECRET,1"})
    assert "ZZSECRET" not in str(e.value)


async def test_test_method(cs):
    h = make(cs)
    try:
        assert "2 element sets" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()
    assert cs.violations == []


# ---- widgets ----------------------------------------------------------------------------------------------------


async def _view(cs, **kw):
    clock = Clock()
    h = make(cs, clock, **kw)
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    return snap, clock.t


async def test_passes_widget(cs):
    snap, now = await _view(cs)
    view = view_of(snap, now=now)
    w = SatellitesPlugin.widgets["passes"]({})
    check_golden("satellites_passes", w, view)
    text = render(w, view, 80, 24, LINUX_BLOCKS).split("--- fg")[0].splitlines()
    assert text[0].split()[:3] == ["SATELLITE", "RISE", "IN"]
    assert len(text) >= 4
    # an overhead pass is shown as NOW
    p = snap.facts["passes"][0]
    live = view_of(snap, now=(p["rise"] + p["set"]) / 2)
    assert "NOW" in render(w, live, 80, 24, LINUX_BLOCKS)


async def test_tiles_and_sky_widgets_golden(cs):
    snap, now = await _view(cs)
    view = view_of(snap, now=now)
    check_golden("satellites_tiles", SatellitesPlugin.widgets["tiles"]({}), view)
    # find a moment with something above the horizon for the sky plot
    p = snap.facts["passes"][0]
    clock = Clock((p["rise"] + p["peak"]) // 2)
    h = make(cs, clock)
    try:
        h.plugin._loaded = False
        h.ctx.save_state({"v": 1, "fetched": T0, "sets": cs.groups["stations"], "sig": h.plugin._signature(h.ctx)})
        snap2 = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert snap2.facts["above"] >= 1
    check_golden("satellites_sky", SatellitesPlugin.widgets["sky"]({}), view_of(snap2, now=clock.t))


async def test_widgets_without_data_location_and_stale(cs):
    snap, now = await _view(cs, secrets={})
    for name in ("passes", "sky"):
        out = render(SatellitesPlugin.widgets[name]({}), view_of(snap, now=now), 40, 8, LINUX_BLOCKS)
        assert "location" in out
    empty = view_of(snap.__class__(items=(), facts={}), now=now)
    for name in ("passes", "tiles", "sky"):
        assert "no data" in render(SatellitesPlugin.widgets[name]({}), empty, 40, 8, LINUX_BLOCKS)
    snap, now = await _view(cs)
    stale = view_of(snap, now=now, age=600, state=SourceState.STALE)
    assert "STALE" in render(SatellitesPlugin.widgets["sky"]({}), stale, 80, 24, LINUX_BLOCKS)


async def test_problems_widget_golden(cs):
    cs.groups["stations"] = [omm("OLD ONE", 7, 51.6, 0.0, 0.0, epoch=T0 - 20 * 86400)]
    snap, now = await _view(cs)
    assert [i.severity for i in snap.items if i.key == "elements/stale"] == [Severity.WARN]
    check_golden("satellites_problems", SatellitesPlugin.widgets["problems"]({}), view_of(snap, now=now))


async def test_ground_track_is_published_and_owes_nothing_to_the_observer(cs):
    """The world map's orbit path (#744): from the element set and the time only, so it is the same wherever the
    observer is, and there without one."""
    a = await poll(cs)
    b = await poll(cs, secrets={"location": "47.5,8.2"})
    c = await poll(cs, secrets={})
    assert a.facts["tracks"] == b.facts["tracks"] == c.facts["tracks"]
    row = a.facts["tracks"][0]
    assert set(row) == {"norad", "period", "t0", "step", "points"} and 5000 < row["period"] < 6000
    assert row["t0"] <= T0 - 1500 and row["t0"] + row["step"] * (len(row["points"]) - 1) >= T0 + row["period"]
    s = orb.sat_from_omm(next(r for r in cs.groups["stations"] if r["NORAD_CAT_ID"] == row["norad"]))
    lat, lon = orb.fix(s, row["t0"] + 3 * row["step"], None).lat, orb.fix(s, row["t0"] + 3 * row["step"], None).lon
    assert row["points"][3] == [round(lat, 1), round(lon, 1)]
    assert a.facts["hours"] == 24 and a.facts["min_elevation"] == 10 and a.facts["stale_days"] == 7


async def test_the_satellites_of_listed_passes_have_a_track_beyond_the_limit(cs, monkeypatch):
    """With more satellites than ``TRACK_MAX`` the map still has the path of the one it follows."""
    import ttywall.plugins.satellites as mod

    monkeypatch.setattr(mod, "TRACK_MAX", 0)
    snap = await poll(cs)
    assert snap.facts["passes"]
    assert {t["norad"] for t in snap.facts["tracks"]} == {p["norad"] for p in snap.facts["passes"]}
    assert (await poll(cs, secrets={})).facts["tracks"] == []


def test_parse_observer_grid_square():
    o = parse_observer(" jj00AA , 430 ")
    assert (o.lat, o.lon, o.alt_km) == pytest.approx((1 / 48, 1 / 24, 0.43))
    assert parse_observer("JJ00").alt_km == 0.0
    for bad in ("JJ00ya", "JJ00aa,99999"):
        with pytest.raises(LocationError) as e:
            parse_observer(bad)
        assert bad not in str(e.value)


def test_pass_times_with_am_and_pm():
    from datetime import datetime

    from ttywall.render.satmodel import pass_time

    at = [datetime(2026, 1, 1, h, 5) for h in (0, 1, 12, 23)]
    assert [pass_time(t, "12h") for t in at] == ["12:05 AM", "1:05 AM", "12:05 PM", "11:05 PM"]
    assert [pass_time(t, "24h") for t in at] == ["00:05", "01:05", "12:05", "23:05"]


async def test_passes_text_never_cuts_the_direction(cs):
    """#918: the text table shows the direction whole or drops the column."""
    snap, now = await _view(cs)
    view = view_of(snap, now=now)
    w = SatellitesPlugin.widgets["passes"]({})
    for width in range(30, 121):
        lines = render(w, view, width, 12, LINUX_BLOCKS).split("--- fg")[0].splitlines()
        col = lines[0].find("FROM")
        if col >= 0:
            assert all(x[col:col + 4].strip() in ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
                       for x in lines[1:7]), (width, lines[:7])
