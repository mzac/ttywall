"""marine plugin against fake Open-Meteo Marine, NDBC and NWS servers (synthetic sea, invented buoy)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.marine import API_KEY, BUOY, HOME, NOW, FakeMarine, alert, spec, txt
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.shore import relative, shore, swell_angle
from ttywall.plugin_api import AuthError, Severity, Snapshot
from ttywall.plugins import _ndbc as ndbc
from ttywall.plugins.base import validate_options
from ttywall.plugins.marine import COASTAL_EVENTS, NO_DATA, MarinePlugin
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

SHORE_WORDS = ("onshore", "offshore", "cross-shore", "from the left", "from the right", "straight in")


@pytest.fixture
async def fake():
    f = FakeMarine()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(fake, secrets=None, at=None, **config):
    cfg = {"url": fake.url, "buoy_url": fake.url, "nws_url": fake.url, "name": "Example Bay", **config}
    return Harness(MarinePlugin(now=at or Clock()), cfg, secrets={"location": HOME} if secrets is None else secrets)


async def poll(fake, **kw):
    h = make(fake, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema():
    jsonschema.Draft202012Validator.check_schema(MarinePlugin.config_schema)
    validate_options(MarinePlugin, {"id": "m", "type": "marine", "buoy": "46026", "beach_facing": 359, "days": 7})
    for bad in ({"buoy": "../x"}, {"beach_facing": 360}, {"days": 8}, {"location": "1,2"}, {"alerts": "canada"},
                {"wave_warn": -1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(MarinePlugin, {"id": "m", "type": "marine", **bad})


async def test_healthy_model_only(fake):
    snap = await poll(fake)
    f = snap.facts
    assert snap.items == () and f["place"] == "Example Bay" and "no_data" not in f and "beach_facing" not in f
    assert f["wave_period"] == 9.0 and f["swell_period"] == 13.0 and f["swell_direction"] == 285.0
    assert f["water_temp_from"] == "model" and f["height_unit"] == "m" and f["wind_unit"] == "kn"
    assert len(f["hourly"]["time"]) == 48 and f["hourly"]["time"][0] == NOW - 20 * 60
    assert f["daily"]["date"][0] == "2026-06-15" and len(f["daily"]["date"]) == 7
    assert f["daily"]["wave_height"][1] == 2.0 and f["daily"]["water_temp"][0] == pytest.approx(14.5, abs=0.1)
    assert f["credit"] == "Open-Meteo.com (CC BY 4.0)" and f["credit_required"] is True
    assert [p.split("?")[0] for _, p in fake.requests] == ["/v1/marine"] and not fake.violations


async def test_fresh_buoy_values_replace_the_model(fake):
    f = (await poll(fake, buoy=BUOY, alerts="nws")).facts
    assert (f["wave_height"], f["wave_period"], f["wave_direction"], f["wave_from"]) == (2.4, 14.0, 280.0, "buoy")
    assert (f["swell_height"], f["swell_period"], f["swell_direction"]) == (2.1, 13.8, 270.0)
    assert f["wind_wave_direction"] == 247.5 and f["water_temp"] == 14.5 and f["water_temp_from"] == "buoy"
    assert f["buoy_wind"] == 6.0 and f["buoy_name"] == BUOY and f["buoy_obs_age"] == 30 * 60      # of the waves, not the newer wind
    assert f["credit"] == "Open-Meteo.com (CC BY 4.0), NOAA NDBC, NWS" and len(f["credit"]) <= 80
    assert not fake.violations and all(m == "GET" for m, _ in fake.requests)


async def test_missing_values_and_a_buoy_without_wave_sensors(fake):
    fake.files = {"txt": txt(wvht="MM")}      # and no .spec (404)
    snap = await poll(fake, buoy=BUOY)
    f = snap.facts
    assert snap.items == () and "wave_from" not in f and f["wave_height"] < 2.4 and f["water_temp_from"] == "buoy"
    fake.files = {"txt": txt(wvht="MM", wtmp="MM")}
    f = (await poll(fake, buoy=BUOY)).facts
    assert f["water_temp_from"] == "model" and f["buoy_wind"] == 6.0


async def test_old_observations_are_not_used(fake):
    fake.files = {"txt": txt(age=200), "spec": spec(age=200)}
    snap = await poll(fake, buoy=BUOY)
    assert snap.items == () and "buoy_obs_age" not in snap.facts and snap.facts["water_temp_from"] == "model"


@pytest.mark.parametrize("how", ["empty", "missing", "html", "broken"])
async def test_a_failed_buoy_is_unknown_and_the_forecast_still_shows(fake, how):
    if how == "empty":
        fake.files = {"txt": "", "spec": ""}
    elif how == "missing":
        fake.files = {}
    elif how == "html":
        fake.garbage = {"ndbc"}
    else:
        fake.broken = {"ndbc"}
    snap = await poll(fake, buoy=BUOY)
    assert [(i.key, i.severity) for i in snap.items] == [("buoy", Severity.UNKNOWN)]
    assert snap.facts["wave_period"] == 9.0


def test_parser_takes_only_plausible_values():
    head = "#YY  MM DD hh mm WDIR WSPD WVHT WTMP\n"
    rows = ndbc.parse(head + "2026 06 15 12 00 999 nan 99999 inf\n2026 13 40 99 99 1 1 1 1\nshort\n"
                             "2026 06 15 11 50 90 5 1.5 1e3\n", NOW)
    assert {k: v for k, (v, _t) in rows.items()} == {"WDIR": 90, "WSPD": 5, "WVHT": 1.5}
    assert ndbc.parse(head, NOW) == {}
    for bad in ("", "<html>", "1 2 3"):
        with pytest.raises(ValueError):
            ndbc.parse(bad, NOW)


async def test_only_coastal_alert_types_become_items(fake):
    fake.alerts = [alert(1, "High Surf Warning", "Severe"), alert(2, "Rip Current Statement"),
                   alert(3, "Tornado Warning", "Extreme"), alert(4, "Winter Storm Warning", "Severe"),
                   alert(5, "Small Craft Advisory", "Minor")]
    assert (await poll(fake)).items == ()     # alerts are off by default
    assert not any("/alerts" in p for _, p in fake.requests)
    snap = await poll(fake, alerts="nws")
    assert snap.items[0].title == "High Surf Warning"      # worst first
    assert {(i.title, i.severity) for i in snap.items} == {
        ("High Surf Warning", Severity.WARN), ("Rip Current Statement", Severity.INFO),
        ("Small Craft Advisory", Severity.INFO)}
    assert snap.facts["alerts"] == 3
    hidden = await poll(fake, alerts="nws", alert_severity={"severe": "crit", "moderate": "ok", "minor": "ok"})
    assert [(i.title, i.severity) for i in hidden.items] == [("High Surf Warning", Severity.CRIT)]
    assert len(COASTAL_EVENTS) == 15


@pytest.mark.parametrize("flag", ["broken", "garbage"])
async def test_a_failed_alert_check_is_unknown(fake, flag):
    setattr(fake, flag, {"nws"})
    snap = await poll(fake, alerts="nws")
    assert [(i.key, i.severity) for i in snap.items] == [("alerts", Severity.UNKNOWN)]
    assert snap.facts["wave_height"]


async def test_a_wave_problem_appears_and_clears(fake):
    at = Clock()
    h = make(fake, at=at, buoy=BUOY, wave_warn=2.0)
    try:
        assert [i.severity for i in (await h.plugin.poll(h.ctx)).items] == [Severity.WARN]
        fake.files["txt"] = txt(wvht="1.2")
        fake.files["spec"] = spec()
        assert [i.severity for i in (await h.plugin.poll(h.ctx)).items] == [Severity.OK]
    finally:
        await h.sessions.close()


async def test_thresholds_are_opt_in_and_use_the_chosen_unit(fake):
    assert (await poll(fake, buoy=BUOY)).items == ()
    for cfg, sev in (({"wave_warn": 2.0}, Severity.WARN), ({"wave_warn": 2.0, "wave_crit": 2.4}, Severity.CRIT),
                     ({"wave_warn": 3.0}, Severity.OK), ({"wave_warn": 7.0, "height_unit": "ft"}, Severity.WARN),
                     ({"wave_warn": 8.0, "units": "imperial"}, Severity.OK)):
        (item,) = (await poll(fake, buoy=BUOY, **cfg)).items
        assert (item.key, item.severity) == ("waves", sev), cfg
    assert "7.9 ft (buoy)" in item.detail
    fake.inland = True
    (item,) = (await poll(fake, wave_warn=1)).items
    assert item.severity is Severity.UNKNOWN


@pytest.mark.parametrize("how", ["inland", "refuse_inland"])
async def test_no_model_coverage_says_so_instead_of_zeros(fake, how):
    setattr(fake, how, True)
    snap = await poll(fake)
    assert snap.facts["no_data"] is True and "wave_height" not in snap.facts
    for name in ("now", "swell", "outlook"):
        text = render(MarinePlugin.widgets[name](), view_of(snap, now=NOW), 60, 12, XTERM)
        assert NO_DATA in text and "0.0" not in text.split("--- fg")[0]


async def test_forecast_is_asked_every_30_minutes(fake):
    at = Clock()
    h = make(fake, at=at)
    try:
        await h.plugin.poll(h.ctx)
        at.t += 900
        await h.plugin.poll(h.ctx)
        assert len(fake.requests) == 1
        at.t += 900
        snap = await h.plugin.poll(h.ctx)
        assert len(fake.requests) == 2 and snap.facts["updated"] == NOW + 1800
    finally:
        await h.sessions.close()


async def test_unreachable_and_malformed_forecast(fake):
    for flag, error in (("broken", ConnectionError), ("garbage", ValueError)):
        setattr(fake, flag, {"marine"})
        with pytest.raises(error):
            await poll(fake)
        setattr(fake, flag, set())


async def test_location_and_key_never_leave_the_plugin(fake, caplog):
    """The secret-leak test: marker secrets are searched for in facts, items, the saved state and the logs."""
    caplog.set_level(logging.DEBUG, logger="ttywall")
    fake.alerts = [alert(1, "High Surf Warning")]
    snap = await poll(fake, secrets={"location": HOME, "api_key": API_KEY}, alerts="nws", buoy=BUOY, wave_warn=1)
    h_blob = json.dumps([i.__dict__ for i in snap.items], default=str) + json.dumps(dict(snap.facts)) + caplog.text
    for bad in (API_KEY, "10.1234", "20.5678", "10.12", "20.57"):
        assert bad not in h_blob
    sent = {p.split("?")[0]: p for _, p in fake.requests}
    assert "apikey=" in sent["/v1/marine"] and "apikey" not in sent["/alerts/active"]
    assert "10.12" not in sent[f"/data/realtime2/{BUOY}.txt"]
    with pytest.raises(AuthError) as e:
        await poll(fake, secrets={"location": HOME, "api_key": "ZZ-WRONG"})
    assert "ZZ-WRONG" not in str(e.value) and "10.12" not in str(e.value)
    for bad in ({}, {"location": "ZZSECRET,1"}):
        with pytest.raises(ValueError) as e2:
            await poll(fake, secrets=bad)
        assert "ZZSECRET" not in str(e2.value)


async def test_test_button(fake):
    h = make(fake, buoy=BUOY)
    try:
        assert await h.plugin.test(h.ctx) == "connected; Example Bay: waves 2.4 m"
    finally:
        await h.sessions.close()


# ---- shore words --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("facing", [0, 10, 90, 350])
def test_shore_words_around_the_compass(facing):
    want = ((0, "onshore"), (30, "onshore"), (31, "cross-onshore"), (59, "cross-onshore"), (60, "cross-shore"),
            (90, "cross-shore"), (120, "cross-shore"), (121, "cross-offshore"), (149, "cross-offshore"),
            (150, "offshore"), (180, "offshore"))
    for off, word in want:
        for side in (1, -1):
            assert shore((facing + side * off) % 360, facing) == word, (facing, off, side)


def test_swell_angle_and_no_beach():
    assert relative(5, 355) == 10 and relative(355, 5) == -10
    assert swell_angle(10, 350) == "straight in" and swell_angle(40, 0) == "from the right"
    assert swell_angle(320, 0) == "from the left" and swell_angle(180, 0) == "from behind"
    assert shore(90, None) is None and swell_angle(90, None) is None and shore(None, 90) is None


# ---- widgets ------------------------------------------------------------------------------------------------------


def _all(view, w=100, h=16, profile=XTERM, options=None):
    return {n: render(c(options) if n != "problems" else c(), view, w, h, profile).split("--- fg")[0]
            for n, c in MarinePlugin.widgets.items()}


async def test_shore_wording_only_with_a_beach(fake):
    plain = view_of(await poll(fake, buoy=BUOY), now=NOW)
    for text in _all(plain).values():
        assert not any(w in text for w in SHORE_WORDS)
    faced = _all(view_of(await poll(fake, buoy=BUOY, beach_facing=270), now=NOW))["now"]
    assert "swell comes straight in" in faced and "cross-onshore" not in faced and "onshore" in faced


async def test_units_and_12h(fake):
    view = view_of(await poll(fake, buoy=BUOY, units="imperial", hour_format="12h"), now=NOW)
    out = _all(view)
    assert "ft" in out["now"] and "58 F" in out["now"] and "kn" in out["now"] and "12:00p" in out["swell"]
    assert "12:00 " in _all(view, options={"hour_format": "24h"})["swell"]
    metric = view_of(await poll(fake, buoy=BUOY, wind_unit="kmh", height_unit="ft"), now=NOW)
    now = _all(metric)["now"]
    assert "14 C" in now or "15 C" in now
    assert "22 km/h" in now and "ft" in now


async def test_widgets_at_small_sizes_and_stale(fake):
    view = view_of(await poll(fake, buoy=BUOY, alerts="nws"), now=NOW)
    for profile in (LINUX, LINUX_BLOCKS, XTERM):
        for w, h in ((40, 8), (60, 10), (240, 67)):
            for text in _all(view, w, h, profile).values():
                assert text.strip()
    assert "buoy 30m ago" in _all(view, 40, 8)["now"]
    empty = view_of(Snapshot())
    for text in _all(empty).values():
        assert "no data" in text


async def test_the_swell_sparkline_starts_now_at_every_width(fake):
    """A narrow box must not cut the next hours off: only the first hours are high here."""
    snap = await poll(fake)
    heights = [5.0] * 6 + [1.0] * 42
    snap.facts["hourly"]["swell_height"] = heights
    for w in (40, 60, 100, 240):
        row = render(MarinePlugin.widgets["swell"](), view_of(snap, now=NOW), w, 8, XTERM).split("\n")
        line = next(r for r in row if "\u2588" in r)
        assert line.lstrip("|").startswith("\u2588") and "\u2581" in line, w


@pytest.mark.parametrize("name", ["now", "swell", "outlook", "problems"])
async def test_golden(fake, name):
    fake.alerts = [alert(1, "High Surf Advisory")]
    snap = await poll(fake, buoy=BUOY, alerts="nws", beach_facing=240, timezone="UTC", wave_warn=2)
    check_golden(f"marine_{name}", MarinePlugin.widgets[name](), view_of(snap, now=NOW))
