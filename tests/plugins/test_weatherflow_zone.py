"""weatherflow: a restart must not roll the day over in the wrong time zone (#916). Synthetic state and packets."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest

from tests.plugins.fakes import tempest as fk
from tests.plugins.fakes import tempest_cloud as fc
from tests.plugins.harness import Harness
from tests.plugins.s2_helpers import Clock
from ttywall.plugins import weatherflow
from ttywall.plugins.weatherflow import WeatherFlowPlugin

WEST, EAST = "America/New_York", "Asia/Tokyo"


def utc(*a) -> float:
    return datetime(*a, tzinfo=timezone.utc).timestamp()


# (station zone, the restart, the saved local day)
EVENING_WEST = (WEST, utc(2027, 1, 16, 1), "2027-01-15")           # 20:00 on the 15th in New York
MONTH_END = (WEST, utc(2027, 2, 1, 1), "2027-01-31")
YEAR_END = (WEST, utc(2027, 1, 1, 1), "2026-12-31")
AFTER_MIDNIGHT_EAST = (EAST, utc(2027, 1, 15, 16), "2027-01-15")   # 01:00 on the 16th in Tokyo


@pytest.fixture(autouse=True)
def process_in_utc(monkeypatch):
    """The container's zone: the one in use while the station's is unknown."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
async def cloud():
    f = fc.FakeTempestCloud()
    await f.start()
    yield f
    await f.stop()


def saved(now: float, day: str, tz: str | None = None) -> dict:
    """A state saved 30 minutes before ``now``; without ``tz`` as an older version wrote it."""
    out = {"v": 2, "rain": {"day": day, "mm": 4.0, "ts": now - 1800},
           "acc": {"rain_month_base": 10.0, "rain_year_base": 100.0, "strikes_day": 3, "strikes_month": 7,
                   "thi": [25.0, now - 7200], "tlo": [5.0, now - 9000], "sun_wh": 1500.0},
           "hours": [], "coarse": []}
    return out | ({"tz": tz} if tz else {})


def mk(cloud, state: dict, now: float, mode: str = "api", **config):
    p = WeatherFlowPlugin(now=Clock(now))
    p.min_gap = 0.0
    cfg = {"mode": mode, "api_url": cloud.url + "/swd/rest",
           "ws_url": cloud.url.replace("http", "ws") + "/swd/data", **config}
    if mode != "api":
        cfg.update(port=fk.free_udp_port(), bind="127.0.0.1")
    h = Harness(p, cfg, secrets={"token": fc.TOKEN} if mode != "udp" else {}, interval=2.0)
    h.ctx.save_state(state)
    return p, h


def check_same_day(p, day: str) -> None:
    assert p.rain["day"] == day and p.rain["mm"] == 4.0
    assert p.acc["thi"][0] == 25.0 and p.acc["tlo"][0] == 5.0 and p.acc["sun_wh"] == 1500.0
    assert (p.acc["rain_month_base"], p.acc["rain_year_base"], p.acc["strikes_day"], p.acc["strikes_month"]) == (10.0, 100.0, 3, 7)


def check_next_day(p) -> None:
    assert p.rain["day"] == "2027-01-16" and p.rain["mm"] == 0.0
    assert p.acc["rain_yday"] == 4.0 and p.acc["rain_month_base"] == 14.0 and p.acc["rain_year_base"] == 104.0
    assert p.acc["thi"] is None and p.acc["strikes_day"] == 0


def check(p, case) -> None:
    if case is AFTER_MIDNIGHT_EAST:
        check_next_day(p)
    else:
        check_same_day(p, case[2])


CASES = [EVENING_WEST, MONTH_END, YEAR_END, AFTER_MIDNIGHT_EAST]
IDS = ["evening-west", "month-end", "year-end", "after-midnight-east"]


async def run_until_discovered(p, h) -> None:
    h.start()
    try:
        await h.until(lambda: p.station and h.snaps and h.last.facts.get("hourly"), 8)
    finally:
        await h.stop()


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_restart_uses_the_saved_zone(cloud, case):
    zone, now, day = case
    cloud.tz = zone
    p, h = mk(cloud, saved(now, day, zone), now)
    await run_until_discovered(p, h)
    check(p, case)
    assert h.ctx.load_state()["tz"] == zone


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_state_of_an_older_version_waits_for_the_station_zone(cloud, case):
    zone, now, day = case
    cloud.tz = zone
    p, h = mk(cloud, saved(now, day), now)
    await run_until_discovered(p, h)
    check(p, case)
    assert h.ctx.load_state()["tz"] == zone


@pytest.mark.parametrize("case", [EVENING_WEST, AFTER_MIDNIGHT_EAST], ids=["evening-west", "after-midnight-east"])
async def test_cloud_down_at_start_with_a_saved_zone(cloud, case):
    zone, now, day = case
    cloud.fail = {"/stations": 500}
    p, h = mk(cloud, saved(now, day, zone), now)
    h.start()
    try:
        await h.until(lambda: p.api_error and h.snaps, 8)
    finally:
        await h.stop()
    check(p, case)
    assert h.ctx.load_state()["tz"] == zone


async def test_packets_heard_while_waiting_count_once(cloud):
    zone, now, day = EVENING_WEST
    cloud.tz, cloud.gate = zone, asyncio.Event()
    p, h = mk(cloud, saved(now, day), now, mode="both")
    h.start()
    try:
        await h.until(lambda: h.snaps and cloud.requests, 8)
        hub = fk.FakeHub(p.port)
        hub.send(fk.obs_st(now - 60, rain=0.5, temp=30.0))
        await asyncio.sleep(0.3)
        hub.close()
        assert p.rain == {"day": day, "mm": 4.0, "ts": now - 1800}        # held: nothing rolled or counted yet
        cloud.gate.set()
        await h.until(lambda: h.last.facts.get("rain_today") == 4.5, 8)
        assert p.packets == 1 and p.rain["day"] == day and p.acc["thi"][0] == 30.0 and p.acc["tlo"][0] == 5.0
    finally:
        cloud.gate.set()
        await h.stop()


async def test_several_stations_wait_for_the_hub_that_picks_one(cloud):
    zone, now, day = EVENING_WEST
    cloud.tz, cloud.n_stations = zone, 2
    p, h = mk(cloud, saved(now, day), now, mode="both")
    h.start()
    try:
        await h.until(lambda: p.api_error, 8)
        assert p.rain["day"] == day                          # nothing heard yet: the station is not known, no roll-over
        hub = fk.FakeHub(p.port)
        hub.send(fk.obs_st(now - 60, rain=0.5, temp=30.0))
        await h.until(lambda: h.last.facts.get("rain_today") == 4.5, 8)
        hub.close()
        assert p.tzname == zone and p.rain["day"] == day and p.acc["tlo"][0] == 5.0
    finally:
        await h.stop()


async def test_stopped_while_waiting_leaves_the_state_alone(cloud):
    zone, now, day = EVENING_WEST
    cloud.gate = asyncio.Event()
    p, h = mk(cloud, saved(now, day), now)
    h.start()
    try:
        await h.until(lambda: h.snaps and cloud.requests, 8)
    finally:
        await h.stop()
        cloud.gate.set()
    assert h.ctx.load_state()["rain"] == saved(now, day)["rain"]


async def test_cloud_down_at_start_without_a_saved_zone_rolls_in_the_server_zone(cloud):
    zone, now, day = EVENING_WEST
    cloud.fail = {"/stations": 500}
    p, h = mk(cloud, saved(now, day), now)
    h.start()
    try:
        await h.until(lambda: p.rain["day"] == "2027-01-16", 8)
    finally:
        await h.stop()
    assert p.acc["rain_yday"] == 4.0 and "tz" not in h.ctx.load_state()


async def test_cloud_that_hangs_is_not_waited_for_forever(cloud, monkeypatch):
    zone, now, day = EVENING_WEST
    monkeypatch.setattr(weatherflow, "ZONE_WAIT", 0.0, raising=False)
    cloud.gate = asyncio.Event()
    p, h = mk(cloud, saved(now, day), now)
    p.now.t = now
    h.start()
    try:
        await h.until(lambda: h.snaps, 8)
        p.now.t = now + 1
        await h.until(lambda: p.rain["day"] == "2027-01-16", 8)
    finally:
        cloud.gate.set()
        await h.stop()


async def test_the_timezone_option_wins_over_the_saved_zone(cloud):
    zone, now, day = EVENING_WEST
    cloud.tz = EAST
    p, h = mk(cloud, saved(now, day, EAST), now, timezone=WEST)
    await run_until_discovered(p, h)
    check_same_day(p, day)
    assert p.tzname == WEST


async def test_udp_only_keeps_the_server_zone(cloud):
    zone, now, day = EVENING_WEST
    for tz in (None, zone):                                  # also a zone left over from an earlier cloud mode
        p, h = mk(cloud, saved(now, day, tz), now, mode="udp")
        h.start()
        try:
            await h.until(lambda: h.snaps, 8)
            assert p.rain["day"] == "2027-01-16" and p.tzname == ""
        finally:
            await h.stop()
    assert cloud.requests == []


async def test_a_bad_saved_zone_is_ignored(cloud):
    zone, now, day = EVENING_WEST
    cloud.tz = zone
    p, h = mk(cloud, saved(now, day) | {"tz": "Not/AZone"}, now)
    await run_until_discovered(p, h)
    check_same_day(p, day)
    assert h.ctx.load_state()["tz"] == zone


async def test_first_backfill_starts_at_the_saved_row_even_after_a_live_packet(cloud):
    zone, now, day = EVENING_WEST
    cloud.tz, cloud.gate = zone, asyncio.Event()
    cloud.history = [fc.row(int(now - 600), rain=0.25)]
    p, h = mk(cloud, saved(now, day, zone), now, mode="both")
    h.start()
    try:
        await h.until(lambda: h.snaps and cloud.requests, 8)
        hub = fk.FakeHub(p.port)
        hub.send(fk.obs_st(now, rain=0.5))
        await h.until(lambda: p.packets == 1, 3)
        hub.close()
        cloud.gate.set()
        await h.until(lambda: h.last.facts.get("rain_today") == 4.75, 8)
    finally:
        cloud.gate.set()
        await h.stop()
