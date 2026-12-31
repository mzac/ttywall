"""hazards plugin against fake USGS and NOAA SWPC servers (synthetic events and coordinates only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.hazards import HOME, T0_MS, FakeHazards, disaster
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.hazards import HazardsPlugin, clean, distance_km, parse_location

NOW = T0_MS / 1000.0


@pytest.fixture
async def hz():
    f = FakeHazards()
    await f.start()
    yield f
    await f.stop()


def make(hz, secrets=None, **config):
    return Harness(HazardsPlugin(now=lambda: NOW),
                   {"usgs_url": hz.url, "swpc_url": hz.url, "gdacs_url": hz.url, **config},
                   secrets={"location": HOME} if secrets is None else secrets)


async def poll(hz, secrets=None, **config):
    h = make(hz, secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(HazardsPlugin.config_schema)
    validate_options(HazardsPlugin, {"id": "h", "type": "hazards", "radius_km": 300, "warn_magnitude": 5, "warn_kp": 5,
                                     "interval": "5m"})
    for bad in ({"radius_km": -1}, {"feed": "huge"}, {"warn_scale": 6}, {"token": "x"}, {"alert_severity": "boom"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(HazardsPlugin, {"id": "h", "type": "hazards", **bad})
    assert HazardsPlugin.api == 1 and "location" in HazardsPlugin.secrets


def test_helpers():
    assert abs(distance_km(0, 0, 0, 1) - 111.2) < 0.5
    assert parse_location(" 10.5 , -20 ") == (10.5, -20.0)
    for bad in ("x", "1,2,3", "91,0", "0,181", "nan,0"):
        with pytest.raises(ValueError):
            parse_location(bad)
    assert clean("a\x1b[31m b\n\tc", 20) == "a [31m b c"


async def test_quakes_filtered_by_magnitude_radius_and_type_and_nothing_is_a_problem(hz):
    snap = await poll(hz, space=False)
    k = by_key(snap)
    assert set(k) == {"quake/ex1", "quake/ex2"}  # far, tiny, quarry blast and the broken feature are out
    assert all(i.severity is Severity.OK for i in snap.items)  # no threshold: no problem
    assert k["quake/ex1"].labels["distance_km"] == "80" and "80 km" in k["quake/ex1"].detail
    assert snap.facts["quakes"] == 2 and snap.facts["quake_max_mag"] == 6.1 and snap.facts["quake_nearest_km"] == 80
    assert snap.facts["quake_latest_mag"] == 4.6 and "kp" not in snap.facts


async def test_quake_thresholds_appear_and_clear(hz):
    k = by_key(await poll(hz, space=False, warn_magnitude=4.5, crit_magnitude=6))
    assert k["quake/ex1"].severity is Severity.WARN and k["quake/ex2"].severity is Severity.CRIT
    hz.docs["feed"]["features"] = hz.docs["feed"]["features"][:1]  # the big one leaves the feed
    k = by_key(await poll(hz, space=False, warn_magnitude=4.5, crit_magnitude=6))
    assert set(k) == {"quake/ex1"} and k["quake/ex1"].severity is Severity.WARN


async def test_radius_zero_and_no_location_are_worldwide_without_distance(hz):
    k = by_key(await poll(hz, space=False, radius_km=0))
    assert "quake/ex3" in k
    snap = await poll(hz, secrets={}, space=False)
    assert "quake/ex3" in by_key(snap) and all(i.labels["distance_km"] == "" for i in snap.items)
    assert "quake_nearest_km" not in snap.facts


async def test_no_location_ever_published(hz, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(hz)
    blob = json.dumps([i.__dict__ for i in snap.items], default=str) + json.dumps(dict(snap.facts), default=str) + caplog.text.replace("latest", "")
    assert HOME not in blob and "20.0" not in blob and "10.0," not in blob
    h = make(hz, secrets={"location": "ZZSECRET,1"}, space=False)
    try:
        with pytest.raises(ValueError) as e:
            await h.plugin.poll(h.ctx)
        assert "ZZSECRET" not in str(e.value)
    finally:
        await h.sessions.close()


async def test_space_weather_items_and_thresholds(hz):
    snap = await poll(hz, quakes=False)
    k = by_key(snap)
    assert set(k) >= {"space/kp", "space/G", "space/R", "space/S"}
    assert all(i.severity is Severity.OK for i in snap.items)
    assert snap.facts["kp"] == 5.33 and snap.facts["g"] == 1 and snap.facts["r"] == 0 and snap.facts["s"] == 0
    k = by_key(await poll(hz, quakes=False, warn_kp=5, crit_kp=7, warn_scale=1, crit_scale=3))
    assert k["space/kp"].severity is Severity.WARN and k["space/G"].severity is Severity.WARN
    assert k["space/R"].severity is Severity.OK
    hz.docs["kp"] = [["time_tag", "Kp"], ["2026-12-19 09:00:00.000", "2.00"]]  # clears
    hz.docs["scales"]["0"]["G"] = {"Scale": "0", "Text": "none"}
    k = by_key(await poll(hz, quakes=False, warn_kp=5, warn_scale=1))
    assert k["space/kp"].severity is Severity.OK and k["space/G"].severity is Severity.OK


async def test_kp_in_object_form(hz):
    hz.docs["kp"] = [{"time_tag": "2026-12-19T06:00:00", "Kp": 3.0}, {"time_tag": "2026-12-19T09:00:00", "Kp": 6.0}]
    assert (await poll(hz, quakes=False)).facts["kp"] == 6.0


async def test_alerts_window_severity_and_off(hz):
    snap = await poll(hz, quakes=False, alert_severity="info")
    al = [i for i in snap.items if i.labels["kind"] == "alert"]
    assert len(al) == 1 and al[0].title == "ALERT: Geomagnetic K-index of 5" and al[0].severity is Severity.INFO
    assert snap.facts["alerts"] == 1
    before = hz.count("alerts")
    snap = await poll(hz, quakes=False, alert_hours=0)
    assert hz.count("alerts") == before and not [i for i in snap.items if i.labels["kind"] == "alert"]
    snap = await poll(hz, quakes=False, alert_hours=72)
    assert snap.facts["alerts"] == 2


async def test_no_login_so_no_auth_failed(hz):
    """Public feeds: a 401/403 is an ordinary failure (never AuthError), so it is retried with back-off."""
    from ttywall.plugin_api import AuthError
    hz.status = {p: 403 for p in ("feed", "scales", "kp", "alerts")}
    with pytest.raises(ConnectionError) as e:
        await poll(hz)
    assert not isinstance(e.value, AuthError)


async def test_location_secret_marker_never_leaks(hz, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(hz, secrets={"location": "10.123456,20.654321"})
    blob = json.dumps([i.__dict__ for i in snap.items], default=str) + json.dumps(dict(snap.facts), default=str) + caplog.text
    assert "123456" not in blob and "654321" not in blob  # leak marker


async def test_one_part_failing_is_an_unknown_row_all_failing_raises(hz):
    hz.status["scales"] = 500
    snap = await poll(hz)
    k = by_key(snap)
    assert k["scales/error"].severity is Severity.UNKNOWN and "space/kp" in k and "quake/ex1" in k
    hz.status = {p: 503 for p in ("feed", "scales", "kp", "alerts")}
    with pytest.raises(ConnectionError):
        await poll(hz)
    await hz.stop()
    with pytest.raises(Exception):
        await poll(hz)


async def test_malformed_answers(hz):
    for part, raw in (("feed", "not json"), ("feed", "{}"), ("kp", "[]"), ("scales", '{"0": {"G": 1}}'), ("alerts", "{}")):
        hz.raw = {part: raw}
        only = {"feed": {"space": False}, "kp": {"quakes": False}, "scales": {"quakes": False}, "alerts": {"quakes": False}}[part]
        h = make(hz, **only)
        try:
            snap = None
            try:
                snap = await h.plugin.poll(h.ctx)
            except ValueError:
                pass
            if snap is not None:  # the other parts of the space group are fine: the bad one is a grey row
                assert any(i.severity is Severity.UNKNOWN for i in snap.items)
        finally:
            await h.sessions.close()


async def test_read_only_and_polite(hz):
    await poll(hz)
    assert hz.violations == [] and all(m == "GET" for m, _ in hz.requests)
    assert {hz.count(p) for p in ("feed", "scales", "kp", "alerts")} == {1}  # one request each per poll


async def test_nothing_enabled_and_test_method(hz):
    with pytest.raises(ValueError):
        await poll(hz, quakes=False, space=False)
    h = make(hz, warn_magnitude=4)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 2 quakes in range, space weather read, 2 need attention"
    finally:
        await h.sessions.close()


async def test_untrusted_text_is_cleaned(hz):
    hz.docs["feed"]["features"][0]["properties"]["place"] = "evil\x1b[2J\x07 place" + "x" * 200
    k = by_key(await poll(hz, space=False))
    assert "\x1b" not in k["quake/ex1"].title and len(k["quake/ex1"].labels["place"]) <= 60


async def test_widget_golden_frames(hz):
    snap = await poll(hz, warn_magnitude=4.5, crit_magnitude=6, warn_kp=5, warn_scale=1, alert_severity="info")
    check_golden("hazards_quakes", HazardsPlugin.widgets["quakes"]({}), view_of(snap, now=NOW))
    check_golden("hazards_space", HazardsPlugin.widgets["space"]({}), view_of(snap, now=NOW))
    check_golden("hazards_problems", HazardsPlugin.widgets["problems"]({}), view_of(snap, now=NOW))


def test_widgets_survive_empty_and_tiny_views():
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX
    for name in ("quakes", "space"):
        for w, h in ((40, 8), (1, 1), (0, 0)):
            render(HazardsPlugin.widgets[name]({}), view_of(Snapshot()), w, h, LINUX)
            render(HazardsPlugin.widgets[name]({}), view_of(Snapshot(facts={"quakes": 0})), w, h, LINUX)


async def test_a_scale_missing_is_left_out_none_is_a_grey_row(hz):
    hz.docs["scales"]["0"]["S"] = {"Scale": None, "Text": None}
    k = by_key(await poll(hz, quakes=False))
    assert "space/S" not in k and "space/G" in k and "scales/error" not in k
    hz.docs["scales"]["0"] = {"DateStamp": "2026-12-19"}
    k = by_key(await poll(hz, quakes=False))
    assert k["scales/error"].severity is Severity.UNKNOWN and k["scales/error"].title == "NOAA scales (SWPC)"


async def test_alert_time_stamp_is_cleaned(hz):
    hz.docs["alerts"][0]["issue_datetime"] = "2026-12-19 08:12:34.123"
    snap = await poll(hz, quakes=False)
    (al,) = [i for i in snap.items if i.labels["kind"] == "alert"]
    assert al.detail == "issued 2026-12-19 08:12 UTC"


def test_widget_options_schemas():
    from ttywall.plugins.hazards import LocationError
    for w in HazardsPlugin.widgets.values():
        if hasattr(w, "options_schema"):
            jsonschema.Draft202012Validator.check_schema(w.options_schema)
    jsonschema.validate({"max": 5}, HazardsPlugin.widgets["quakes"].options_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"max": 0}, HazardsPlugin.widgets["quakes"].options_schema)
    assert issubclass(LocationError, ValueError)


def test_location_as_grid_square():
    assert parse_location("JJ00aa") == pytest.approx((1 / 48, 1 / 24))


async def test_gdacs_is_off_by_default(hz):
    snap = await poll(hz)
    assert hz.count("gdacs") == 0 and "disasters" not in snap.facts
    assert "credit" not in snap.facts


async def test_gdacs_events_levels_distance_and_no_position(hz):
    snap = await poll(hz, quakes=False, space=False, gdacs=True)
    assert "GDACS" in snap.facts["credit"] and snap.facts["credit_required"] is True     # #805
    k = by_key(snap)
    assert list(k) == ["gdacs/TC2", "gdacs/FL1"]  # green, ended long ago, earthquake and the broken one are out
    assert all(i.severity is Severity.OK for i in snap.items)
    assert int(k["gdacs/FL1"].labels["distance_km"]) % 50 == 0
    assert snap.facts["disasters"] == 2 and snap.facts["disasters_red"] == 1 and snap.facts["disaster_nearest_km"]
    q = hz.queries[0]
    assert q == {"eventlist": "FL;TC;VO", "alertlevel": "Orange;Red", "fromdate": "2026-12-12", "todate": "2026-12-19"}
    assert hz.violations == []
    blob = json.dumps([i.__dict__ for i in snap.items], default=str)
    assert "-20.0" not in blob and "22.0" not in blob  # no coordinate of an event, none of yours


async def test_gdacs_thresholds_radius_types_and_no_location(hz):
    k = by_key(await poll(hz, quakes=False, space=False, gdacs=True, gdacs_min_level="green",
                          warn_gdacs_level="orange", crit_gdacs_level="red"))
    assert k["gdacs/TC2"].severity is Severity.CRIT and k["gdacs/FL1"].severity is Severity.WARN
    assert k["gdacs/VO3"].severity is Severity.OK
    k = by_key(await poll(hz, quakes=False, space=False, gdacs=True, gdacs_radius_km=1000, gdacs_cyclones=False))
    assert list(k) == ["gdacs/FL1"]
    snap = await poll(hz, secrets={}, quakes=False, space=False, gdacs=True, gdacs_radius_km=1000)
    assert len(snap.items) == 2 and all(i.labels["distance_km"] == "" for i in snap.items)


async def test_gdacs_keeps_current_events_with_an_old_bulletin(hz):
    hz.docs["gdacs"]["features"] = [
        disaster("FL", 7, "Orange", 1.0, 2.0, "Current flood", start="2026-11-20T01:00:00", end="2026-12-15T01:00:00"),
        disaster("FL", 8, "Orange", 1.0, 2.0, "Ended flood", current=False, end="2026-12-17T01:00:00")]
    snap = await poll(hz, quakes=False, space=False, gdacs=True, gdacs_days=0)
    assert list(by_key(snap)) == ["gdacs/FL7"] and hz.queries[-1]["fromdate"] == "2026-12-12"
    await poll(hz, quakes=False, space=False, gdacs=True, gdacs_days=30)
    assert hz.queries[-1]["fromdate"] == "2026-11-19"


async def test_gdacs_empty_answer_and_failure(hz):
    hz.status = {"gdacs": 204}
    snap = await poll(hz, space=False, gdacs=True)
    assert snap.facts["disasters"] == 0 and "gdacs/error" not in by_key(snap)
    hz.status = {"gdacs": 503}
    assert by_key(await poll(hz, space=False, gdacs=True))["gdacs/error"].severity is Severity.UNKNOWN
    with pytest.raises(ConnectionError):
        await poll(hz, quakes=False, space=False, gdacs=True)


async def test_golden_disasters(hz):
    snap = await poll(hz, quakes=False, space=False, gdacs=True, warn_gdacs_level="orange", crit_gdacs_level="red")
    check_golden("hazards_disasters", HazardsPlugin.widgets["disasters"]({}), view_of(snap, now=NOW))


async def test_map_points_do_not_depend_on_the_location(hz):
    """#540: the map page's facts are the same with and without a location and a radius, and hold no distance."""
    near = await poll(hz, space=False, radius_km=200)
    anywhere = await poll(hz, secrets={}, space=False)
    assert near.facts["map_quakes"] == anywhere.facts["map_quakes"]
    assert [r[:3] for r in near.facts["map_quakes"]] == [[-30.0, 100.0, 5.5], [10.5, 20.5, 4.6], [11.0, 21.0, 6.1]]
    assert near.facts["quakes"] == 2 and near.facts["map_period"] == "day" and near.facts["map_min_magnitude"] == 4.0


async def test_region_widget(hz):
    snap = await poll(hz, space=False, warn_magnitude=6)
    v = view_of(snap, now=NOW)
    check_golden("hazards_region", HazardsPlugin.widgets["region"]({"region": "world"}), v)
