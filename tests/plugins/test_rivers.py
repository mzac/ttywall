"""rivers plugin against fake providers (invented gauges)."""

from __future__ import annotations

import logging
from urllib.parse import unquote

import jsonschema
import pytest

from tests.plugins.fakes.rivers import NOW, FakeRivers, level
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Severity, Snapshot, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import AuthError
from ttywall.plugins._common import PoliteFetch
from ttywall.plugins._rivers import Station
from ttywall.plugins.base import validate_options
from ttywall.plugins.rivers import (GaugeWidget, LevelsWidget, RiversPlugin, fmt_change, fmt_level, key_of,
                                    rate_of)
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
STATIONS = {"ea": "0000TH", "pegelonline": "NEUSTÄDT", "wsc": "00AA001", "usgs": "00000001"}


@pytest.fixture
async def fake():
    f = FakeRivers()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(fake, provider="ea", clock=None, stations=None, secrets=None, **config):
    clock = clock or Clock()
    plugin = RiversPlugin(now=clock)
    plugin._polite = PoliteFetch(per_hour=300, clock=clock)
    if stations is None:
        stations = [{"id": STATIONS[provider]}]
    return Harness(plugin, {"url": fake.url, "provider": provider, "stations": stations, **config}, secrets or {})


async def poll(fake, provider="ea", **config) -> Snapshot:
    h = make(fake, provider, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def view(snap, now=NOW, state=SourceState.FRESH):
    return SourceView("t1", snap.items, snap.facts, SourceStatus(state=state, last_ok=now), now,
                      series={s.name: s for s in snap.series})


def test_schema_and_station_checks():
    jsonschema.Draft202012Validator.check_schema(RiversPlugin.config_schema)
    validate_options(RiversPlugin, {"id": "r", "type": "rivers", "stations": [{"id": "0000TH"}]})
    check = RiversPlugin.check_config
    for provider, sid in STATIONS.items():
        assert check({"provider": provider, "stations": [{"id": sid}]}) is None
    for provider, sid in (("ea", "../x"), ("ea", ".."), ("pegelonline", "a/b"), ("wsc", "0000TH"),
                          ("usgs", "0000TH"), ("usgs", "123")):
        assert check({"provider": provider, "stations": [{"id": sid}]})[0] == ["stations", 0, "id"]
    assert check({"stations": [{"id": "1"}, {"id": "1"}]})[0] == ["stations", 1, "id"]
    assert check({"stations": [{"id": "1", "typical_low": 1}]})[0] == ["stations", 0, "typical_high"]
    assert check({"stations": [{"id": "1", "typical_low": 2, "typical_high": 1}]})
    assert check({"provider": "wsc", "stations": [{"id": "00aa001"}, {"id": "00AA001"}]})[0] == ["stations", 1, "id"]
    assert check({"provider": "usgs", "stations": [{"id": "USGS-00000001"}, {"id": "00000001"}]})[0] \
        == ["stations", 1, "id"]
    assert check({}) is None


def test_helpers():
    assert (fmt_change(0.04, "m"), fmt_change(-0.01, "m"), fmt_change(4, "cm"), fmt_change(0.13, "ft"),
            fmt_change(0.001, "m")) == ("+4 cm", "−1 cm", "+4 cm", "+0.13 ft", "0 cm")
    assert (fmt_level(-0.001, "m"), fmt_level(-0.12, "m")) == ("0.00", "−0.12")
    taken: set[str] = set()
    assert [key_of(n, "1", taken) for n in ("Köln", "Köln", "!!")][:2] == ["koln", "koln_2"]
    assert rate_of([(0, 1.0), (3600, 1.5)]) == pytest.approx(0.5)
    assert rate_of([(0, 1.0), (600, 1.5)]) is None and rate_of([(0, 1.0), (86400, 1.5)]) is None


async def test_environment_agency(fake):
    snap = await poll(fake)
    g = snap.facts["gauges"][0]
    assert (g["name"], g["river"], g["key"], g["datum"]) == ("Greyholm Bridge", "Saltmarsh River",
                                                            "greyholm_bridge", False)
    assert g["trend"] == "rising" and g["rate"] > 0 and g["at"] == NOW - 900
    assert (g["typical_low"], g["typical_high"], g["typical_by"]) == (0.9, 2.1, "Environment Agency")
    assert (g["record"], g["record_year"]) == (3.62, 2019) and g["flow"] > 0
    assert g["week_low"] < g["level"] and g["change_24h"] > 0
    assert snap.facts["level_greyholm_bridge"] == g["level"]
    assert snap.facts["credit"].startswith("this uses Environment Agency") and snap.facts["credit_required"]
    assert snap.series[0].name == "level.greyholm_bridge" and len(snap.series[0].points) > 600
    assert not snap.items and not fake.violations
    assert not any("mAOD" in p for _, p in fake.requests)          # the stage on the gauge's zero is read


async def test_pegelonline(fake):
    snap = await poll(fake, "pegelonline")
    g = snap.facts["gauges"][0]
    assert (g["name"], g["river"], g["key"]) == ("Neustädt", "Salzbach", "neustadt")
    assert 1.0 < g["level"] < 2.5 and g["flow"] == 26.0 and "typical_low" not in g
    assert [(m["level"], m["name"]) for m in g["marks"]] == [(6.2, "WSV flood mark I"), (7.3, "WSV flood mark II")]
    assert (g["record"], g["record_year"]) == (10.69, 1926)
    assert snap.facts["credit"] == "PEGELONLINE, WSV" and not fake.violations


async def test_water_survey_of_canada(fake):
    snap = await poll(fake, "wsc")
    g = snap.facts["gauges"][0]
    assert (g["name"], g["river"], g["datum"]) == ("Greyholm", "Saltmarsh River", True)
    assert 58 < g["level"] < 59.5 and g["flow"] == 1470.0
    assert snap.facts["credit"] == "Data Source: Environment and Climate Change Canada" and not fake.violations


async def test_us_geological_survey(fake):
    snap = await poll(fake, "usgs", stations=[{"id": "USGS-00000001"}])
    g = snap.facts["gauges"][0]
    assert (g["name"], g["river"], g["datum"]) == ("Greyholm, XX", "Saltmarsh River", False)
    newest = NOW - 900                                       # the old second series and -999999 are left out
    assert g["at"] == newest and g["level"] == pytest.approx(level(newest), abs=0.01)     # feet -> metres
    assert g["flow"] == pytest.approx(28.32, abs=0.01) and g["trend"] == "rising"
    assert snap.facts["credit"].startswith("U.S. Geological Survey") and "provisional" in snap.facts["credit"]
    assert snap.facts["credit_required"] and len(snap.series[0].points) > 600 and not fake.violations
    assert set(fake.sent_keys) == {""}
    feet = (await poll(fake, "usgs", unit="ft")).facts["gauges"][0]
    assert feet["level"] == pytest.approx(level(newest) / 0.3048, abs=0.006)              # converted once


async def test_usgs_keeps_to_one_of_two_sensors(fake):
    """Two sensors of one station can have different zeros: the order of the answer must not swap them, and when the
    one that was read is gone, the other one starts a new curve."""
    clock = Clock()
    h = make(fake, "usgs", clock=clock)
    try:
        for second in ("before", "after"):
            fake.second_sensor = second
            clock.t += 86400 + 1
            fake.now, fake.newest = clock.t, clock.t - 900
            g = (await h.plugin.poll(h.ctx)).facts["gauges"][0]
            assert g["level"] == pytest.approx(level(g["at"]), abs=0.01)
        fake.second_sensor = "only"
        clock.t += 86400 + 1
        fake.now, fake.newest = clock.t, clock.t - 900
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert min(v for _, v in snap.series[0].points) > 90


async def test_usgs_pages_and_later_polls(fake):
    fake.page = 400
    clock = Clock()
    h = make(fake, "usgs", clock=clock)
    try:
        snap = await h.plugin.poll(h.ctx)
        assert snap.facts["gauges"][0]["at"] == NOW - 900 and sum("cursor=" in p for _, p in fake.requests) >= 3
        fake.requests.clear()
        clock.t = fake.now = NOW + 900
        fake.newest = NOW
        assert (await h.plugin.poll(h.ctx)).facts["gauges"][0]["at"] == NOW
    finally:
        await h.sessions.close()
    assert len(fake.requests) == 1 and "datetime=2027-04-20T06" in fake.requests[0][1]


async def test_usgs_key_goes_in_the_header_only(fake, caplog):
    caplog.set_level(logging.DEBUG, logger="ttywall")
    fake.key = "MARKERKEY"
    h = make(fake, "usgs", secrets={"api_key": "MARKERKEY"})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert set(fake.sent_keys) == {"MARKERKEY"} and not any("MARKERKEY" in p for _, p in fake.requests)
    assert "MARKERKEY" not in caplog.text and "MARKERKEY" not in repr(snap)
    h = make(fake, "usgs", secrets={"api_key": "WRONG"})
    try:
        with pytest.raises(AuthError) as e:
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert "WRONG" not in str(e.value)


async def test_usgs_rate_limit_waits(fake):
    fake.status = 429
    h = make(fake, "usgs", stations=[{"id": "00000001"}, {"id": "00000002"}])
    try:
        for _ in range(2):
            with pytest.raises(ConnectionError, match="429"):
                await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert len(fake.requests) == 1                          # nothing more is sent until the wait is over


async def test_units_and_your_own_values(fake):
    snap = await poll(fake, unit="cm", stations=[{"id": "0000TH", "name": "Home", "typical_low": 100,
                                                  "typical_high": 150, "mark": 160, "mark_name": "towpath wet"}])
    g = snap.facts["gauges"][0]
    assert g["name"] == "Home" and g["level"] > 100 and (g["typical_low"], g["typical_by"]) == (100, "yours")
    assert g["marks"] == [{"level": 160, "name": "towpath wet", "provider": False}] and g["record"] == 362
    assert snap.series[0].unit == "cm"


def test_a_range_that_rounds_to_one_value_is_left_out():
    """0.301 to 0.304 m is 0.30 to 0.30 in the unit: no range, and no division by zero in the bar."""
    h = Harness(RiversPlugin(now=Clock()), {"unit": "m"})
    st = Station(name="Narrow Brook", typical_low=0.301, typical_high=0.304)
    h.plugin._levels["1"] = {NOW - 900: 0.3}
    g, _ = h.plugin._gauge(h.ctx, {"id": "1"}, st, "", "narrow_brook", "ea")
    assert g["level"] == 0.3 and "typical_low" not in g
    snap = Snapshot(facts={"unit": "m", "gauges": [{**g, "typical_low": 0.3, "typical_high": 0.3}]})
    for size in ((40, 8), (80, 24)):
        assert "0.30 m" in render(LevelsWidget(), view(snap), *size, LINUX)


async def test_thresholds_appear_and_clear(fake):
    async def items(**row):
        return {i.key: i for i in (await poll(fake, stations=[{"id": "0000TH", **row}])).items}

    got = await items(warn_above=1.5, crit_above=3.0)
    item = got["level/greyholm_bridge"]
    assert item.severity is Severity.WARN and "above your warning mark 1.50 m" in item.detail
    assert (await items(warn_above=1.0, crit_above=1.5))["level/greyholm_bridge"].severity is Severity.CRIT
    assert (await items(warn_below=2.5))["level/greyholm_bridge"].severity is Severity.WARN
    assert await items(warn_above=2.5, warn_below=0.5) == {}
    assert await items(stale_after=60) == {}


async def test_an_old_reading_is_never_current(fake):
    fake.newest = NOW - 9 * 3600
    snap = await poll(fake, stations=[{"id": "0000TH", "stale_after": 120}])
    g = snap.facts["gauges"][0]
    assert g["level"] and "level_greyholm_bridge" not in snap.facts and "flow" not in g
    assert [i.key for i in snap.items] == ["stale/greyholm_bridge"] and "9h" in snap.items[0].detail
    out = render(LevelsWidget(), view(snap), 60, 8, LINUX)
    assert "old reading" in out and "9h" in out and "^" not in out.split("--- fg")[0]
    out = render(GaugeWidget(), view(snap), 60, 20, LINUX)
    assert "old reading of" in out and "per hour" not in out


async def test_nothing_in_the_window_shows_the_last_known(fake):
    fake.empty = True
    fake.newest = NOW - 12 * 86400
    g = (await poll(fake)).facts["gauges"][0]
    assert g["at"] == fake.newest and g["level"] and "trend" not in g


async def test_one_station_missing(fake):
    fake.broken = {"/id/stations/0001TH"}
    snap = await poll(fake, stations=[{"id": "0000TH"}, {"id": "0001TH", "name": "Gone"}])
    assert [g["error"] for g in snap.facts["gauges"]] == ["", "no such station"]
    assert snap.facts["gauges"][1]["level"] is None and "Gone" in render(LevelsWidget(), view(snap), 60, 8, LINUX)


@pytest.mark.parametrize("provider", list(STATIONS))
async def test_unreadable_and_malformed_answers(fake, provider):
    for setup in ({"status": 500}, {"status": 429}, {"body": "not json"}, {"mashed": True}):
        f = {"status": 200, "body": None, "mashed": False, **setup}
        fake.status, fake.body, fake.mashed = f["status"], f["body"], f["mashed"]
        with pytest.raises((ConnectionError, ValueError, KeyError, TypeError, AttributeError)):
            await poll(fake, provider)
    with pytest.raises(ValueError, match="no station is set"):
        await poll(fake, provider, stations=[])


async def test_no_credentials_so_a_refusal_is_not_auth_failed(fake):
    """There is no key to be wrong: a 401 or 403 is a failed source that waits, not ``auth_failed``."""
    fake.status = 403
    with pytest.raises(ConnectionError) as e:
        await poll(fake)
    assert not isinstance(e.value, AuthError)


async def test_unreachable(fake):
    await fake.stop()
    with pytest.raises(Exception, match="(?i)connect"):
        await poll(fake)


async def test_later_polls_ask_only_for_new_readings(fake):
    clock = Clock()
    h = make(fake, clock=clock)
    try:
        await h.plugin.poll(h.ctx)
        fake.requests.clear()
        clock.t = fake.now = NOW + 900
        fake.newest = NOW
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert len(fake.requests) == 2 and snap.facts["gauges"][0]["at"] == NOW       # level and flow, no metadata
    assert "since=2027-04-20T06" in fake.requests[0][1]


@pytest.mark.parametrize("provider,words,found", [("ea", "greyholm", "0000TH = Greyholm Bridge (Saltmarsh River)"),
                                                  ("pegelonline", "salzbach", "NEUSTÄDT = Neustädt (Salzbach)"),
                                                  ("wsc", "greyholm", "00AA001 = Greyholm (Saltmarsh River)"),
                                                  ("usgs", "saltmarsh", "00000002 = Below Upper Weir, XX (Saltmarsh River)"),
                                                  ("usgs", "00000001", "00000001 = Greyholm, XX (Saltmarsh River)")])
async def test_find_a_station(fake, provider, words, found):
    h = make(fake, provider, stations=[], search=words)
    try:
        assert found in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_test_without_a_search(fake):
    h = make(fake)
    try:
        assert (await h.plugin.test(h.ctx)).startswith("connected; Greyholm Bridge 1.")
    finally:
        await h.sessions.close()


async def test_no_station_in_the_logs(fake, caplog):
    """The only secret is the optional USGS key. Which stations were chosen is not logged."""
    assert list(RiversPlugin.secrets) == ["api_key"]
    caplog.set_level(logging.DEBUG, logger="ttywall")
    await poll(fake, stations=[{"id": "MARKERTH"}])
    assert "MARKERTH" not in caplog.text


async def test_golden_frames(fake):
    snap = await poll(fake, stations=[{"id": "0000TH"}, {"id": "0001TH"}, {"id": "0002TH", "name": "Mill Lane Ford"}])
    v = view(snap)
    check_golden("rivers_levels", LevelsWidget(), v, GOLDEN_SIZES)
    check_golden("rivers_gauge", GaugeWidget({"gauge": "upper weir"}), v, GOLDEN_SIZES)
    flagged = await poll(fake, stations=[{"id": "0000TH", "warn_above": 1.5}])
    check_golden("rivers_problems", RiversPlugin.widgets["problems"](), view(flagged), GOLDEN_SIZES)


async def test_usgs_search_words_cannot_change_the_filter(fake):
    h = make(fake, "usgs", stations=[], search="o'salt%_\\")
    try:
        await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()
    assert "LIKE CASEI('%o%salt%') AND" in unquote(fake.requests[0][1])
