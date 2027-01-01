"""gridmix plugin against fake providers (invented values)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.gridmix import DAY, KEY, NOW, FakeEia, FakeGridMix
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import AuthError
from ttywall.plugins import _gridmix as G
from ttywall.plugins._common import PoliteFetch
from ttywall.plugins.base import validate_options
from ttywall.plugins.gridmix import GridMixPlugin, build, greenest, not_published
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
PROVIDERS = ("energy_charts", "carbon_intensity", "eia", "hydroquebec")


@pytest.fixture
async def fake():
    f = FakeGridMix()
    await f.start()
    yield f
    await f.stop()


@pytest.fixture
async def eia():
    f = FakeEia()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(fake, provider="energy_charts", clock=None, secrets=None, **config):
    clock = clock or Clock()
    plugin = GridMixPlugin(now=clock)
    plugin._polite = PoliteFetch(per_hour=40, clock=clock)
    return Harness(plugin, {"url": fake.url, "provider": provider, "timezone": "UTC", **config}, secrets=secrets)


async def poll(fake, provider="energy_charts", **config) -> Snapshot:
    h = make(fake, provider, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def mix(snap):
    return {m["key"]: m for m in snap.facts["mix"]}


def series(snap, name):
    return next((s for s in snap.series if s.name == name), None)


def view(snap, now=NOW):
    return SourceView("t1", snap.items, snap.facts, SourceStatus(state=SourceState.FRESH, last_ok=now), now,
                      series={s.name: s for s in snap.series})


def test_schema_and_zones():
    jsonschema.Draft202012Validator.check_schema(GridMixPlugin.config_schema)
    for good in ({}, {"zone": "fr"}, {"provider": "carbon_intensity"}, {"provider": "carbon_intensity", "zone": "13"},
                 {"provider": "eia", "zone": "us48"}, {"provider": "hydroquebec"}):
        validate_options(GridMixPlugin, {"id": "g", "type": "gridmix", **good})
    for bad in ({"provider": "entsoe"}, {"zone": "zz"}, {"provider": "eia"}, {"provider": "eia", "zone": "a/b"},
                {"provider": "carbon_intensity", "zone": "19"}, {"provider": "hydroquebec", "zone": "on"},
                {"renewable": ["peat"]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(GridMixPlugin, {"id": "g", "type": "gridmix", **bad})


def test_series_words():
    keys = {n: G.ec_key(n) for n in (
        "hydro_pumped_storage_consumption", "hydro_pumped_storage", "cross_border_electricity_trading",
        "residual_load", "renewable_share_of_load", "load", "wind_offshore", "fossil_coal_derived_gas",
        "fossil_brown_coal_lignite", "fossil_oil", "geothermal", "waste", "others", "nuclear", "run_of_river")}
    assert list(keys.values()) == [None, "storage", None, None, None, "load", "wind", "gas", "coal", "oil",
                                   "geothermal", "waste", "other", "nuclear", "hydro"]


async def test_energy_charts(fake):
    snap = await poll(fake, zone="de")
    f = snap.facts
    assert snap.items == () and f["region"] == "Germany" and f["unit"] == "MW" and f["at"] == DAY + 13 * 3600
    assert list(mix(snap))[:4] == ["wind", "solar", "biomass", "hydro"]          # wind and solar, then renewables
    assert mix(snap)["hydro"]["mw"] == 2000.0 and mix(snap)["coal"]["mw"] == 7000.0
    assert f["load_mw"] == 60000.0 and f["share_of"] == "load"
    ren = f["wind_mw"] + f["solar_mw"] + 2000 + 4500
    assert f["renewable_pct"] == round(100 * ren / 60000, 1) and "renewable_change_1h" in f
    assert f["credit"] == "Energy-Charts.info" and f["licence"] == "CC BY 4.0" and f["credit_required"] is True
    assert f["greenest_measure"] == "renewable_pct" and f["greenest_to"] > f["greenest_from"]
    for name in ("day.wind", "day.solar", "day.load", "day.renewable"):
        assert series(snap, name).points[-1][0] == f["at"]
    assert series(snap, "day.wind").points[0][0] == DAY - 86400
    for name in ("forecast.wind", "forecast.solar", "forecast.load", "forecast.renewable"):
        assert series(snap, name).points[0][0] > f["at"]
    assert fake.violations == []


async def test_renewable_option(fake):
    snap = await poll(fake, renewable=["wind", "solar"])
    f = snap.facts
    assert f["renewable_pct"] == round(100 * (f["wind_mw"] + f["solar_mw"]) / f["load_mw"], 1)
    assert not mix(snap)["biomass"]["renewable"]


@pytest.mark.parametrize("licence", [None, "", "CC BY-NC 4.0", "CC BY-SA 4.0", "all rights reserved"])
async def test_zone_without_cc_by_is_refused(fake, licence):
    fake.license = licence
    with pytest.raises(ValueError, match="zone 'fr' is not published under CC BY 4.0"):
        await poll(fake, zone="fr")


async def test_a_missing_forecast_is_left_out(fake):
    fake.broken = {"type=wind", "signal"}
    snap = await poll(fake)
    assert series(snap, "forecast.solar") and not series(snap, "forecast.renewable")
    assert not series(snap, "forecast.wind") and "greenest_from" not in snap.facts


async def test_a_dropped_forecast_does_not_cost_the_mix(fake):
    fake.dropped = {"forecast", "signal", "fw48h"}
    snap = await poll(fake)
    assert snap.facts["mix"] and not series(snap, "forecast.solar")
    snap = await poll(fake, "carbon_intensity", zone="3")
    assert snap.facts["mix"] and not series(snap, "forecast.carbon")


async def test_not_faster_than_the_providers_step(fake):
    clock = Clock()
    h = make(fake, clock=clock)
    try:
        await h.plugin.poll(h.ctx)
        first = len(fake.requests)
        assert first == 5                        # the mix, the signal and three forecasts
        clock.t += 300
        await h.plugin.poll(h.ctx)
        assert len(fake.requests) == first
        clock.t += 600
        await h.plugin.poll(h.ctx)
        assert len(fake.requests) == first + 1   # the mix alone: the forecast is asked hourly
        clock.t += 3600
        await h.plugin.poll(h.ctx)
        assert len(fake.requests) == 2 * first + 1
    finally:
        await h.sessions.close()


async def test_stale_after(fake):
    assert (await poll(fake)).facts["at"]
    with pytest.raises(ValueError, match="15 minutes old"):
        await poll(fake, stale_after=10)
    assert (await poll(fake, stale_after=30)).facts["at"]


async def test_greenest_hours_say_tomorrow(fake):
    snap = await poll(fake)
    share = GridMixPlugin.widgets["share"]()
    assert "greenest tomorrow 09:15-13:15" in render(share, view(snap), 40, 8, LINUX)
    assert "greenest 09:15-13:15" in render(share, view(snap, now=snap.facts["greenest_start"]), 40, 8, LINUX)


async def test_carbon_intensity_national(fake):
    snap = await poll(fake, "carbon_intensity")
    f = snap.facts
    assert f["region"] == "Great Britain" and f["unit"] == "%" and f["share_of"] == "supply"
    assert mix(snap)["wind"]["mw"] is None and "wind_mw" not in f and f["wind_pct"] > 0
    assert round(sum(m["pct"] for m in f["mix"])) == 100
    assert f["renewable_pct"] == round(f["wind_pct"] + f["solar_pct"] + 2 + 5, 1)
    assert f["carbon_g_kwh"] > 0 and f["greenest_measure"] == "carbon_g_kwh" and f["greenest_from"]
    assert series(snap, "forecast.carbon") and series(snap, "day.carbon")
    assert f["credit"].startswith("National Energy System Operator") and f["licence"] == "CC BY 4.0"
    assert len(fake.requests) == 2 and fake.violations == []


async def test_carbon_intensity_region(fake):
    snap = await poll(fake, "carbon_intensity", zone="3")
    assert snap.facts["region"] == "Example Region"
    assert all("regionid/3" in p for _, p in fake.requests)
    assert series(snap, "forecast.renewable") and series(snap, "forecast.wind").unit == "%"


async def test_eia(eia):
    snap = await poll(eia, "eia", zone="ciso", secrets={"api_key": KEY})
    f = snap.facts
    assert f["region"] == "CISO" and f["at"] == DAY + 11 * 3600 and f["load_mw"] == 24000.0
    assert mix(snap)["storage"]["mw"] == 0.0 and mix(snap)["gas"]["mw"] == 9000.0
    assert series(snap, "forecast.load").points and "greenest_from" not in f
    assert f["credit"] == "Source: U.S. Energy Information Administration" and f["licence"] == "public domain"
    assert not any(KEY in u for u in eia.urls) and eia.violations == []


async def test_eia_key(eia, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError, match="needs an API key"):
        await poll(eia, "eia", zone="CISO")
    with pytest.raises(AuthError, match="refused") as e:
        await poll(eia, "eia", zone="CISO", secrets={"api_key": "wrong-MARKER"})
    snap = await poll(eia, "eia", zone="CISO", secrets={"api_key": KEY})
    assert "MARKER" not in str(e.value) + caplog.text + str(snap.facts) + str(snap.series) + str(eia.requests)


async def test_hydroquebec(fake):
    snap = await poll(fake, "hydroquebec")
    f = snap.facts
    assert f["region"] == "Québec" and f["at"] == DAY + 11 * 3600 + 1800 and f["share_of"] == "generation"
    assert "gas" not in mix(snap) and "load_mw" not in f          # thermal arrives later: not invented
    assert f["renewable_pct"] == 100.0 and mix(snap)["other_renewable"]["mw"] == 680.0
    assert f["credit"] == "Hydro-Québec" and f["licence"] == "CC BY-NC 4.0" and fake.violations == []


async def test_late_thermal_is_unknown_not_zero(fake):
    snap = await poll(fake, "hydroquebec")
    f = snap.facts
    assert f["missing"] == [{"key": "gas", "name": "Thermal", "renewable": False}]
    assert f["share_without"] == ["thermal"] and f["renewable_change_1h"] == 0.0
    for name in ("now", "share", "mix"):
        out = render(GridMixPlugin.widgets[name](), view(snap), 80, 24, XTERM)
        assert "without thermal" in out, (name, out)
    assert "Thermal" in (out := render(GridMixPlugin.widgets["now"](), view(snap), 40, 8, LINUX))
    assert "---  not published yet" in out and "Renewable 100% without thermal" in out
    day = render(GridMixPlugin.widgets["day"](), view(snap), 80, 24, XTERM)
    assert "last 24 h" in day and "^" not in day


def test_what_counts_as_not_published():
    t = G.Table()
    t.rows = {h * 3600.0: {"wind": 1.0, "solar": 0.0, "hydro": 2.0, "biomass": 1.0, "gas": 0.0} for h in range(10)}
    t.rows[0.0]["oil"] = 1.0                                   # seen once: not something this provider always sends
    t.rows[9 * 3600.0] = {"wind": 1.0, "hydro": 2.0, "biomass": 1.0, "solar": 0.0}
    t.load = {t_: 10.0 for t_ in t.rows}
    t.at = 9 * 3600.0
    assert not_published(t) == ["gas"]
    # a share of the load is not changed by a fossil source that is late, but it is by a renewable one
    f = build(t, provider="energy_charts", zone="de", renewable=G.RENEWABLE, tz="UTC", now=t.at + 900).facts
    assert f["missing"][0]["name"] == "Gas" and "share_without" not in f
    del t.rows[t.at]["solar"]
    f = build(t, provider="energy_charts", zone="de", renewable=G.RENEWABLE, tz="UTC", now=t.at + 900).facts
    assert f["share_without"] == ["solar"] and "renewable_change_1h" in f


def test_a_source_that_comes_and_goes_is_not_late():
    """A provider that leaves solar out at night: at 22:00 it is not "published later"."""
    t = G.Table(at=46 * 3600.0)
    t.rows = {h * 3600.0: {"wind": 1.0, **({"solar": 1.0} if 5 <= h % 24 < 21 else {})} for h in range(47)}
    assert not_published(t) == []


def test_greenest():
    pts = {NOW + i * 1800: (10.0 if 8 <= i < 16 else 1.0) for i in range(48)}
    assert greenest(pts, NOW) == (NOW + 8 * 1800, NOW + 16 * 1800, 10.0)
    assert greenest(pts, NOW, lowest=True)[2] == 1.0
    past = {NOW - 1800 + i * 900: 50.0 - i for i in range(60)}         # falling: the running period is the best start
    assert greenest(past, NOW + 60)[0] == NOW
    assert greenest({NOW: 1.0, NOW + 1800: 1.0}, NOW) is None


@pytest.mark.parametrize("provider", ["energy_charts", "carbon_intensity", "hydroquebec"])
async def test_unreachable_and_malformed(fake, provider):
    for status in (500, 429, 403):
        fake.status = status
        with pytest.raises(ConnectionError, match=str(status)):
            await poll(fake, provider)
    fake.status = 200
    for body in ("not json", "[1]", '{"data": 3}'):
        fake.body = body
        with pytest.raises(ValueError):
            await poll(fake, provider)
    fake.body = None
    h = Harness(GridMixPlugin(now=Clock()), {"url": "http://127.0.0.1:1", "provider": provider})
    with pytest.raises(OSError):
        await h.plugin.poll(h.ctx)
    await h.sessions.close()
    assert (await poll(fake, provider)).facts["mix"]          # and it clears


async def test_eia_malformed(eia):
    eia.status = 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(eia, "eia", zone="CISO", secrets={"api_key": KEY})
    eia.status, eia.body = 200, '{"response": {}}'
    with pytest.raises(ValueError, match="no data"):
        await poll(eia, "eia", zone="CISO", secrets={"api_key": KEY})


async def test_test_button(fake):
    h = make(fake)
    try:
        assert (await h.plugin.test(h.ctx)).startswith("connected; Germany: 6 sources, renewable ")
    finally:
        await h.sessions.close()


@pytest.mark.parametrize("name", ["now", "share", "day", "mix"])
async def test_golden(fake, name):
    snap = await poll(fake)
    check_golden(f"gridmix_{name}", GridMixPlugin.widgets[name](), view(snap), GOLDEN_SIZES)


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_widgets_every_provider(fake, eia, provider):
    snap = await poll(eia if provider == "eia" else fake, provider, zone="CISO" if provider == "eia" else "",
                      secrets={"api_key": KEY})
    for name, widget in GridMixPlugin.widgets.items():
        for w, h, prof in ((40, 8, LINUX), (80, 24, XTERM), (160, 45, LINUX_BLOCKS)):
            out = render(widget(), view(snap), w, h, prof)
            assert snap.facts["region"] in out, (name, out)
    assert "waiting" in render(GridMixPlugin.widgets["now"](), view_of(Snapshot(), now=NOW), 40, 8, LINUX)
