"""weatherlink plugin against a fake device (synthetic values)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.station import WLL, FakeStation
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugins import _weather as wx
from ttywall.plugins.base import validate_options
from ttywall.plugins.weatherlink import WeatherLinkPlugin
from ttywall.render.term import LINUX

NOW = 1_797_500_010.0
PATH = "/v1/current_conditions"


async def poll(mutate=None, **config):
    fake = FakeStation(PATH, WLL)
    if mutate:
        mutate(fake)
    await fake.start()
    h = Harness(WeatherLinkPlugin(now=lambda: NOW), {"url": fake.url, "name": "Roof", **config})
    try:
        snap = await h.plugin.poll(h.ctx)
        assert fake.violations == [] and [r[0] for r in fake.requests] == ["GET"]
        return snap
    finally:
        await h.sessions.close()
        await fake.stop()


def test_schema():
    jsonschema.Draft202012Validator.check_schema(WeatherLinkPlugin.config_schema)
    validate_options(WeatherLinkPlugin, {"id": "s", "type": "weatherlink", "url": "http://192.0.2.20", "units": "imperial"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(WeatherLinkPlugin, {"id": "s", "type": "weatherlink"})
    assert WeatherLinkPlugin.check_config({"url": "http://192.0.2.20"}, interval=30) is None
    assert WeatherLinkPlugin.check_config({"url": "192.0.2.20"})[0] == ["url"]
    assert WeatherLinkPlugin.check_config({}, interval=1)[0] == ["interval"]


async def test_weatherlink():
    f = (await poll()).facts
    assert (f["temperature"], f["dew_point"], f["feels_like"], f["humidity"]) == (20.0, 13.0, 20.0, 65.0)
    assert (f["wind"], f["wind_gust"], f["wind_dir"], f["wind_period"]) == (16.1, 32.2, 270, 120)
    assert (f["pressure"], f["pressure_station"], f["pressure_trend"]) == (1013.2, 982.1, -1.0)
    assert (f["rain_rate"], f["rain_today"], f["rain_month"], f["rain_year"]) == (1.0, 12.6, 20.0, 200.0)
    assert f["observed_ts"] == 1797500000 and f["indoor_temperature"] == 22.0
    assert wx.check_facts(f, WeatherLinkPlugin.weather_fields) == []


async def test_split_transmitters():
    def split(fake):
        rows = fake.body["data"]["conditions"]
        rows[0]["wind_speed_avg_last_2_min"] = None
        rows.insert(0, {"data_structure_type": 1, "txid": 2, "temp": None, "wind_speed_avg_last_2_min": 4.0})

    f = (await poll(split)).facts
    assert f["temperature"] == 20.0 and f["wind"] == 6.4
    with pytest.raises(ValueError, match="unexpected answer"):
        await poll(txid=5)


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
    fake = FakeStation(PATH, WLL)
    await fake.start()
    cfg = {"id": "st", "type": "weatherlink", "url": fake.url}
    async with scheduled(Clock(), cfg) as store:
        await wait_state(store, "st", SourceState.FRESH)
    await fake.stop()
    async with scheduled(Clock(), cfg) as store:
        await wait_state(store, "st", SourceState.FAILED)
        assert not store.view("st").items


async def test_no_marker_leaks(caplog):
    """There is no secret; a password someone put into the address (a proxy) still stays out of logs and snapshots."""
    caplog.set_level(logging.DEBUG)
    fake = FakeStation(PATH, WLL)
    await fake.start()
    h = Harness(WeatherLinkPlugin(now=lambda: NOW), {"url": fake.url.replace("//", "//user:MARKERpw@")})
    try:
        snap = await h.plugin.poll(h.ctx)
        blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str)
        blob += "".join(str(render(w({}), view_of(snap), 160, 45, LINUX)) for w in WeatherLinkPlugin.widgets.values())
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
    for name, widget in WeatherLinkPlugin.widgets.items():
        check_golden(f"weatherlink_{name}", widget({}), view, SIZES)
