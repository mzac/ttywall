"""The bikeshare source (#821) against a fake GBFS 2.3 and 3.0 system. Synthetic data only."""
from __future__ import annotations

import logging

import pytest

from tests.plugins.fakes.bikeshare import Fake
from tests.plugins.harness import T0, Harness, check_golden, view_of
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _gbfs as G
from ttywall.plugins.bikeshare import BikesharePlugin, StationsWidget, parse_headers, trend_of
from ttywall.render import bikesharemodel as M

PLACE = "45.0,1.0"
MINE = [{"id": "st-5"}, {"id": "st-1", "warn": "both"}, {"id": "st-2", "warn": "empty"},
        {"id": "st-4", "warn": "both"}, {"id": "st-3", "name": "Books"}]


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


async def rig(version="2.3", stations=MINE, secrets=None, clock=None, **config):
    clock = clock or Clock()
    fake = Fake(version, now=clock)
    url = await fake.start()
    plugin = BikesharePlugin(now=clock)
    h = Harness(plugin, {"feed": url, "stations": stations, **config}, secrets=secrets)
    return fake, plugin, h, clock


async def done(fake, h):
    await h.stop()
    await fake.stop()


def by_name(snap):
    return {r["name"]: r for r in snap.facts["stations"]}


@pytest.mark.parametrize("version", ["2.3", "3.0"])
async def test_counts_of_both_versions(version):
    fake, plugin, h, _ = await rig(version)
    try:
        snap = await plugin.poll(h.ctx)
        rows = by_name(snap)
        assert [r["name"] for r in snap.facts["stations"]] == ["Tannery Yard", "Market Square", "Canal Bridge",
                                                               "Station Road", "Books"]
        yard = rows["Tannery Yard"]
        assert (yard["bikes"], yard["ebikes"], yard["docks"], yard["broken"]) == (9, 1, 10, 2)
        assert rows["Canal Bridge"]["mark"] == "empty" and rows["Station Road"]["mark"] == "full"
        assert rows["Books"]["mark"] == "" and rows["Books"]["metres"] is None
        assert snap.facts["system"] == "Example Bikes" and snap.facts["licence"] == "CC0-1.0"
        assert not snap.facts["credit_required"]
        assert snap.facts["bikes_books"] == 14 and snap.facts["docks_station_road"] == 0
        assert {(i.title, i.severity) for i in snap.items} == {("Canal Bridge: no bikes", Severity.WARN),
                                                               ("Station Road: no free dock", Severity.WARN)}
        assert fake.violations == []
        assert all(hd["User-Agent"].startswith("ttywall") for _, _, hd in fake.requests)
    finally:
        await done(fake, h)


@pytest.mark.parametrize("warn,count", [("none", 0), ("full", 0), ("empty", 1), ("both", 1)])
async def test_warnings_only_when_asked_and_they_clear(warn, count):
    fake, plugin, h, clock = await rig(stations=[{"id": "st-2", "warn": warn}])
    try:
        assert len((await plugin.poll(h.ctx)).items) == count
        fake.stations[1][5] = 2
        clock.t += 60
        assert (await plugin.poll(h.ctx)).items == ()
    finally:
        await done(fake, h)


async def test_walking_distance_nearest_first_and_no_position():
    fake, plugin, h, _ = await rig(secrets={"location": PLACE})
    try:
        snap = await plugin.poll(h.ctx)
        first = snap.facts["stations"][0]
        assert (first["name"], first["metres"], first["walk_min"]) == ("Market Square", 140, 2)
        assert [r["metres"] for r in snap.facts["stations"]] == [140, 310, 420, 560, 730]
        assert "45.0" not in repr(snap) and "45.001" not in repr(snap)
    finally:
        await done(fake, h)


async def test_since_only_when_seen_and_trend_against_the_hour():
    fake, plugin, h, clock = await rig(stations=[{"id": "st-1"}, {"id": "st-2"}],
                                       clock=Clock(1_800_000_000 // 3600 * 3600))
    try:
        start = clock.t
        rows = by_name(await plugin.poll(h.ctx))
        assert rows["Canal Bridge"]["since"] is None          # empty before we looked
        clock.t = start + 1260
        fake.stations[0][4:6] = [0, 0]
        rows = by_name(await plugin.poll(h.ctx))
        assert rows["Market Square"]["since"] == int(clock.t) - 30 and rows["Market Square"]["mark"] == "empty"
        clock.t = start + 2040                                # 34 minutes past
        rows = by_name(await plugin.poll(h.ctx))
        assert rows["Market Square"]["since"] == int(start + 1260) - 30
        assert rows["Market Square"]["trend"] == [-5, int(start)]
    finally:
        await done(fake, h)
    assert trend_of([(3600, 5)], 3600 + 2040, 5) is None


async def test_ttl_is_honoured():
    fake, plugin, h, clock = await rig()
    try:
        fake.ttl = 300
        await plugin.poll(h.ctx)
        n = len(fake.requests)
        clock.t += 120
        await plugin.poll(h.ctx)
        assert len(fake.requests) == n
        clock.t += 200                          # past the status file's ttl, not the static ones' hour
        await plugin.poll(h.ctx)
        assert [p for _, p, _ in fake.requests[n:]] == ["/station_status.json"]
    finally:
        await done(fake, h)


async def test_states_of_a_station():
    fake, plugin, h, clock = await rig(stations=[{"id": "st-1", "warn": "both"}, {"id": "st-2", "warn": "both"},
                                                 {"id": "st-3"}, {"id": "nope"}], low=5)
    try:
        fake.flags = {"st-1": {"is_renting": False, "is_returning": False},
                      "st-2": {"last_reported": int(T0) - 90000}, "st-3": {"num_docks_available": None}}
        snap = await plugin.poll(h.ctx)
        rows = by_name(snap)
        assert rows["Market Square"]["mark"] == "closed" and snap.items == ()
        assert rows["nope"]["mark"] == "missing" and rows["nope"]["bikes"] is None
        assert rows["Old Library"]["docks"] is None          # not reported: never 0
        m = M.model(view_of(snap), T0)
        assert [r.mark for r in m.rows] == ["closed", "silent", "", "missing"]
        assert m.rows[1].bikes is None and m.rows[1].word == "No report"
        # a system that stamps a station only when a bike comes or goes: eleven quiet hours are not a silent station
        fake.flags = {"st-2": {"last_reported": int(T0) - 11 * 3600}}
        clock.t += 60
        snap = await plugin.poll(h.ctx)
        assert by_name(snap)["Market Square"]["mark"] == "few_bikes"
        quiet = M.model(view_of(snap), T0).rows[1]
        assert quiet.mark != "silent" and quiet.bikes is not None
    finally:
        await done(fake, h)


async def test_old_and_stale_data_show_no_counts():
    fake, plugin, h, _ = await rig()
    try:
        snap = await plugin.poll(h.ctx)
        for view, now in ((view_of(snap, state=SourceState.FAILED), T0), (view_of(snap), T0 + 2000)):
            m = M.model(view, now)
            assert m.old and all(r.bikes is None and r.docks is None and not r.mark for r in m.rows)
        fake.age = 3600
        with pytest.raises(ValueError, match="not been updated"):
            await BikesharePlugin(now=lambda: T0).poll(h.ctx)
    finally:
        await done(fake, h)


@pytest.mark.parametrize("system,licence,required,url", [
    ({"license_url": "https://creativecommons.org/licenses/by/4.0/legalcode"}, "CC-BY-4.0", True, ""),
    ({"license_url": "https://example.com/terms"}, G.TERMS, True, "https://example.com/terms"),
    ({"license_id": "ODbL-1.0", "attribution_organization_name": "Example City"}, "ODbL-1.0", True, ""),
    ({}, "CC0-1.0", False, ""),
])
async def test_credit_from_the_feed(system, licence, required, url):
    fake, plugin, h, _ = await rig("3.0")
    try:
        fake.system = system
        snap = await plugin.poll(h.ctx)
        assert (snap.facts["licence"], snap.facts["credit_required"], snap.facts["licence_url"]) == (licence, required, url)
        assert snap.facts["credit"] == system.get("attribution_organization_name", "Example Bikes")
        assert (url in await plugin.test(h.ctx)) if url else True
    finally:
        await done(fake, h)


async def test_the_test_button_finds_stations():
    fake, plugin, h, _ = await rig(stations=[], search="canal")
    try:
        said = await plugin.test(h.ctx)
        assert "st-2 = Canal Bridge" in said and "6 stations" in said
        with pytest.raises(ValueError, match="add your stations"):
            await plugin.poll(h.ctx)
    finally:
        await done(fake, h)


async def test_errors_and_the_key_stays_secret(caplog):
    caplog.set_level(logging.DEBUG)
    marker = "MARKERkey12345"
    fake, plugin, h, clock = await rig(secrets={"headers": f"X-Api-Key: {marker}"})
    try:
        fake.key = marker
        snap = await plugin.poll(h.ctx)
        assert marker not in repr(snap)
        fake.key = "other"
        clock.t += 60
        with pytest.raises(AuthError) as e:
            await plugin.poll(h.ctx)
        assert marker not in str(e.value)
        fake.key = ""
        fake.garbage = True
        with pytest.raises(ValueError, match="not JSON"):
            await plugin.poll(h.ctx)
        fake.garbage, fake.status = False, 503
        clock.t += 60
        with pytest.raises(ConnectionError):
            await plugin.poll(h.ctx)
        assert marker not in caplog.text and "Canal Bridge" not in caplog.text
    finally:
        await done(fake, h)
    with pytest.raises(ValueError) as e:
        parse_headers(marker)
    assert marker not in str(e.value)


async def test_the_key_goes_to_the_feed_host_only():
    fake, plugin, h, _ = await rig(secrets={"headers": "X-Api-Key: k"})
    other = Fake(now=lambda: T0)
    await other.start()
    try:
        real = fake._data
        fake._data = lambda name: {"en": {"feeds": [
            {"name": n, "url": f"{(other if n == 'station_status' else fake).base}/{n}.json"}
            for n in ("station_information", "station_status")]}} if name == "gbfs" else real(name)
        await plugin.poll(h.ctx)
        assert other.requests and "X-Api-Key" not in other.requests[0][2]
        assert "X-Api-Key" in fake.requests[0][2]
    finally:
        await other.stop()
        await done(fake, h)


@pytest.mark.parametrize("name,data", [("station_status", {"stations": "x"}), ("station_information", []),
                                       ("system_information", None), ("gbfs", {})])
async def test_malformed_answers(name, data):
    fake, plugin, h, _ = await rig()
    try:
        real = fake._data
        fake._data = lambda n: data if n == name else real(n)
        with pytest.raises(ValueError):
            await plugin.poll(h.ctx)
        assert fake.violations == []
    finally:
        await done(fake, h)


def test_not_a_gbfs_file():
    for bad in (None, [], {"data": []}, {"data": {"en": {}}}):
        with pytest.raises(ValueError):
            G.feeds(bad)
    with pytest.raises(ValueError, match="free-floating"):
        G.feeds({"data": {"feeds": [{"name": "free_bike_status", "url": "https://example.com/f.json"}]}})
    assert BikesharePlugin.check_config({"feed": "file:///etc/passwd"})
    assert BikesharePlugin.check_config({"stations": [{"id": "a"}, {"id": "a"}]})


@pytest.mark.parametrize("bad", ["https://[terms", "https://example.com:99999/x", "ftp://example.com/x", 7])
def test_a_malformed_address_never_fails_the_rest(bad):
    """A link the source does not need must not stop it, and a typo in the form is a field error."""
    who = G.credit({"data": {"name": "Example Bikes", "license_url": bad}})
    assert (who["licence"], who["licence_url"], who["credit_required"]) == (G.TERMS, "", True)     # never said to be CC0
    good = [{"name": n, "url": f"https://example.com/{n}.json"} for n in ("station_information", "station_status")]
    assert set(G.feeds({"data": {"feeds": [*good, {"name": "other", "url": bad}]}})) == {
        "station_information", "station_status"}
    assert BikesharePlugin.check_config({"feed": bad}) == (("feed",), "an http or https address")


async def test_golden_frames():
    fake, plugin, h, _ = await rig(secrets={"location": PLACE})
    try:
        snap = await plugin.poll(h.ctx)
        check_golden("bikeshare_stations", StationsWidget({}), view_of(snap))
    finally:
        await done(fake, h)
