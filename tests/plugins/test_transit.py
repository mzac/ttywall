"""transit plugin against a fake GTFS-realtime agency (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes import transit as ft
from tests.plugins.fakes.transit import FakeTransit
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _gtfsrt as rt
from ttywall.plugins.base import validate_options
from ttywall.plugins.transit import TransitPlugin
from ttywall.render.term import LINUX

NOW = 1_800_000_000


@pytest.fixture
async def agency():
    a = FakeTransit()
    await a.start()
    a.trips = ft.feed(NOW - 5, [
        ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 120, 0)])),
        ft.entity("e2", ft.trip_update("T2", "R1", [ft.stop_update("S1", NOW + 600, 180)])),
        ft.entity("e3", ft.trip_update("T3", "R2", [ft.stop_update("S1", NOW + 900), ft.stop_update("S2", NOW + 300, -60)])),
    ])
    a.alerts = ft.feed(NOW - 5, [])
    yield a
    await a.stop()


def make(a, plugin=None, secrets=None, **config):
    cfg = {"trip_updates_url": a.url + "/trips", "stops": ["S1"], **config}
    return Harness(plugin or TransitPlugin(now=lambda: NOW), cfg, secrets=secrets)


async def poll(a, plugin=None, secrets=None, **config):
    h = make(a, plugin, secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def deps(snap):
    return [i for i in snap.items if i.labels["kind"] == "departure"]


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(TransitPlugin.config_schema)
    validate_options(TransitPlugin, {"id": "t", "type": "transit", "trip_updates_url": "https://transit.example.com/tu",
                                     "stops": ["S1"], "routes": ["R1"], "interval": "30s"})
    for bad in ({"id": "t", "type": "transit", "stops": ["S1"]},
                {"id": "t", "type": "transit", "trip_updates_url": "https://x.example.com", "stops": []},
                {"id": "t", "type": "transit", "trip_updates_url": "https://x.example.com", "stops": ["a"], "departures": 0},
                {"id": "t", "type": "transit", "trip_updates_url": "https://x.example.com", "stops": ["a"],
                 "api_key_header": "bad header\n"},
                {"id": "t", "type": "transit", "trip_updates_url": "https://x.example.com", "stops": ["a"], "api_key": "x"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TransitPlugin, bad)
    assert TransitPlugin.api == 1


def test_reader_rejects_garbage_and_survives_truncation():
    good = ft.feed(NOW, [ft.entity("e", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 60)]))])
    assert rt.parse_feed(good).trips[0].stops[0].time == NOW + 60
    for n in range(len(good)):  # every truncation either parses or raises ValueError, never anything else
        try:
            rt.parse_feed(good[:n])
        except ValueError:
            pass
    for bad in (b"\xff\xff\xff", b"\x0a\x7f", b"\x00", b"\x0b"):
        with pytest.raises(ValueError):
            rt.parse_feed(bad)
    assert rt.parse_feed(b"").trips == []
    neg = ft.feed(NOW, [ft.entity("e", ft.trip_update("T", "R", [ft.stop_update("S", NOW, -120)]))])
    assert rt.parse_feed(neg).trips[0].stops[0].delay == -120


async def test_healthy_board_with_names_and_delay(agency):
    snap = await poll(agency, static_url=agency.url + "/static")
    d = deps(snap)
    assert [(i.labels["route"], i.labels["dest"]) for i in d] == [("10", "Harbour"), ("10", "Airport"), ("22", "Central")]
    assert all(i.severity is Severity.OK for i in d)
    assert snap.facts["departures"] == 3 and snap.facts["stop/S1/next_minutes"] == 2 and snap.facts["static_names"] is True
    assert d[1].labels["delay"] == "180"


async def test_works_without_static_names(agency):
    snap = await poll(agency)
    assert [i.labels["route"] for i in deps(snap)] == ["R1", "R1", "R2"] and snap.facts["static_names"] is False


async def test_filters_stops_routes_window_and_count(agency):
    assert len(deps(await poll(agency, stops=["S1", "S2"]))) == 4
    assert [i.labels["route"] for i in deps(await poll(agency, routes=["R2"]))] == ["R2"]
    assert len(deps(await poll(agency, departures=2))) == 2
    assert len(deps(await poll(agency, look_ahead_minutes=5))) == 1  # only T1 within 5 min
    assert deps(await poll(agency, stops=["S9"])) == []


async def test_cancelled_next_departure_is_warn_and_clears(agency):
    agency.trips = ft.feed(NOW, [
        ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 120)], rel=rt.CANCELED)),
        ft.entity("e2", ft.trip_update("T2", "R1", [ft.stop_update("S1", NOW + 600)]))])
    snap = await poll(agency)
    d = deps(snap)
    assert d[0].severity is Severity.WARN and d[0].labels["cancelled"] == "1" and d[0].detail == "cancelled"
    assert d[1].severity is Severity.OK and snap.facts["cancelled"] == 1
    assert snap.facts["stop/S1/next_minutes"] == 10  # the cancelled one is not "next"
    agency.trips = ft.feed(NOW, [ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 120)]))])
    assert deps(await poll(agency))[0].severity is Severity.OK
    # a cancelled later departure is only info
    agency.trips = ft.feed(NOW, [
        ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 120)])),
        ft.entity("e2", ft.trip_update("T2", "R1", [ft.stop_update("S1", rel=rt.SKIPPED)]))])
    d = deps(await poll(agency))
    assert d[1].labels["cancelled"] == "1" and d[1].severity is Severity.INFO


async def test_cancelled_trip_without_stop_times_needs_a_route_filter(agency):
    agency.trips = ft.feed(NOW, [ft.entity("e1", ft.trip_update("T9", "R2", rel=rt.CANCELED))])
    assert (await poll(agency)).items == ()
    snap = await poll(agency, routes=["R2"])
    c = by_key(snap)["cancel/T9"]
    assert c.severity is Severity.WARN and c.labels["kind"] == "cancellation"


async def test_delay_threshold_and_severity_overrides(agency):
    agency.trips = ft.feed(NOW, [ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 120, 720)]))])
    d = deps(await poll(agency))[0]
    assert d.severity is Severity.INFO and "delayed 12 min" in d.detail
    assert deps(await poll(agency, delay_warn_minutes=15))[0].severity is Severity.OK
    assert deps(await poll(agency, severity={"delayed": "crit"}))[0].severity is Severity.CRIT


async def test_alerts_active_period_scope_and_severity(agency):
    agency.alerts = ft.feed(NOW, [
        ft.entity("a1", alert_bytes=ft.alert("Line 10 suspended", "Buses replace trams", routes=["R1"], effect=1)),
        ft.entity("a2", alert_bytes=ft.alert("Other route", routes=["R9"], effect=1)),
        ft.entity("a3", alert_bytes=ft.alert("Stop closed", stops=["S1"], effect=9, severity=rt.SEV_SEVERE)),
        ft.entity("a4", alert_bytes=ft.alert("Future work", routes=["R1"], effect=4, period=(NOW + 3600, NOW + 7200))),
        ft.entity("a5", alert_bytes=ft.alert("Lift out of order", routes=["R1"], effect=11)),
        ft.entity("a6", alert_bytes=ft.alert("Network notice", agency=True)),
        ft.entity("a7", alert_bytes=ft.alert("Past work", routes=["R1"], effect=4, period=(NOW - 7200, NOW - 3600)))])
    snap = await poll(agency, alerts_url=agency.url + "/alerts", static_url=agency.url + "/static")
    al = {i.title: i for i in snap.items if i.labels["kind"] == "alert"}
    assert set(al) == {"Line 10 suspended", "Stop closed", "Lift out of order", "Network notice"}
    assert al["Line 10 suspended"].severity is Severity.WARN and al["Line 10 suspended"].labels["routes"] == "10"
    assert al["Stop closed"].severity is Severity.CRIT
    assert al["Lift out of order"].severity is Severity.INFO and al["Network notice"].severity is Severity.INFO
    assert snap.facts["alerts"] == 4
    assert by_key(await poll(agency, alerts_url=agency.url + "/alerts", severity={"alert": "crit"}))
    agency.alerts = ft.feed(NOW, [])  # clears
    assert not [i for i in (await poll(agency, alerts_url=agency.url + "/alerts")).items if i.labels["kind"] == "alert"]


async def test_combined_feed_serves_alerts_without_a_second_request(agency):
    agency.trips = ft.feed(NOW, [ft.entity("a", alert_bytes=ft.alert("Detour", routes=["R1"], effect=4)),
                                 ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 60)]))])
    snap = await poll(agency, alerts_url=agency.url + "/trips")
    assert snap.facts["alerts"] == 1 and agency.count("/trips") == 1


async def test_api_key_goes_in_the_configured_header_only(agency, caplog):
    caplog.set_level(logging.DEBUG)
    agency.key = "K3Y-MARKER"
    with pytest.raises(AuthError) as e:
        await poll(agency, secrets={"api_key": "wrong"})
    assert "K3Y-MARKER" not in str(e.value) and "wrong" not in str(e.value)
    with pytest.raises(AuthError):
        await poll(agency)
    snap = await poll(agency, secrets={"api_key": "K3Y-MARKER"})
    assert snap.facts["departures"] == 3
    assert "K3Y-MARKER" not in repr(snap) + repr(snap.facts) + caplog.text
    agency.key = None
    await poll(agency, secrets={"api_key": "abc"}, api_key_header="X-Custom")
    assert agency.headers_seen[-1].get("X-Custom") == "abc"


async def test_unreachable_http_error_and_malformed_answers_raise(agency):
    agency.status_override = 503
    with pytest.raises(ConnectionError):
        await poll(agency)
    agency.status_override = None
    agency.trips = b"\xff\xff not protobuf"
    with pytest.raises(ValueError, match="unexpected answer"):
        await poll(agency)
    agency.trips = ft.feed(NOW - 3600, [])
    with pytest.raises(ValueError, match="stale"):
        await poll(agency)
    await agency.stop()
    with pytest.raises(Exception):
        await poll(agency)


async def test_static_failure_degrades_to_ids_and_is_not_retried_every_poll(agency):
    agency.static = b"not a zip"
    t = [NOW]
    p = TransitPlugin(now=lambda: t[0])
    snap = await poll(agency, p, static_url=agency.url + "/static")
    assert snap.facts["static_names"] is False and deps(snap)[0].labels["route"] == "R1"
    await poll(agency, p, static_url=agency.url + "/static")
    assert agency.count("/static") == 1
    t[0] += 700
    agency.trips = ft.feed(t[0], [ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", t[0] + 60)]))])
    agency.static = ft.static_zip()
    snap = await poll(agency, p, static_url=agency.url + "/static")
    assert snap.facts["static_names"] is True and agency.count("/static") == 2


async def test_static_is_cached_for_a_day_and_kept_when_the_refresh_fails(agency):
    t = [NOW]
    p = TransitPlugin(now=lambda: t[0])
    await poll(agency, p, static_url=agency.url + "/static")
    await poll(agency, p, static_url=agency.url + "/static")
    assert agency.count("/static") == 1
    t[0] += 25 * 3600
    agency.trips = ft.feed(t[0], [ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", t[0] + 60)]))])
    agency.status_override = None
    agency.static = b"broken"
    snap = await poll(agency, p, static_url=agency.url + "/static")
    assert snap.facts["static_names"] is True and deps(snap)[0].labels["route"] == "10"


async def test_read_only(agency):
    await poll(agency, alerts_url=agency.url + "/alerts", static_url=agency.url + "/static")
    assert agency.violations == [] and all(m == "GET" for m, _ in agency.requests)


async def test_test_method(agency):
    h = make(agency)
    assert await h.plugin.test(h.ctx) == "connected; 3 departures at 1 stops, 0 alerts"
    await h.sessions.close()


async def test_untrusted_text_is_flattened(agency):
    agency.alerts = ft.feed(NOW, [ft.entity("a", alert_bytes=ft.alert("Line\n10\tdown " + "x" * 500, "d\r\ne" * 100,
                                                                     routes=["R1"], effect=1))])
    snap = await poll(agency, alerts_url=agency.url + "/alerts")
    a = [i for i in snap.items if i.labels["kind"] == "alert"][0]
    assert "\n" not in a.title + a.detail and len(a.title) <= 80 and len(a.detail) <= 140


async def test_widget_golden_frames(agency):
    agency.trips = ft.feed(NOW, [
        ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", NOW + 20, 0)])),
        ft.entity("e2", ft.trip_update("T2", "R1", [ft.stop_update("S1", NOW + 600, 480)])),
        ft.entity("e3", ft.trip_update("T3", "R2", [ft.stop_update("S1", NOW + 900, 0), ft.stop_update("S2", NOW + 300, -60)])),
        ft.entity("e4", ft.trip_update("T9", "R2", [ft.stop_update("S2", NOW + 200)], rel=rt.CANCELED))])
    agency.alerts = ft.feed(NOW, [
        ft.entity("a1", alert_bytes=ft.alert("Line 10 suspended", "Buses replace trams between Main Street and Library",
                                              routes=["R1"], effect=1)),
        ft.entity("a2", alert_bytes=ft.alert("Stop closed", "Use Library", stops=["S1"], effect=9, severity=rt.SEV_SEVERE))])
    snap = await poll(agency, stops=["S1", "S2"], alerts_url=agency.url + "/alerts", static_url=agency.url + "/static")
    view = view_of(snap, now=NOW)
    check_golden("transit_board", TransitPlugin.widgets["board"]({}), view)
    check_golden("transit_alerts", TransitPlugin.widgets["alerts"]({}), view)
    one = await poll(agency, static_url=agency.url + "/static")
    check_golden("transit_board_single", TransitPlugin.widgets["board"]({"max": 2}), view_of(one, now=NOW))


def test_widgets_survive_empty_and_tiny_views():
    from ttywall.core.state import Snapshot
    for name in ("board", "alerts"):
        for w, h in ((40, 8), (1, 1), (0, 0)):
            render(TransitPlugin.widgets[name]({}), view_of(Snapshot()), w, h, LINUX)


async def test_keys_stay_stable_while_predictions_and_alert_text_change(agency):
    """An ack lives on the item key: a moving prediction or an edited alert text must not make a new problem."""
    def trips(t, delay):
        return ft.feed(NOW, [ft.entity("e1", ft.trip_update("T1", "R1", [ft.stop_update("S1", t, delay)]))])

    def alerts(text):
        return ft.feed(NOW, [ft.entity("a1", alert_bytes=ft.alert(text, routes=["R1"], effect=1))])

    agency.trips, agency.alerts = trips(NOW + 900, 720), alerts("Line 10 suspended")
    first = await poll(agency, alerts_url=agency.url + "/alerts")
    agency.trips, agency.alerts = trips(NOW + 960, 780), alerts("Line 10 suspended until 18:00")
    second = await poll(agency, alerts_url=agency.url + "/alerts")
    assert [i.key for i in first.items] == [i.key for i in second.items]
    assert deps(first)[0].key == "dep/S1/T1"


async def test_static_names_keep_only_this_instances_stops_and_routes():
    from ttywall.plugins.transit import load_static
    st = await load_static(ft.static_zip(), {"S1"}, {"R2"})
    assert set(st["stops"]) == {"S1"} and st["trips"] and all(r == "R2" for r, _ in st["trips"].values())
    assert set(st["routes"]) >= {"R1", "R2"}  # route names are small: all kept


async def test_redirects_are_followed_only_without_a_key(agency):
    snap = await poll(agency, static_url=agency.url + "/moved")
    assert snap.facts["static_names"] is True and agency.count("/static") == 1
    snap = await poll(agency, secrets={"api_key": "abc"}, static_url=agency.url + "/moved")
    assert snap.facts["static_names"] is False and agency.count("/static") == 1  # the key is not carried on
    agency.alerts = b""
    with pytest.raises(ConnectionError, match="redirects"):
        await poll(agency, secrets={"api_key": "abc"}, alerts_url=agency.url + "/moved")


async def test_alert_naming_a_stop_is_not_downgraded_by_an_agency_wide_entity(agency):
    agency.alerts = ft.feed(NOW, [ft.entity("a1", alert_bytes=ft.alert("Station closed", stops=["S1"], effect=1,
                                                                       agency=True))])
    snap = await poll(agency, alerts_url=agency.url + "/alerts")
    assert [i.severity for i in snap.items if i.labels["kind"] == "alert"] == [Severity.WARN]


async def test_skipped_stop_without_a_time_outside_the_window_is_not_shown(agency):
    agency.trips = ft.feed(NOW, [ft.entity("e1", ft.trip_update("T1", "R1", [
        ft.stop_update("S1", rel=rt.SKIPPED), ft.stop_update("S2", NOW + 6 * 3600)]))])
    assert deps(await poll(agency)) == []
    agency.trips = ft.feed(NOW, [ft.entity("e1", ft.trip_update("T1", "R1", [
        ft.stop_update("S1", rel=rt.SKIPPED), ft.stop_update("S2", NOW + 300)]))])
    assert deps(await poll(agency))[0].labels["cancelled"] == "1"


async def test_late_label_and_stop_facts_follow_the_options(agency):
    """#742: the departure board marks LATE by ``delay_warn_minutes`` and keeps a card for a stop without departures."""
    snap = await poll(agency, stops=["S1", "S9"], delay_warn_minutes=3, static_url=agency.url + "/static")
    assert [i.labels["late"] for i in deps(snap)] == ["", "1", ""]
    assert [s["id"] for s in snap.facts["stops"]] == ["S1", "S9"] and snap.facts["look_ahead_minutes"] == 60
    assert [i.labels["late"] for i in deps(await poll(agency))] == ["", "", ""]
