"""tides plugin against fake NOAA, CHS and Open-Meteo servers (synthetic tide, invented stations)."""

from __future__ import annotations

import json
import logging
import math
from datetime import date, datetime, timedelta, timezone

import jsonschema
import pytest

from tests.plugins.fakes.tides import (AMPLITUDE, API_KEY, CHS_CODE, HIGH_AT, HOME, MEAN, NOAA_STATION, NOW,
                                       PERIOD, FakeTides)
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity, Snapshot
from ttywall.plugins import _tides as td
from ttywall.plugins.base import validate_options
from ttywall.plugins.tides import TidesPlugin, clock
from ttywall.render.term import LINUX, XTERM


@pytest.fixture
async def fake():
    f = FakeTides()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(fake, provider="noaa", secrets=None, at=None, **config):
    station = {"noaa": NOAA_STATION, "chs": CHS_CODE}.get(provider)
    cfg = {"provider": provider, "url": fake.url, **({"station": station} if station else {}), **config}
    if secrets is None:
        secrets = {"location": HOME} if provider == "model" else {}
    return Harness(TidesPlugin(now=at or Clock()), cfg, secrets=secrets)


async def poll(fake, provider="noaa", **kw):
    h = make(fake, provider, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_and_station_required():
    jsonschema.Draft202012Validator.check_schema(TidesPlugin.config_schema)
    validate_options(TidesPlugin, {"id": "t", "type": "tides", "provider": "chs", "station": "99999", "days": 8})
    for bad in ({"provider": "ukho"}, {"station": "../x"}, {"days": 9}, {"location": "1,2"}, {"datum": "XYZ"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(TidesPlugin, {"id": "t", "type": "tides", **bad})
    assert TidesPlugin.check_config({"provider": "noaa"}) == (["station"], "station-required")
    assert TidesPlugin.check_config({"provider": "model"}) is None


@pytest.mark.parametrize("provider", ["noaa", "chs", "model"])
async def test_healthy(fake, provider):
    snap = await poll(fake, provider)
    f = snap.facts
    assert snap.items == () and f["provider"] == provider and f["estimate"] is (provider == "model")
    nxt = f["next_high"]
    assert abs(nxt["t"] - HIGH_AT) <= 3600 and f["state"] == "rising" and f["next_low"]["t"] > nxt["t"]
    top = AMPLITUDE if provider == "model" else MEAN + AMPLITUDE   # the model is relative to mean sea level
    assert abs(nxt["height"] - top) < 0.05
    assert f["datum"] == {"noaa": "MLLW", "chs": "CD", "model": "MSL"}[provider]
    assert f["station_name"] == {"noaa": "Port Example", "chs": "Exampleton Harbour", "model": "Tides"}[provider]
    assert f["tz"] == {"noaa": "America/Halifax", "chs": "America/Halifax", "model": "Etc/GMT"}[provider]
    assert f["covers_until"] > NOW + 6 * 86400 and f["fetched"] == NOW
    assert f["sunrise"] < f["sunset"] and f["moon_phase"] and 0 <= f["moon_lit"] <= 100
    assert f["credit"] and f["licence"] and f["credit_required"] is (provider != "noaa")
    assert ("notice" in f) is (provider == "chs")
    assert f["springs_neaps"] in ("springs", "neaps", "between")
    assert not fake.violations and all(m == "GET" for m, _ in fake.requests)


async def test_chs_notice_names_the_user_and_curve_is_fetched_in_weeks(fake):
    f = (await poll(fake, "chs", licensee="Example Surf Shop")).facts
    assert "not to be used for navigation" in f["notice"] and "Example Surf Shop" in f["notice"]
    assert "Canadian Hydrographic Service" in f["credit"]
    assert sum("time-series-code=wlp&" in p for _, p in fake.requests) == 2


async def test_model_extrema_match_the_curve_within_one_sample(fake):
    f = (await poll(fake, "model")).facts
    for e in f["events"]:
        k = round((e["t"] - HIGH_AT) / (PERIOD / 2))
        assert abs(e["t"] - (HIGH_AT + k * PERIOD / 2)) <= 3600 and e["type"] == ("L" if k % 2 else "H")
    assert len(f["events"]) >= 16


def test_extrema_ignores_ripples_plateaus_gaps_and_ends():
    assert [e[1] for e in td.extrema(0, 60, [0, 1, 0.99, 1.0, 0])] == ["H"]   # a ripple is not a low
    assert [e[1] for e in td.extrema(0, 60, [0, 1, 1, 0, None, -1, 0])] == ["H", "L"]
    assert td.extrema(0, 60, [0, 1, 2, 3]) == [] and td.extrema(0, 60, [None, None]) == []


async def test_noaa_subordinate_station_draws_between_highs_and_lows(fake):
    fake.hilo_only = True
    f = (await poll(fake)).facts
    assert f["curve"]["heights"] == [] and abs(f["now_height"] - fake.height(NOW)) < 0.05


async def test_imperial_observations_and_units(fake):
    f = (await poll(fake, units="imperial", observations=True)).facts
    assert f["unit"] == "ft" and abs(f["next_high"]["height"] - (MEAN + AMPLITUDE) * td.FEET) < 0.05
    assert abs(f["observed_height"] - 1.234 * td.FEET) < 0.01 and f["water_temp"] == 52.7 and f["temp_unit"] == "F"
    chs = (await poll(fake, "chs", observations=True)).facts
    assert chs["observed_height"] == 1.5 and "water_temp" not in chs
    assert "observed_height" not in (await poll(fake)).facts


async def test_flags_only_with_a_threshold_appear_and_clear(fake):
    assert (await poll(fake)).items == ()
    snap = await poll(fake, high_above=2.0, low_below=0.5, alert_severity="warn", alert_hours=24)
    assert {i.key: i.severity for i in snap.items} == {"high_water": Severity.WARN, "low_water": Severity.WARN}
    assert "2.7 m" in snap.items[0].detail and "model" not in snap.items[0].detail
    assert (await poll(fake, high_above=3.0, low_below=0.1)).items == ()
    assert (await poll(fake, high_above=2.0, alert_hours=1)).items == ()
    model = await poll(fake, "model", high_above=1.0)
    assert model.items[0].severity is Severity.INFO and "model estimate" in model.items[0].detail


@pytest.mark.parametrize("provider", ["noaa", "chs", "model"])
async def test_outage_keeps_publishing_until_the_table_runs_short(fake, provider):
    at = Clock()
    h = make(fake, provider, at=at)
    try:
        first = await h.plugin.poll(h.ctx)
        fake.broken = True
        at.t = NOW + 3 * 86400
        snap = await h.plugin.poll(h.ctx)
        assert snap.facts["fetched"] == NOW and snap.facts["next_high"]["t"] > at.t
        assert snap.facts["events"] == first.facts["events"]
        v = view_of(snap, now=at.t)
        assert "predictions fetched 3d ago" in render(TidesPlugin.widgets["next"](), v, 60, 14, XTERM)
        at.t = first.facts["covers_until"] - 3600
        with pytest.raises(ConnectionError):
            await h.plugin.poll(h.ctx)
        assert not h.snaps  # already published by this instance: the failure alone is reported
    finally:
        await h.sessions.close()


async def test_restart_publishes_from_saved_state_offline_and_after_a_day_refetches(fake):
    at = Clock()
    h = make(fake, at=at)
    try:
        await h.plugin.poll(h.ctx)
        saved = h.ctx.load_state()
        assert len(json.dumps(saved)) < 48 * 1024
        n = len(fake.requests)
        at.t += 3600
        await h.plugin.poll(h.ctx)
        assert len(fake.requests) == n  # once a day
        at.t += 86400
        await h.plugin.poll(h.ctx)
        assert len(fake.requests) > n
        # a new instance, the network down: the saved table is used
        fake.broken = True
        h.plugin = TidesPlugin(now=at)
        assert (await h.plugin.poll(h.ctx)).facts["station_name"] == "Port Example"
        # short table after a restart: published once, then the failure
        at.t = saved["fetched"] + 12 * 86400
        h.plugin = TidesPlugin(now=at)
        for _ in range(2):
            with pytest.raises(ConnectionError):
                await h.plugin.poll(h.ctx)
        assert len(h.snaps) == 1
    finally:
        await h.sessions.close()


async def test_saved_table_of_another_station_is_not_used(fake):
    h = make(fake)
    try:
        await h.plugin.poll(h.ctx)
        fake.broken = True
        other = make(fake, station="8888888")
        other.ctx.save_state(h.ctx.load_state())
        with pytest.raises(ConnectionError):
            await other.plugin.poll(other.ctx)
        await other.sessions.close()
    finally:
        await h.sessions.close()


@pytest.mark.parametrize("provider", ["noaa", "chs", "model"])
async def test_unreachable_and_malformed_publish_nothing(fake, provider):
    for flag, error in (("broken", ConnectionError), ("garbage", ValueError)):
        setattr(fake, flag, True)
        with pytest.raises(error):
            await poll(fake, provider)
        setattr(fake, flag, False)


async def test_location_and_key_never_leave_the_plugin(fake, caplog):
    """The secret-leak test: marker secrets are searched for in facts, items, the saved state and the logs."""
    caplog.set_level(logging.DEBUG, logger="ttywall")
    secrets = {"location": HOME, "api_key": API_KEY}
    h = make(fake, "model", secrets=secrets, high_above=0.1)
    try:
        snap = await h.plugin.poll(h.ctx)
        blob = json.dumps([i.__dict__ for i in snap.items], default=str) + json.dumps(dict(snap.facts)) \
            + json.dumps(h.ctx.load_state()) + caplog.text
        for bad in (API_KEY, "10.1234", "20.5678", "10.12", "20.57"):
            assert bad not in blob
        assert "apikey=" in fake.requests[0][1]
    finally:
        await h.sessions.close()
    with pytest.raises(AuthError) as e:
        await poll(fake, "model", secrets={"location": HOME, "api_key": "ZZ-WRONG"})
    assert "ZZ-WRONG" not in str(e.value) and "10.12" not in str(e.value)
    for bad in ({}, {"location": "ZZSECRET,1"}):
        with pytest.raises(ValueError) as e2:
            await poll(fake, "model", secrets=bad)
        assert "ZZSECRET" not in str(e2.value)


async def test_a_removed_location_is_reported_although_a_table_is_saved(fake):
    h = make(fake, "model")
    other = make(fake, "model", secrets={})
    try:
        await h.plugin.poll(h.ctx)
        other.ctx.save_state(h.ctx.load_state())
        with pytest.raises(ValueError, match="location"):
            await other.plugin.poll(other.ctx)
    finally:
        await h.sessions.close()
        await other.sessions.close()


async def test_the_station_providers_ignore_the_location(fake):
    await poll(fake, "noaa", secrets={"location": HOME, "api_key": API_KEY})
    assert not any("10.12" in p or API_KEY in p for _, p in fake.requests)


async def test_test_button(fake):
    h = make(fake, "model")
    try:
        assert "model estimate" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


# ---- days, zones, clocks -----------------------------------------------------------------------------------------


def test_zones():
    assert td.noaa_zone(-8, True) == "America/Los_Angeles" and td.noaa_zone(-10, False) == "Pacific/Honolulu"
    assert td.noaa_zone(12, False) == "Etc/GMT-12" and td.noaa_zone(None, True) == "UTC"
    # subordinate stations do not say whether they keep summer time
    assert td.noaa_zone(-8, None, "CA", 37.8, -122.5) == "America/Los_Angeles"
    assert td.noaa_zone(-5, None, "", 38.0, -76.0) == "America/New_York"
    assert td.noaa_zone(-4, None, "PR", 18.0, -66.0) == "America/Puerto_Rico"
    assert td.noaa_zone(-10, None, "HI", 21.0, -157.0) == "Pacific/Honolulu"
    assert td.noaa_zone(-10, None, "AK", 52.0, -177.0) == "America/Adak"
    assert td.noaa_zone(-10, None, "AK", 60.0, -148.0) == "America/Anchorage"
    assert td.noaa_zone(-7, None, "", 24.0, -110.0) == "Etc/GMT+7"
    assert td.noaa_zone(-6, None, "", 19.0, -96.0) == "Etc/GMT+6"
    assert td.chs_zone("BC", "PAC", 49, -123) == "America/Vancouver"
    assert td.chs_zone("NL", "ATL", 47, -52) == "America/St_Johns"
    assert td.chs_zone("QC", "QUE", 47.4, -61.8) == "America/Halifax"
    assert td.chs_zone("", "", 0, 0) == "UTC"


def test_days_follow_the_station_zone_through_a_clock_change():
    tz = "America/Halifax"   # 2026-11-01 has 25 hours
    start = td.midnight(date(2026, 11, 1), tz)
    assert td.midnight(date(2026, 11, 2), tz) - start == 25 * 3600
    events = [[start + h * 3600, "H", 2.0] for h in (0, 12, 24.5, 25)]
    assert len(td.day_events(events, date(2026, 11, 1), tz)) == 3


def test_clock_formats():
    t = datetime(2026, 6, 15, 16, 56, tzinfo=timezone.utc)
    assert clock(t, "24h") == "16:56" and clock(t, "12h") == "4:56 PM" and clock(t, "12h", short=True) == "4:56p"
    assert clock(t.replace(hour=0), "12h") == "12:56 AM"


def _view(events, tz="UTC", **facts):
    return view_of(Snapshot(facts={
        "station_name": "Port Example", "unit": "m", "datum": "MLLW", "tz": tz, "hour_format": "24h", "days": 3,
        "estimate": False, "events": [{"t": t, "type": k, "height": h} for t, k, h in events],
        "curve": {"t0": 0, "step": 360, "heights": []}, "fetched": NOW, "sun": [], "moon_phase": "New moon",
        "moon_lit": 0, **facts}), now=NOW)


def test_table_with_one_two_and_five_tides_a_day():
    day = td.midnight(date(2026, 6, 15), "UTC")
    five = [(day + h * 3600, "H" if i % 2 == 0 else "L", 1.0 + i / 10) for i, h in enumerate((0.5, 5, 10, 15, 22))]
    one = [(day + 86400 + 12 * 3600, "H", 2.0)]
    three = [(day + 2 * 86400 + h * 3600, k, 1.0) for h, k in ((3, "L"), (11, "H"), (20, "L"))]
    text = render(TidesPlugin.widgets["table"](), _view(five + one + three), 40, 12, LINUX).split("--- fg")[0]
    for want in ("00:30", "05:00", "10:00", "15:00", "22:00", "12:00 2.0", "03:00", "20:00", "Today", "Tue 16"):
        assert want in text
    twelve = render(TidesPlugin.widgets["table"]({"hour_format": "12h"}), _view(five), 40, 8, LINUX)
    assert "12:30a" in twelve and "10:00p" in twelve


@pytest.mark.parametrize("hours", ["24h", "12h"])
def test_table_shows_negative_and_large_heights_whole(hours):
    day = td.midnight(date(2026, 6, 15), "UTC")
    v = _view([(day + 3600 * 10, "L", -12.3), (day + 3600 * 16, "H", 14.2), (day + 3600 * 22, "L", -0.04)])
    text = render(TidesPlugin.widgets["table"]({"hour_format": hours}), v, 40, 8, LINUX).split("--- fg")[0]
    assert "-12.3" in text and "14.2" in text and " 0.0" in text and "-0.0" not in text


async def test_an_oversized_answer_is_refused(fake, monkeypatch):
    monkeypatch.setattr("ttywall.plugins.tides.MAX_BYTES", 100)
    with pytest.raises(ValueError, match="too large"):
        await poll(fake)


def test_nav_note_estimate_and_empty():
    v = _view([(NOW + 3600, "H", 2.0)])
    for name in ("next", "table"):
        assert "Not for navigation" in render(TidesPlugin.widgets[name](), v, 40, 8, LINUX)
    est = _view([(NOW + 3600, "H", 2.0)], estimate=True)
    for name, cls in TidesPlugin.widgets.items():
        assert "model estimate" in render(cls(), est, 40, 8, LINUX), name
        assert render(cls(), view_of(Snapshot()), 40, 8, LINUX)


def test_springs_and_neaps_come_from_the_ranges():
    day = td.midnight(date(2026, 6, 15), "UTC")
    events = []
    for n, rng in enumerate((3.0, 2.8, 2.4, 2.0, 1.6, 1.2, 1.0, 1.0)):
        events += [[day + n * 86400 + 3600, "H", rng], [day + n * 86400 + 30000, "L", 0.0]]
    flat = {"t0": 0, "step": 360, "heights": []}
    assert td.springs_or_neaps(date(2026, 6, 15), "UTC", flat, events, "between") == "springs"
    assert td.springs_or_neaps(date(2026, 6, 21), "UTC", flat, events, "neaps") == "neaps"   # too few days: the moon
    assert td.springs_or_neaps(date(2026, 6, 15), "UTC", flat, events[:4], "between") == "between"


# ---- golden frames -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["board", "next", "curve", "table", "sun_moon", "problems"])
async def test_golden(fake, name):
    snap = await poll(fake, "noaa", timezone="UTC", high_above=2.0, alert_hours=24, alert_severity="warn")
    check_golden(f"tides_{name}", TidesPlugin.widgets[name](), view_of(snap, now=NOW))


async def test_golden_model_and_chs(fake):
    check_golden("tides_next_model", TidesPlugin.widgets["next"](), view_of(await poll(fake, "model"), now=NOW))
    check_golden("tides_table_chs", TidesPlugin.widgets["table"](),
                 view_of(await poll(fake, "chs", timezone="UTC"), now=NOW))
