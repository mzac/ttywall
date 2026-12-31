"""metno plugin against the fake MET Norway API (synthetic data, coordinates 0,0)."""

from __future__ import annotations

import jsonschema
import pytest

from tests.plugins.fakes.metno import START, FakeMetNo
from tests.plugins.harness import Harness
from ttywall.plugins import _weather as wx
from ttywall.plugins.base import validate_options
from ttywall.plugins.metno import MetNoPlugin, wmo_of_symbol


@pytest.fixture
async def fake():
    f = FakeMetNo()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, location="0,0", **config):
    h = Harness(MetNoPlugin(now=lambda: START.timestamp() + 600), {"url": fake.url, "name": "Null Island", **config},
                secrets={"location": location} if location is not None else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_and_symbols():
    jsonschema.Draft202012Validator.check_schema(MetNoPlugin.config_schema)
    validate_options(MetNoPlugin, {"id": "m", "type": "metno", "units": "imperial", "location_env": "X"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(MetNoPlugin, {"id": "m", "type": "metno", "latitude": 1})
    assert wmo_of_symbol("heavyrainandthunder_day") == 95 and wmo_of_symbol("rainshowers_night") == 81
    assert wmo_of_symbol("nonsense") is None and wmo_of_symbol(None) is None


async def test_contract_facts(fake):
    snap = await poll(fake)
    f = snap.facts
    assert (f["credit"], f["licence"], f["credit_required"]) == ("MET Norway", "CC BY 4.0", True)     # #805
    assert (f["temperature"], f["humidity"], f["pressure"], f["wind"], f["wind_dir"]) == (10.0, 70.0, 1016.0, 18.0, 270.0)
    assert (f["temp_unit"], f["wind_unit"], f["pressure_unit"], f["rain_unit"]) == ("C", "km/h", "hPa", "mm")
    assert f["condition_code"] == "partly_cloudy" and f["place"] == "Null Island"
    assert len(f["hourly"]) == 24 and f["hourly"][0]["time"] == "2026-12-17T14:00"
    assert [r.get("is_day") for r in f["hourly"][:4]] == [True, None, None, False]     # only symbols with a sun say (#922)
    assert f["daily"][0]["date"] == "2026-12-17" and len(f["daily"]) == 3  # Dec 20 ends at 13:00: left out
    assert f["temp_high"] == f["high"]
    assert wx.check_facts(f, MetNoPlugin.weather_fields) == []
    assert f["is_day"] is True      # partlycloudy_day
    assert fake.violations == [] and len(fake.requests) == 1
    assert "lat=0.0000" in fake.requests[0][1] and "@" not in fake.user_agents[0]


async def test_imperial_and_options(fake):
    f = (await poll(fake, units="imperial", wind_unit="kn", hours=5, days=2, timezone="Europe/Oslo")).facts
    assert f["temperature"] == 50.0 and (f["temp_unit"], f["wind_unit"], f["rain_unit"]) == ("F", "kn", "in")
    assert f["wind"] == 9.7 and len(f["hourly"]) == 5 and len(f["daily"]) == 2
    assert f["hourly"][0]["time"] == "2026-12-17T15:00"   # Oslo is UTC+1 in December


@pytest.mark.parametrize("symbol,day", [("clearsky_day", True), ("clearsky_night", False), ("cloudy", None),
                                        ("clearsky_polartwilight", None)])
async def test_day_or_night_from_the_symbol(fake, monkeypatch, symbol, day):
    monkeypatch.setattr("tests.plugins.fakes.metno.SYMBOLS", [symbol])
    f = (await poll(fake)).facts
    assert wx.daylight(f, 0) is day
    assert f["condition_code"] == ("cloudy" if symbol == "cloudy" else "clear")


async def test_errors_do_not_leak_the_place(fake):
    fake.status_override = 503
    with pytest.raises(ConnectionError, match="HTTP 503") as e:
        await poll(fake, location="12.3456,65.4321")
    assert "12.3456" not in str(e.value)
    fake.status_override, fake.raw = None, '{"properties": {"timeseries": []}}'
    with pytest.raises(ValueError, match="unexpected answer"):
        await poll(fake)
    with pytest.raises(ValueError, match="location"):
        await poll(fake, location=None)


async def test_unreachable_and_scheduler_failed(fake):
    """No login exists: nothing is ever AuthError (auth_failed); an unreachable server fails the source, and the
    problem appears and clears when it answers again."""
    from tests.plugins.s2_helpers import Clock, scheduled, wait_state
    from ttywall.core.state import SourceState

    cfg = {"id": "mn", "type": "metno", "url": fake.url, "location_env": "TTYWALL_TEST_MN_LOC"}
    async with scheduled(Clock(), cfg, {"TTYWALL_TEST_MN_LOC": "0,0"}) as store:
        await wait_state(store, "mn", SourceState.FRESH)
        assert [i.key for i in store.view("mn").items] == ["current"]
    url = fake.url
    await fake.stop()
    cfg["url"] = url
    async with scheduled(Clock(), cfg, {"TTYWALL_TEST_MN_LOC": "0,0"}) as store:
        await wait_state(store, "mn", SourceState.FAILED)
        assert not store.view("mn").items


async def test_widget_golden_frames(fake):
    from tests.plugins.harness import SIZES, check_golden, view_of
    view = view_of(await poll(fake))
    for name in ("current", "hourly", "daily", "metar_line", "problems", "station_plot", "wind_components"):
        check_golden(f"metno_{name}", MetNoPlugin.widgets[name]({}), view, SIZES)


async def test_location_secret_never_leaks(fake, caplog):
    import json
    import logging

    from tests.plugins.harness import render, view_of
    from ttywall.render.term import LINUX

    caplog.set_level(logging.DEBUG)
    snap = await poll(fake, location="12.3456,-65.4321", name="")
    view = view_of(snap)
    screens = "".join(str(render(w({}), view, 160, 45, LINUX)) for w in MetNoPlugin.widgets.values())
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + screens
    blob += "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access"))
    for part in ("12.3", "65.4", "12.35", "65.43"):
        assert part not in blob


def test_check_config():
    assert MetNoPlugin.check_config({}, interval=1800) is None
    assert MetNoPlugin.check_config({}, interval=60)[0] == ["interval"]
    assert MetNoPlugin.check_config({"timezone": "Mars/Olympus"})[0] == ["timezone"]
    assert MetNoPlugin.check_config({"timezone": "Europe/Oslo"}) is None


async def test_bad_time_zone_is_named(fake):
    with pytest.raises(ValueError, match="time zone"):
        await poll(fake, timezone="Mars/Olympus")


async def test_deprecated_answer_and_six_hourly_days(fake):
    """203 (API version deprecated) still carries valid data; past 60 h the feed is 6-hourly and a day's high/low
    takes the periods' extremes."""
    fake.status, fake.hours = 203, 120
    f = (await poll(fake)).facts
    assert f["temperature"] == 10.0
    by_day = {d["date"]: d for d in f["daily"]}
    assert by_day["2026-12-20"]["high"] == 12.5 and by_day["2026-12-20"]["low"] == -3.5
    assert "2026-12-22" not in by_day   # the feed ends at 13:00 that day


async def test_overlapping_periods_count_rain_once(fake):
    """Rows that carry only a 6-hour period overlap the next rows: their rain is counted once, not per row."""
    fake.overlap = True
    by_day = {d["date"]: d for d in (await poll(fake)).facts["daily"]}
    # Dec 20 (UTC) = rows 58-71: 58 and 59 hourly (2 x 0.5), then 6-hour periods at 60 and 66 (1.0 each); the rows
    # 61-65 and 67-71 repeat a period already counted
    assert by_day["2026-12-20"]["rain"] == 3.0


async def test_redirect_loop_does_not_leak_the_place(fake):
    fake.redirect = True
    with pytest.raises(ConnectionError) as e:
        await poll(fake, location="12.3456,65.4321")
    assert "12.3456" not in str(e.value) and "65.4321" not in str(e.value)


async def test_location_as_grid_square(fake):
    snap = await poll(fake, location="jj00aa")
    assert snap.items or snap.facts
