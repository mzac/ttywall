"""nws plugin against the fake api.weather.gov (synthetic data, coordinates 0,0)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.nws import START, FakeNws
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugins import _weather as wx
from ttywall.plugins.base import validate_options
from ttywall.plugins.nws import NwsPlugin, wmo_of_text
from ttywall.render.term import LINUX


@pytest.fixture
async def fake():
    f = FakeNws()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, location="0,0", at=600.0, plugin=None, polls=1, **config):
    h = Harness(plugin or NwsPlugin(now=lambda: START.timestamp() + at), {"url": fake.url, "name": "Null Island", **config},
                secrets={"location": location} if location is not None else {})
    try:
        for _ in range(polls):
            snap = await h.plugin.poll(h.ctx)
        return snap
    finally:
        await h.sessions.close()


def test_schema_and_texts():
    jsonschema.Draft202012Validator.check_schema(NwsPlugin.config_schema)
    validate_options(NwsPlugin, {"id": "n", "type": "nws", "units": "metric", "location_env": "X"})
    assert [wmo_of_text(t) for t in (
        "Sunny", "Mostly Sunny", "Partly Cloudy", "Mostly Cloudy", "Slight Chance Rain Showers then Sunny",
        "Heavy Rain", "Snow Showers", "Freezing Rain", "Chance Showers And Thunderstorms", "Areas Of Fog")] == \
        [0, 1, 2, 3, 80, 65, 85, 66, 95, 45]
    assert [wmo_of_text(t) for t in ("Areas Of Freezing Fog", "Ice Pellets", "Clear", "Gradual Clearing")] == [48, 66, 0, None]
    assert wmo_of_text("Breezy") is None and wmo_of_text(None) is None
    assert NwsPlugin.check_config({}, interval=60)[0] == ["interval"]
    assert NwsPlugin.check_config({}, interval=1800) is None


async def test_contract_facts(fake):
    f = (await poll(fake)).facts
    assert (f["temperature"], f["temp_unit"], f["humidity"], f["dew_point"]) == (50.0, "F", 70, 41.0)
    assert (f["wind"], f["wind_unit"], f["wind_dir"]) == (10.0, "mph", 270.0)  # "5 to 15 mph": the middle
    assert f["condition"] == "Partly Sunny" and f["condition_code"] == "partly_cloudy"
    assert len(f["hourly"]) == 24 and f["hourly"][0]["time"] == "2026-12-17T14:00:00-05:00"
    assert [r["is_day"] for r in f["hourly"][:5]] == [True] * 4 + [False]         # 14:00 to 18:00 (#922)
    assert [d["date"] for d in f["daily"]] == ["2026-12-17", "2026-12-18", "2026-12-19"]
    assert (f["temp_high"], f["temp_low"]) == (53, 35) and f["daily"][0]["pop"] == 10
    assert wx.check_facts(f, NwsPlugin.weather_fields) == []
    assert f["is_day"] is True and wx.daylight(f, 0) is True      # 14:00, the period says daytime
    assert fake.violations == [] and [r[1].split("?")[0] for r in fake.requests] == [
        "/points/0,0", "/gridpoints/XXX/1,2/forecast", "/gridpoints/XXX/1,2/forecast/hourly"]
    assert fake.user_agents[0].startswith("ttywall") and "@" not in fake.user_agents[0]


async def test_place_keeps_four_decimals(fake):
    await poll(fake, location="12.34567,-123.45010")
    assert fake.requests[0][1] == "/points/12.3457,-123.4501"


async def test_metric_evening_and_point_cache(fake):
    fake.evening = True
    f = (await poll(fake, units="metric", wind_unit="ms", hours=5, days=2, polls=2, at=5 * 3600)).facts
    assert (f["temperature"], f["temp_unit"], f["wind"], f["wind_unit"]) == (15.0, "C", 5.0, "m/s")
    assert f["temp_high"] is None and f["temp_low"] == 2 and len(f["hourly"]) == 5 and len(f["daily"]) == 2
    assert sum(r[1].startswith("/points/") for r in fake.requests) == 1


async def test_errors_do_not_leak_the_place(fake, caplog):
    caplog.set_level(logging.DEBUG)
    place = "12.3456,-65.4321"
    fake.points_status = 404
    with pytest.raises(ValueError, match="United States") as e:
        await poll(fake, location=place)
    assert "12.3" not in str(e.value)
    fake.points_status = 200
    fake.status_override = 503
    with pytest.raises(ConnectionError, match="HTTP 503") as e:
        await poll(fake, location=place)
    assert "XXX" not in str(e.value) and "12.3" not in str(e.value)
    fake.status_override, fake.raw = None, '{"properties": {"periods": []}}'
    with pytest.raises(ValueError, match="unexpected answer"):
        await poll(fake)
    with pytest.raises(ValueError, match="location"):
        await poll(fake, location=None)
    fake.raw, fake.forecast_path = None, "/elsewhere"
    with pytest.raises(ValueError, match="no forecast address"):
        await poll(fake)
    fake.forecast_path = "/gridpoints/XXX/1,2/forecast"
    snap = await poll(fake, location=place, name="")
    view = view_of(snap)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str)
    blob += "".join(str(render(w({}), view, 160, 45, LINUX)) for w in NwsPlugin.widgets.values())
    blob += "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access"))
    for part in ("12.3", "65.4", "XXX", "gridpoints/"):
        assert part not in blob


async def test_old_forecast_is_not_fresh(fake):
    with pytest.raises(ValueError, match="unexpected answer"):
        await poll(fake, at=100 * 3600)


async def test_problem_appears_and_clears(fake):
    """No login exists (nothing is ever AuthError): a failing source has no items; a good answer brings them."""
    fake.first_hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    cfg = {"id": "nw", "type": "nws", "url": fake.url, "location_env": "TTYWALL_TEST_NWS_LOC"}
    env = {"TTYWALL_TEST_NWS_LOC": "0,0"}
    fake.status_override = 500
    async with scheduled(Clock(), cfg, env) as store:
        await wait_state(store, "nw", SourceState.FAILED)
        assert not store.view("nw").items
    fake.status_override = None
    async with scheduled(Clock(), cfg, env) as store:
        await wait_state(store, "nw", SourceState.FRESH)
        assert [i.key for i in store.view("nw").items] == ["current"]


async def test_unreachable(fake):
    fake2 = FakeNws()
    await fake2.start()
    await fake2.stop()
    with pytest.raises(Exception) as e:
        await poll(fake2, location="12.3456,65.4321")
    assert "12.3456" not in str(e.value)


async def test_widget_golden_frames(fake):
    view = view_of(await poll(fake))
    for name in NwsPlugin.widgets:
        check_golden(f"nws_{name}", NwsPlugin.widgets[name]({}), view, SIZES)
