"""skycast against the fake Open-Meteo, 7Timer and GeoMet (synthetic data)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.skycast import NOW, FakeSkycast
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import skycast as sc
from ttywall.plugins.base import validate_options
from ttywall.render.term import LINUX, XTERM

HOUR = 3600
PLACE = "12.3456,-65.4321"
LEAKS = ("12.3", "65.4", "-65.", "synthetic-key")


@pytest.fixture
async def fake():
    f = FakeSkycast()
    await f.start()
    yield f
    await f.stop()


def harness(fake, location="0,0", key=None, clock=None, **config):
    plugin = sc.SkycastPlugin(now=clock or (lambda: fake.now), hosts=fake.hosts(), pause=0)
    secrets = {k: v for k, v in (("location", location), ("api_key", key)) if v is not None}
    return Harness(plugin, {"timezone": "UTC", **config}, secrets=secrets)


async def poll(fake, **kw):
    h = harness(fake, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def hour(facts, hh, day=10):
    """The index in ``hourly`` of hh:00 UTC on a day of February 2027."""
    import calendar

    return facts["hourly"]["t"].index(calendar.timegm((2027, 2, day, hh, 0, 0)))


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(sc.SkycastPlugin.config_schema)
    validate_options(sc.SkycastPlugin, {"id": "s", "type": "skycast", "seeing": "7timer", "location_env": "X"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(sc.SkycastPlugin, {"id": "s", "type": "skycast", "latitude": 1})
    check = sc.SkycastPlugin.check_config
    assert check({}, interval=3600) is None
    assert check({}, interval=60)[0] == ["interval"]
    assert check({"max_seeing": 2, "seeing": "geomet"})[0] == ["max_seeing"]
    assert check({"max_seeing": 2, "seeing": "7timer"}) is None


async def test_facts_without_a_seeing_provider(fake):
    """Default: Open-Meteo only. No seeing value anywhere, the jet stream is only the jet stream."""
    snap = await poll(fake)
    f = snap.facts
    assert (f["credit"], f["licence"], f["credit_required"]) == ("Open-Meteo.com CC BY 4.0", "CC BY 4.0", True)     # #805
    h = f["hourly"]
    assert len(h["t"]) == 96 and all(t % HOUR == 0 for t in h["t"]) and h["t"][0] <= NOW
    assert h["t"][0] % 86400 == 12 * HOUR          # from the noon before this night
    i = hour(f, 20)
    assert (h["cloud"][i], h["wind"][i], h["margin"][i], h["jet"][i], h["aod"][i], h["ok"][i]) == (5, 5, 3.0, 110, .06, True)
    assert h["ok"][hour(f, 3, 11)] is False        # dew
    assert f["good"][0] == {"start": h["t"][hour(f, 18)], "end": h["t"][hour(f, 3, 11)]}
    assert f["limits"] == {"max_cloud": 30, "max_wind": 20, "min_dew_margin": 1.0}
    assert (f["cloud"], f["now"]["cloud"], f["temp_unit"], f["wind_unit"]) == (40, 40, "C", "km/h")
    assert f["updated"] == int(NOW) and f["seeing_from"] is None and "Open-Meteo" in f["attribution"]
    blob = json.dumps(dict(f)).lower()
    assert "seeing_" not in blob.replace('"seeing_from": null', "") and "transparency" not in blob
    assert snap.items == ()
    assert set(fake.queries) == {"forecast", "air"} and fake.violations == []
    assert "@" not in fake.user_agents[0] and fake.user_agents[0].startswith("ttywall")


async def test_position_is_rounded_and_private(fake, caplog):
    caplog.set_level(logging.DEBUG)
    h = harness(fake, location=PLACE, key="synthetic-key", seeing="7timer", dew_warn=24, cloud_info=24)
    snap = await h.plugin.poll(h.ctx)
    assert fake.queries["forecast"][0]["latitude"] == "12.35" and fake.queries["7timer"][0]["lon"] == "-65.43"
    assert fake.queries["forecast"][0]["apikey"] == "synthetic-key"
    assert any(p.startswith("/customer/v1/forecast") for _, p in fake.requests)
    assert any(p.startswith("/customer/v1/air-quality") for _, p in fake.requests)
    assert "apikey" not in fake.queries["7timer"][0]
    view = view_of(snap, now=NOW)
    screens = "".join(render(w({}), view, 160, 45, LINUX) for w in sc.SkycastPlugin.widgets.values())
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts), h.ctx.load_state()], default=str) + screens
    blob += "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access"))
    for part in LEAKS:
        assert part not in blob
    for status, error in ((500, ConnectionError), (401, AuthError)):
        fake.status["forecast"] = status
        with pytest.raises(error) as e:
            await h.plugin.poll(h.ctx)
        assert not any(part in str(e.value) for part in LEAKS)
    await h.sessions.close()


async def test_7timer_index_scale_and_range(fake):
    f = (await poll(fake, seeing="7timer")).facts
    h = f["hourly"]
    assert f["seeing_from"] == "7timer" and f["seeing_scale"] == {"seeing": [1, 8], "transparency": [1, 8]}
    i = hour(f, 20)
    index = h["seeing_index"][i]
    assert h["seeing_arcsec"][i] == list(sc.SEVENTIMER_ARCSEC[index])
    assert sc.SEVENTIMER_ARCSEC[1] == (None, 0.5) and sc.SEVENTIMER_ARCSEC[8] == (2.5, None)
    assert -9999 not in h["transparency"] and None in h["transparency"]     # undefined: unknown
    assert h["seeing_index"][hour(f, 12)] is None                           # before the model run: unknown
    assert "non-commercial" in f["attribution"] and "7Timer" in f["credit"]


async def test_max_seeing_and_unknown_is_not_good(fake):
    f = (await poll(fake, seeing="7timer", max_seeing=1.25)).facts
    h = f["hourly"]
    for i, index in enumerate(h["seeing_index"]):
        if index is None:
            assert h["ok"][i] is not True
        elif sc.SEVENTIMER_ARCSEC[index][1] > 1.25:
            assert h["ok"][i] is False


async def test_geomet_hours_are_cached_and_limited(fake):
    h = harness(fake, seeing="geomet", nights=1)
    f = (await h.plugin.poll(h.ctx)).facts
    asked = len(fake.queries["geomet"])
    assert asked == 2 * len(sc.night_hours(NOW, 0.0, 1)) == 34    # 16:00 to 08:00 (17 hours), two layers
    i = hour(f, 20)
    assert (f["hourly"]["seeing_index"][i], f["hourly"]["transparency"][i]) == (4, 5)
    assert f["seeing_scale"]["seeing"] == [0, 5] and "seeing_arcsec" not in f["hourly"]
    assert "Environment and Climate Change Canada" in f["attribution"]
    await h.plugin.poll(h.ctx)                                    # the model has not changed: nothing asked again
    assert len(fake.queries["geomet"]) == asked
    fake.now += sc.GEOMET_EVERY
    await h.plugin.poll(h.ctx)
    assert len(fake.queries["geomet"]) > asked and fake.violations == []
    await h.sessions.close()


async def test_geomet_three_nights_late_in_the_night_are_asked_once(fake):
    fake.now = NOW + 14 * HOUR                                    # 06:40: the facts start at the noon before
    h = harness(fake, seeing="geomet", nights=3)
    await h.plugin.poll(h.ctx)
    asked = len(fake.queries["geomet"])
    fake.now += HOUR
    await h.plugin.poll(h.ctx)
    assert len(fake.queries["geomet"]) == asked
    await h.sessions.close()


async def test_geomet_failed_hour_is_asked_again_and_new_hours_alone(fake):
    h = harness(fake, seeing="geomet", nights=1)
    point, calls = h.plugin._geomet_point, []
    broken = {int(NOW // HOUR) * HOUR + 2 * HOUR}

    async def flaky(ctx, layer, lat, lon, t):
        calls.append(t)
        if t in broken:
            raise ConnectionError("GeoMet answered HTTP 502")
        return await point(ctx, layer, lat, lon, t)

    h.plugin._geomet_point = flaky
    f = (await h.plugin.poll(h.ctx)).facts
    i = hour(f, 18)
    assert f["hourly"]["seeing_index"][i] is None and f["hourly"]["seeing_index"][i + 1] == 4
    bad = broken.copy()
    broken.clear()
    calls.clear()
    f = (await h.plugin.poll(h.ctx)).facts
    assert set(calls) == bad and f["hourly"]["seeing_index"][i] == 4
    await h.sessions.close()


async def test_geomet_beyond_the_model_run_is_unknown(fake):
    f = (await poll(fake, seeing="geomet", nights=3)).facts
    assert f["hourly"]["seeing_index"][hour(f, 20, 12)] == 4
    assert "errors" not in f


async def test_optional_provider_down_is_partial(fake):
    h = harness(fake, seeing="7timer", clock=lambda: fake.now)
    good = await h.plugin.poll(h.ctx)
    fake.status["7timer"] = 500
    fake.now += HOUR
    snap = await h.plugin.poll(h.ctx)
    item = next(i for i in snap.items if i.key == "provider/7timer")
    assert item.severity is Severity.UNKNOWN and "HTTP 500" in item.detail
    assert snap.facts["cloud"] is not None and snap.facts["seeing_updated"] == good.facts["updated"]
    assert snap.facts["hourly"]["seeing_index"][hour(snap.facts, 20)] is not None
    fake.now += sc.PROVIDER_KEEP
    snap = await h.plugin.poll(h.ctx)
    assert set(snap.facts["hourly"]["seeing_index"]) == {None}    # too old: unknown, not kept
    del fake.status["7timer"]
    assert (await h.plugin.poll(h.ctx)).items == ()               # the problem clears
    await h.sessions.close()


async def test_geomet_outside_its_area_and_air_quality_down(fake):
    fake.covered, fake.status["air"] = False, 503
    snap = await poll(fake, seeing="geomet")
    assert [i.key for i in snap.items] == ["provider/geomet"] and "North America" in snap.items[0].detail
    assert len(fake.queries["geomet"]) == 1                        # stopped at the first answer
    assert set(snap.facts["hourly"]["aod"]) == {None} and "air" in snap.facts["errors"]
    assert snap.facts["cloud"] == 40


async def test_dew_and_cloud_items_appear_and_clear(fake):
    fake.now = NOW + 3 * HOUR                                      # 19:40: dew at 03:00 is 8 hours ahead
    h = harness(fake, dew_warn=12, cloud_info=12)
    snap = await h.plugin.poll(h.ctx)
    by = {i.key: i for i in snap.items}
    assert by["dew"].severity is Severity.WARN and by["dew"].detail == "margin 0.8 C from 03:00"
    assert by["cloud"].severity is Severity.INFO and by["cloud"].detail == "cloud 35% from 04:00"
    fake.now = NOW + 16 * HOUR                                     # the next morning: dry and within the limit
    by = {i.key: i for i in (await h.plugin.poll(h.ctx)).items}
    assert by["dew"].severity is Severity.OK and by["cloud"].severity is Severity.INFO
    assert (await poll(fake)).items == ()                          # nothing flashes unless asked for
    await h.sessions.close()


async def test_imperial_units_and_limits(fake):
    fake.now = NOW + 4 * HOUR
    f = (await poll(fake, units="imperial")).facts
    assert (f["temp_unit"], f["wind_unit"], f["temp"]) == ("F", "mph", 35.6)
    assert f["limits"] == {"max_cloud": 30, "max_wind": 12.4, "min_dew_margin": 1.8} and f["dew_margin"] == 5.4


async def test_errors_unreachable_and_malformed(fake):
    with pytest.raises(ValueError, match="location"):
        await poll(fake, location=None)
    fake.raw["forecast"] = '{"hourly": {"time": [1]}}'
    with pytest.raises(ValueError, match="unexpected answer"):
        await poll(fake)
    fake.raw["forecast"] = "<html>"
    with pytest.raises(ValueError, match="non-JSON"):
        await poll(fake)
    h = harness(fake, location=PLACE)
    await fake.stop()
    with pytest.raises(ConnectionError, match="could not be reached") as e:
        await h.plugin.poll(h.ctx)
    assert not any(part in str(e.value) for part in LEAKS)
    assert h.snaps == []                                           # nothing saved: nothing made up
    await h.sessions.close()


async def test_forecast_survives_an_outage_after_a_restart(fake):
    first = harness(fake)
    await first.plugin.poll(first.ctx)
    state = first.ctx.load_state()
    await first.sessions.close()
    fake.status["forecast"] = 503
    fake.now = NOW + 13 * HOUR
    h = harness(fake)
    h.ctx.save_state(state)
    with pytest.raises(ConnectionError):
        await h.plugin.poll(h.ctx)
    assert len(h.snaps) == 1 and h.last.facts["updated"] == int(NOW)
    text = render(sc.NowWidget({}), view_of(h.last, now=fake.now, state=SourceState.FAILED), 80, 24, LINUX)
    assert "OLD: forecast 13 h old" in text
    with pytest.raises(ConnectionError):                           # published once, not on every retry
        await h.plugin.poll(h.ctx)
    assert len(h.snaps) == 1
    await h.sessions.close()
    fake.now = NOW + sc.KEEP
    late = harness(fake)
    late.ctx.save_state(state)
    with pytest.raises(ConnectionError):
        await late.plugin.poll(late.ctx)
    assert late.snaps == []
    await late.sessions.close()


async def test_redirects_are_not_followed(fake):
    """The query holds the place: it never goes to a host that is not on the list."""
    from aiohttp import web

    fake._forecast = lambda request: web.Response(status=302, headers={"Location": f"{fake.url}/elsewhere"})
    with pytest.raises(ConnectionError, match="HTTP 302"):
        await poll(fake)
    assert not any("elsewhere" in path for _, path in fake.requests)


@pytest.mark.parametrize("lon", [-179.9, -65.0, 0.0, 65.0, 179.9])
def test_the_grid_reaches_the_end_of_the_third_night(lon):
    """At any hour, 18:00 to 06:00 of all three nights (local solar time) is inside the facts."""
    for step in range(48):
        now = NOW + step * HOUR
        solar = now + lon * 240
        dawn = ((solar - 6 * HOUR) // 86400 + 3) * 86400 + 6 * HOUR - lon * 240
        assert sc.grid_start(now, lon) <= now and sc.grid_start(now, lon) + sc.HOURS * HOUR >= dawn


async def test_full_cloud_does_not_run_together_and_partly_dewy_night(fake):
    snap = await poll(fake)
    h = snap.facts["hourly"]
    h["cloud"][:] = [100] * len(h["t"])
    view = view_of(snap, now=NOW)
    assert "100" not in render(sc.HoursWidget({}), view, 40, 8, LINUX)
    assert "100" in render(sc.HoursWidget({}), view, 240, 20, LINUX)
    first = hour(snap.facts, 18)
    h["margin"][first] = 0.2
    assert "dew after 18" in sc.OutlookWidget({}).nights(view)[0][1]
    h["margin"][first:first + 12] = [0.2] * 12
    assert "dew all night" in sc.OutlookWidget({}).nights(view)[0][1]


async def test_item_times_follow_the_hour_format(fake):
    fake.now = NOW + 3 * HOUR
    assert (await poll(fake, dew_warn=12, hour_format="12h")).items[0].detail == "margin 0.8 C from 3:00 AM"


async def test_outlook_words(fake):
    snap = await poll(fake, seeing="7timer")
    view = view_of(snap, now=NOW)
    nights = sc.OutlookWidget({}).nights(view)
    assert [n for n, _ in nights] == ["Wed night", "Thu night", "Fri night"]
    assert nights[0][1].startswith("clear until 04, then cloud; seeing ") and nights[0][1].endswith("dew after 03")
    plain = view_of(await poll(fake), now=NOW)
    assert sc.OutlookWidget({}).nights(plain)[0][1] == "clear until 04, then cloud; dew after 03"


@pytest.mark.parametrize("seeing", ["off", "7timer"])
async def test_widget_golden_frames(fake, seeing):
    view = view_of(await poll(fake, seeing=seeing), now=NOW + 22 * 60)
    suffix = "_off" if seeing == "off" else ""
    for name, widget in sc.SkycastPlugin.widgets.items():
        if name != "problems":
            check_golden(f"skycast_{name}{suffix}", widget({}), view, SIZES)


async def test_problems_golden_frames(fake):
    fake.now = NOW + 3 * HOUR
    check_golden("skycast_problems", sc.SkycastPlugin.widgets["problems"]({}),
                 view_of(await poll(fake, dew_warn=12), now=fake.now), SIZES)


def test_widgets_without_data():
    from ttywall.core.state import Snapshot

    for w in sc.SkycastPlugin.widgets.values():
        for profile in (LINUX, XTERM):
            assert "no data" in render(w({}), view_of(Snapshot()), 40, 8, profile)
