"""garden plugin against a fake Open-Meteo (invented numbers)."""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.garden import NOW, TODAY, FakeGarden
from tests.plugins.harness import SIZES, Harness, check_golden, render
from ttywall.core.state import Severity, Snapshot, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import AuthError
from ttywall.plugins import _garden as G
from ttywall.plugins.base import SourceHealth, validate_options
from ttywall.plugins.garden import GardenPlugin, TodayWidget, WeekWidget, WindowsWidget, water_words
from ttywall.render.term import LINUX_BLOCKS

GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
PLACE = "48.8584,2.2945"


@pytest.fixture
async def fake():
    f = FakeGarden()
    await f.start()
    yield f
    await f.stop()


def make(fake, now=lambda: NOW, facts=None, health=None, secrets=None, **config) -> Harness:
    return Harness(GardenPlugin(now=now), {"url": fake.url, **config},
                   secrets={"location": PLACE} if secrets is None else secrets, facts=facts, health=health)


async def poll(fake, **kw) -> Snapshot:
    h = make(fake, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def view(snap, now=NOW, state=SourceState.FRESH) -> SourceView:
    return SourceView("t1", snap.items, snap.facts, SourceStatus(state=state, last_ok=now), now)


def test_schema_and_checks():
    jsonschema.Draft202012Validator.check_schema(GardenPlugin.config_schema)
    validate_options(GardenPlugin, {"id": "g", "type": "garden", "gdd_start": "04-15", "frost_severity": "warn"})
    check = GardenPlugin.check_config
    assert check({}) is None
    assert check({"gdd_start": "02-29"})[0] == ["gdd_start"]
    assert check({"gdd_start": "13-01"})[0] == ["gdd_start"]
    assert check({"gdd_base": 31})[0] == ["gdd_cap"]
    assert check({"dry_below": 30, "wet_above": 20})[0] == ["wet_above"]
    probe = {"layer": "3-9", "value": "moisture", "source": "a", "fact": "value"}
    assert check({"sensors": [probe, probe]})[0] == ["sensors", 1, "value"]


def test_sums():
    assert G.degree_day(20, 10, 5, 30) == 10
    assert G.degree_day(40, 20, 5, 30) == 20           # the maximum is held at the upper temperature
    assert G.degree_day(8, -4, 5, 30) == 1.5           # the minimum at the base
    assert G.degree_day(2, -4, 5, 30) == 0
    assert G.lead_days([5, 10], [1, 2, 3, 10]) == 2 and G.lead_days([5, 10], [12, 20]) == -1
    assert G.lead_days([5, 10], [1, 2]) is None and G.lead_days([0.0], [0.0]) is None
    assert (water_words(-17.2), water_words(4), water_words(0.2), water_words(None)) == \
        ("17 mm short", "4 mm over", "even", "not known")
    d = date(2027, 5, 12)
    water = G.water_of([(d, {"precipitation_sum": 3.0, "et0_fao_evapotranspiration": 1.0})], d, 2)
    assert (water["rain"], water["balance"], water["missing"]) == (3.0, 2.0, 1)
    assert G.water_of([], d, 2)["balance"] is None


async def test_the_whole_source(fake):
    snap = await poll(fake)
    f = snap.facts
    assert [(x["from"], x["to"], x["temp"], x["moisture"]) for x in f["layers"]] == [
        (0, 3, 14.2, 13.0), (3, 9, 15.8, 16.0), (9, 27, 13.1, 24.0), (27, 81, 11.4, 32.0)]
    assert (f["water"]["rain"], f["water"]["et0"], f["water"]["balance"]) == (4.0, 21.0, -17.0)
    assert (f["frost"], f["ground_frost"], f["night"]["low"], f["ground_low"]) == (False, False, 4.0, 2.0)
    assert (f["gdd"]["total"], f["gdd"]["lead"], f["gdd"]["start"]) == (412.0, 9, "2027-03-01")
    assert G.windows_of(f["hours"], "calm")[0] == [int(NOW - 1200), int(NOW - 1200) + 4 * 3600]
    assert len(f["hours"]) == 36 and f["next_rain"] > NOW
    assert f["credit"] == "Weather data by Open-Meteo.com" and f["credit_required"]
    assert not snap.items and not fake.violations
    assert [q["path"] for q in fake.queries] == ["/v1/forecast", "/v1/archive", "/v1/archive"]


async def test_the_archive_is_read_twice_a_day_at_most(fake):
    clock = [NOW]
    h = make(fake, now=lambda: clock[0])
    try:
        await h.plugin.poll(h.ctx)
        clock[0] += 1800
        await h.plugin.poll(h.ctx)
        assert [q["path"] for q in fake.queries].count("/v1/archive") == 2
        clock[0] += 12 * 3600
        await h.plugin.poll(h.ctx)
        assert [q["path"] for q in fake.queries].count("/v1/archive") == 4
    finally:
        await h.sessions.close()


async def test_an_archive_that_fails_costs_only_the_degree_days(fake):
    fake.archive_status = 500
    snap = await poll(fake)
    g = snap.facts["gdd"]
    assert g["total"] is None and "500" in g["error"] and snap.facts["water"]["balance"] == -17.0


async def test_before_the_season_nothing_is_asked_of_the_archive(fake):
    snap = await poll(fake, gdd_start="06-01")
    assert snap.facts["gdd"]["total"] is None and not snap.facts["gdd"]["error"]
    assert [q["path"] for q in fake.queries] == ["/v1/forecast"]


async def test_a_frost_problem_appears_and_clears(fake):
    h = make(fake, frost_severity="warn")
    try:
        for low, severity in ((4.0, Severity.OK), (-1.5, Severity.WARN), (4.0, Severity.OK)):
            fake.night_low = low
            assert [i.severity for i in (await h.plugin.poll(h.ctx)).items] == [severity]
    finally:
        await h.sessions.close()


async def test_a_rejected_key_and_an_unreachable_server(fake):
    fake.status, fake.reject_key = 400, True
    with pytest.raises(AuthError):
        await poll(fake, secrets={"location": PLACE, "api_key": "k-123456"})
    await fake.stop()
    with pytest.raises(Exception, match="(?i)connect"):
        await poll(fake)


@pytest.mark.parametrize("severity,low,expected", [("off", -1.5, None), ("info", -1.5, Severity.INFO),
                                                   ("warn", -1.5, Severity.WARN), ("warn", 4.0, Severity.OK)])
async def test_frost_is_a_problem_only_when_asked_for(fake, severity, low, expected):
    fake.night_low = low
    snap = await poll(fake, frost_severity=severity)
    assert [i.severity for i in snap.items] == ([] if expected is None else [expected])
    assert snap.facts["frost"] is (low < 0)


async def test_own_probes_replace_the_model(fake):
    sensors = [{"layer": "3-9", "value": "moisture", "source": "mqtt", "fact": "value"},
               {"layer": "3-9", "value": "temperature", "source": "ha", "fact": "entity/sensor.soil/value"},
               {"layer": "9-27", "value": "moisture", "source": "gone", "fact": "value"}]
    facts = {("mqtt", "value"): 22.5, ("ha", "entity/sensor.soil/value"): 59.0,
             ("ha", "entity/sensor.soil/unit"): "°F", ("gone", "value"): 40.0}
    health = {"mqtt": SourceHealth("fresh", 1.0), "ha": SourceHealth("fresh", 1.0),
              "gone": SourceHealth("failed", 900.0)}
    snap = await poll(fake, sensors=sensors, facts=facts, health=health)
    layers = snap.facts["layers"]
    assert (layers[1]["moisture"], layers[1]["temp"], layers[1]["moisture_sensor"], layers[1]["temp_sensor"]) == \
        (22.5, 15.0, True, True)
    # a source that failed keeps its last facts: they are not used
    assert layers[2]["moisture"] == 24.0 and not layers[2]["moisture_sensor"]
    assert snap.facts["probes"] == 2 and snap.facts["probes_silent"] == "9-27 cm moisture"
    assert snap.facts["soil_moisture"] == 22.5


async def test_a_probe_value_that_cannot_be_is_ignored(fake):
    sensors = [{"layer": "3-9", "value": "moisture", "source": "a", "fact": "value"},
               {"layer": "0-3", "value": "temperature", "source": "a", "fact": "text"}]
    snap = await poll(fake, sensors=sensors, facts={("a", "value"): 900, ("a", "text"): "warm"})
    assert snap.facts["probes"] == 0 and snap.facts["layers"][1]["moisture"] == 16.0


async def test_probes_are_read_again_between_the_requests(fake, monkeypatch):
    from ttywall.plugins import garden

    monkeypatch.setattr(garden, "REPUBLISH", 0.02)
    facts = {("a", "value"): 10.0}
    h = make(fake, sensors=[{"layer": "3-9", "value": "moisture", "source": "a", "fact": "value"}])
    h.ctx._fact_lookup = lambda s, k: facts.get((s, k))
    h.start()
    try:
        await h.until(lambda: bool(h.snaps))
        facts[("a", "value")] = 30.0
        await h.until(lambda: h.last.facts["soil_moisture"] == 30.0)
        assert [q["path"] for q in fake.queries].count("/v1/forecast") == 1
    finally:
        await h.stop()


async def test_the_place_stays_private(fake, caplog):
    """The place and the key are the marker secrets: they must not leak into snapshots, errors or logs."""
    caplog.set_level(logging.DEBUG, logger="ttywall")
    snap = await poll(fake)
    assert "48.8584" not in repr((snap.facts, snap.items)) and "2.2945" not in repr((snap.facts, snap.items))
    assert fake.queries[0]["latitude"] == "48.8584"
    fake.status = 400
    with pytest.raises(ConnectionError) as e:
        await poll(fake)
    assert "48.8584" not in str(e.value) and "48.8584" not in caplog.text
    fake.status = 200
    snap = await poll(fake, secrets={"location": PLACE, "api_key": "marker-key-123456"})
    assert "marker-key" not in repr((snap.facts, snap.items)) and "marker-key" not in caplog.text


async def test_no_place_and_a_malformed_answer(fake):
    with pytest.raises(ValueError, match="location secret"):
        await poll(fake, secrets={})
    for body in ("{}", "[]", '{"hourly": {"time": []}, "daily": {"time": []}}', "nope"):
        fake.body = body
        with pytest.raises(ValueError):
            await poll(fake)


async def test_a_key_goes_to_the_own_server(fake):
    await poll(fake, secrets={"location": PLACE, "api_key": "k-123456"})
    assert all(q["apikey"] == "k-123456" for q in fake.queries)


async def test_test_says_what_was_read(fake):
    h = make(fake)
    try:
        assert await h.plugin.test(h.ctx) == "connected; soil at 6 cm 15.8°C, 16% water, tonight 4.0°C"
    finally:
        await h.sessions.close()


async def test_widgets_of_an_old_source_show_no_current_value(fake):
    snap = await poll(fake)
    old = view(snap, state=SourceState.FAILED)
    text = render(TodayWidget(), old, 80, 24, LINUX_BLOCKS).split("--- fg")[0]
    assert "no current values" in text and "17 mm short" in text and "Soil" not in text and "frost" not in text
    assert "data is old" in render(WindowsWidget(), old, 80, 24, LINUX_BLOCKS)
    late = view(snap, now=datetime(2027, 5, 13, 12, tzinfo=timezone.utc).timestamp())
    assert "Frost tonight: not known" in render(TodayWidget(), late, 80, 24, LINUX_BLOCKS)


async def test_golden_frames(fake):
    v = view(await poll(fake, dry_below=16, wet_above=30))
    check_golden("garden_today", TodayWidget(), v, GOLDEN_SIZES)
    check_golden("garden_week", WeekWidget(), v, GOLDEN_SIZES)
    check_golden("garden_windows", WindowsWidget(), v, GOLDEN_SIZES)
    fake.night_low = -1.5
    frost = view(await poll(fake, frost_severity="warn"))
    check_golden("garden_problems", GardenPlugin.widgets["problems"](), frost, GOLDEN_SIZES)
    assert TODAY == date(2027, 5, 12)


def test_the_season_runs_over_the_new_year_when_it_starts_late():
    assert G.season_start(date(2027, 1, 15), "09-01") == date(2026, 9, 1)
    assert G.season_start(date(2027, 9, 1), "09-01") == date(2027, 9, 1)
    assert G.season_start(date(2027, 1, 15), "03-01") == date(2027, 3, 1)


def test_the_rain_of_a_row_is_that_of_the_hour_it_starts(fake):
    body = {"timezone": "UTC", "utc_offset_seconds": 0, "daily": {"time": [0]},
            "hourly": {"time": [0, 3600, 7200], "precipitation": [1.0, 2.0, 3.0]}}
    assert [r["precipitation"] for _, r in G.parse_forecast(body)["hours"]] == [2.0, 3.0, None]


async def test_near_the_limit_the_low_has_a_decimal(fake):
    fake.night_low = 0.4
    snap = await poll(fake)
    assert snap.facts["frost"] is False and "low 0.5°C" in snap.facts["strip"]
    assert "low 0.5°C" in render(TodayWidget(), view(snap), 80, 24, LINUX_BLOCKS)
