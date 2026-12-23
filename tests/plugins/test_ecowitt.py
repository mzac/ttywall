"""ecowitt plugin against a fake device (synthetic values)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.station import ECOWITT, ECOWITT_METRIC, FakeStation
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugins import _weather as wx
from ttywall.plugins.base import validate_options
from ttywall.plugins.ecowitt import EcowittPlugin
from ttywall.render.term import LINUX

NOW = 1_797_500_010.0
PATH = "/get_livedata_info"


async def poll(mutate=None, **config):
    fake = FakeStation(PATH, ECOWITT)
    if mutate:
        mutate(fake)
    await fake.start()
    h = Harness(EcowittPlugin(now=lambda: NOW), {"url": fake.url, "name": "Roof", **config})
    try:
        snap = await h.plugin.poll(h.ctx)
        assert fake.violations == [] and [r[0] for r in fake.requests] == ["GET"]
        return snap
    finally:
        await h.sessions.close()
        await fake.stop()


def test_schema():
    jsonschema.Draft202012Validator.check_schema(EcowittPlugin.config_schema)
    validate_options(EcowittPlugin, {"id": "s", "type": "ecowitt", "url": "http://192.0.2.20", "units": "imperial"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(EcowittPlugin, {"id": "s", "type": "ecowitt"})
    assert EcowittPlugin.check_config({"url": "http://192.0.2.20"}, interval=30) is None
    assert EcowittPlugin.check_config({"url": "192.0.2.20"})[0] == ["url"]
    assert EcowittPlugin.check_config({}, interval=1)[0] == ["interval"]


async def test_imperial_gateway_metric_output():
    f = (await poll(timezone="UTC")).facts
    assert (f["temperature"], f["dew_point"], f["feels_like"], f["humidity"]) == (20.0, 13.0, 20.0, 65)
    assert (f["wind"], f["wind_gust"], f["wind_dir"], f["wind_unit"]) == (16.1, 32.2, 270, "km/h")
    assert (f["pressure"], f["pressure_station"], f["pressure_unit"]) == (1013.2, 982.1, "hPa")
    assert (f["rain_rate"], f["rain_today"], f["rain_month"], f["rain_year"]) == (2.5, 12.7, 50.8, 508.0)
    assert (f["solar"], f["uv"], f["indoor_temperature"], f["indoor_humidity"]) == (350.0, 3, 22.0, 45)
    assert f["lightning_dist"] == 20.0 and f["lightning_time"] == 1797499800
    assert wx.check_facts(f, EcowittPlugin.weather_fields) == []


async def test_metric_gateway_missing_values_and_piezo():
    f = (await poll(lambda fk: setattr(fk, "body", ECOWITT_METRIC), units="imperial")).facts
    assert (f["temperature"], f["temp_unit"], f["wind"], f["wind_unit"]) == (68.0, "F", 11.2, "mph")
    assert (f["pressure"], f["pressure_unit"], f["illuminance"]) == (29.92, "inHg", 12000)
    for absent in ("wind_gust", "wind_dir", "rain_today", "solar", "lightning_dist"):
        assert absent not in f
    f = (await poll(rain_gauge="piezo", units="imperial")).facts
    assert f["rain_today"] == 1.0 and "rain_month" not in f
    assert "lightning_dist" not in f   # no time zone set
    assert EcowittPlugin.check_config({"url": "http://192.0.2.20", "timezone": "Mars/Olympus"})[0] == ["timezone"]


async def test_bad_answers_fail():
    """Malformed, oversized or refused answers fail the source. The device has no sign-in: nothing is ever AuthError."""
    for raw in ("not json", "{}", "[]"):
        with pytest.raises(ValueError, match="unexpected answer"):
            await poll(lambda fk, raw=raw: setattr(fk, "raw", raw))
    with pytest.raises(ConnectionError, match="HTTP 500"):
        await poll(lambda fk: setattr(fk, "status", 500))
    with pytest.raises(ValueError, match="KiB"):
        await poll(lambda fk: setattr(fk, "raw", " " * 600_000))


async def test_unreachable_problem_appears_and_clears():
    fake = FakeStation(PATH, ECOWITT)
    await fake.start()
    cfg = {"id": "st", "type": "ecowitt", "url": fake.url}
    async with scheduled(Clock(), cfg) as store:
        await wait_state(store, "st", SourceState.FRESH)
    await fake.stop()
    async with scheduled(Clock(), cfg) as store:
        await wait_state(store, "st", SourceState.FAILED)
        assert not store.view("st").items


async def test_no_marker_leaks(caplog):
    """There is no secret; a password someone put into the address (a proxy) still stays out of logs and snapshots."""
    caplog.set_level(logging.DEBUG)
    fake = FakeStation(PATH, ECOWITT)
    await fake.start()
    h = Harness(EcowittPlugin(now=lambda: NOW), {"url": fake.url.replace("//", "//user:MARKERpw@")})
    try:
        snap = await h.plugin.poll(h.ctx)
        blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str)
        blob += "".join(str(render(w({}), view_of(snap), 160, 45, LINUX)) for w in EcowittPlugin.widgets.values())
        fake.status = 500
        with pytest.raises(ConnectionError) as e:
            await h.plugin.poll(h.ctx)
        blob += str(e.value)
        blob += "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access"))
        assert "MARKERpw" not in blob
    finally:
        await h.sessions.close()
        await fake.stop()


async def test_widget_golden_frames():
    view = view_of(await poll())
    for name, widget in EcowittPlugin.widgets.items():
        check_golden(f"ecowitt_{name}", widget({}), view, SIZES)
